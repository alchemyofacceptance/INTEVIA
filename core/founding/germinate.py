"""Step 2 of 3 of Birthing: the founder says how the organisation will make decisions."""

import logging
from datetime import date, datetime
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import board_seats, models
from core.cache import personal_response
from core.founding import answers, conceive, constitution_import, drafts, presets, press, progress
from core.organism_contract import OrganismAction as Action
from src.intevia.services import library_policy
from src.intevia.services import organism_application_service as applications
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services import organism_governance_service as boards
from src.intevia.services.organism_authority import S015Authority

log = logging.getLogger(__name__)
_SALT = "founding.germinate"
YES, NOT_YET, NOT_SURE, NO = "yes", "not_yet", "not_sure", "no"
UNANSWERED = "Answer each question before you germinate."
VOTING_NEEDS_A_BOARD = "Members can vote only where there is a Board."
WAITING = "Nothing is lost. Come back to this step from Home."
TOO_SMALL = ("Your governing document allows a Board of fewer than three. INTEVIA does not run a Board that small. "
             "You can start without a Board.")
FLOOR = progress.BOARD_FLOOR
FOUNDER_SEAT = progress.FOUNDER_SEAT
ROUTE_SAVED_WITHOUT = ("You already chose to start without a Board, and that choice is saved. Nothing has changed. "
                       "Choose the same again to finish this step.")
ROUTE_SAVED_WITH = ("You already chose to start with a Board, and that choice is saved. Nothing has changed. "
                    "Choose the same again to finish this step.")
MISMATCH = ("These answers differ from the ones already saved for this organisation. Nothing has changed. "
            "Your saved answers are shown below.")
STALE = "This page was open too long or in another session. Nothing has changed. Check your answers and press again."
HALF = "We couldn't finish that step. Nothing is lost. Choose Continue to finish it."
# "Nothing is lost" is said after a read shows the stopped press left something Continue can finish.
NOT_SAVED = "We couldn't finish that step. Your choice of how to start was not saved. Open step 2 and choose again."
KEPT = ("We couldn't finish that step. Your answers are kept. Your choice of how to start was not saved. "
        "Open step 2 and press Germinate again.")
SAVED = "We couldn't finish that step. Your choice of how to start is saved. Go back to step 2 to finish it."
SAVED_UNREAD = ("We couldn't finish that step, and we could not confirm what was saved. "
                "Go back to see what is saved.")
STRANDED = ("{name}'s saved answers and its recorded choice about a Board do not agree, so step 2 cannot be "
            "finished from this page. Nothing more has been recorded. Ask INTEVIA Support for help.")


class OppositeChoice(Exception):
    pass


def _state(data, kept):
    state = {
        "constitution": data.get("constitution", ""), "start_without": data.get("start_without") == "1",
        "title": (data.get("title") or "").strip(), "date": (data.get("date") or "").strip(),
        "board": data.get("board", ""), "votes": data.get("votes", ""),
        "agreed": data.get("agreed", "") if data.get("agreed", "") in library_policy.AGREED_BY else "",
        "resolution": (data.get("resolution") or "").strip(),
        "on_board": data.get("on_board", "") if data.get("on_board", "") in answers.ON_BOARD else "",
        "smallest": (data.get("smallest") or "").strip(), "seats": (data.get("seats") or "").strip(),
    }
    if state["constitution"] not in (YES, NOT_YET, NOT_SURE, NO):
        state["constitution"] = ""
    if kept and not data:
        # Answers kept by an earlier press are shown again, never asked afresh.
        state.update(constitution=YES, title=kept.document_title, date=kept.document_date.isoformat(),
                     agreed=kept.agreed_by, resolution=kept.agreed_resolution)
        if kept.smallest_board is not None:
            state.update(board=YES, smallest=str(kept.smallest_board), seats=str(kept.board_seats),
                         on_board=kept.founder_on_board)
        else:
            state.update(board=NO)
    state["guidance"] = state["constitution"] in (NOT_YET, NOT_SURE) and not state["start_without"]
    state["no_constitution"] = state["constitution"] == NO or (
        state["constitution"] in (NOT_YET, NOT_SURE) and state["start_without"])
    state["ask_board"] = state["constitution"] == YES
    state["ask_numbers"] = state["ask_board"] and state["board"] == YES
    state["minimum"] = _number(state["smallest"])
    state["too_small"] = state["ask_numbers"] and state["minimum"] is not None and state["minimum"] < FLOOR
    state["with_board"] = (state["ask_numbers"] and state["minimum"] is not None and not state["too_small"]
                           and _number(state["seats"]) is not None)
    state["ask_votes"] = state["no_constitution"] or state["too_small"] or (
        state["ask_board"] and state["board"] == NO)
    return state


def _number(text):
    return int(text) if text.isascii() and text.isdigit() and 0 < int(text) <= 32767 else None


def _adopted_on(text):
    for shape in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, shape).date()
        except ValueError:
            continue
    return None


def _asks_on_board(organisation):
    # Asked of every founder with a Board but one: answers kept before the question existed are never replaced, and
    # that step is finished as it was begun.
    kept = answers.kept(organisation)
    return kept is None or bool(kept.founder_on_board)


def _page(request, organisation, journey, state, errors=(), status=200, saved_without="", sources=None):
    command = signing.dumps([[conceive._scope(request), str(organisation.organism_id)], uuid4().hex], salt=_SALT)
    differs = constitution_import.size_differs(organisation, state.get("smallest", ""), state.get("seats", ""))
    return render(request, "core/founding/germinate.html", {
        "size_differs": differs, "size_seen": f'{state.get("smallest", "")}-{state.get("seats", "")}' if differs else "",
        "journey": journey, "state": state, "errors": list(errors), "command": command,
        "ask_on_board": state["with_board"] and _asks_on_board(organisation),
        "can_vote_at": board_seats._number(max(FLOOR, state["minimum"] or FLOOR)),
        "voting_needs_a_board": VOTING_NEEDS_A_BOARD, "too_small": TOO_SMALL, "saved_without": saved_without,
        "sources": sources or {}, "agreed_choices": list(library_policy.AGREED_BY.items()),
        "declaration": library_policy.OWN_DOCUMENT, "import_open": progress.import_open(),
        "copy_approved": constitution_import.approved(organisation) is not None,
        # A kept copy is named as soon as the step opens, before any answer is given (direction 301).
        "copy_kept": "" if state.get("ask_board") else constitution_import.kept_shut(organisation),
        # An approved copy has filled the answers already, and nothing is said of a file.
        "import_shut": [words for words in ("" if constitution_import.approved(organisation) else constitution_import.TYPE_IT,
                                            constitution_import.kept_shut(organisation)) if words],
    }, status=status)


def _agreed(organisation, state):
    # Answers already kept are never asked afresh. A row kept before this question existed has no answer to it,
    # and keeps none: the record then says it is not known.
    kept = answers.kept(organisation)
    if kept is not None:
        state["agreed"], state["resolution"] = kept.agreed_by, kept.agreed_resolution
        return True
    return bool(state["agreed"])


def _refused(request, organisation, journey, state, cause, words, status=400):
    log.warning("Germinate refused. %s", cause)
    return _page(request, organisation, journey, state, [words], status)


def _mismatch(request, organisation, journey):
    # Every route is compared with the answers already saved, their absence included, before
    # governance is put in force. The saved choices are shown, never the ones just sent.
    log.warning("Germinate refused. The answers sent differ from the answers already saved.")
    saved = _state({}, answers.kept_for(request.intevia_identity, organisation))
    return _page(request, organisation, journey, saved, [MISMATCH], 409)


def _route_on_record(organisation):
    # The choice of governance in force, or the one a stopped press saved without putting it in force.
    # True with a Board, False without, None when no choice is on the record.
    chosen = (drafts.in_force(organisation, Action.EFFECT_GOVERNANCE_CONFIGURATION)
              or drafts.pending(organisation, Action.EFFECT_GOVERNANCE_CONFIGURATION))
    return None if chosen is None else bool(chosen.governance_enabled)


def _other_route_saved(organisation, board):
    # A choice on the record stands, in force or saved by a stopped press. A press by the other
    # route is refused before it writes an answer or a setting.
    recorded = _route_on_record(organisation)
    return recorded is not None and recorded != board


def stranded(organisation):
    # Saved answers that ask for a Board with governance in force without one, or the reverse. No press
    # on these pages can finish that: the answers are never replaced and the choice in force stands.
    # The choice in force is compared or, where none is, the one a stopped press saved: Continue would
    # put that saved choice in force.
    kept = answers.kept(organisation)
    recorded = _route_on_record(organisation)
    if kept is None or recorded is None:
        return False
    wants_board = kept.smallest_board is not None and kept.smallest_board >= FLOOR
    return wants_board != recorded


def stranded_words(organisation, name):
    return STRANDED.format(name=name, support=settings.INTEVIA_SUPPORT_ADDRESS) if stranded(organisation) else ""


def _route_refused(request, organisation, journey, state, board):
    log.warning("Germinate refused. A choice of governance by the other route is already saved.")
    return _page(request, organisation, journey, state, [ROUTE_SAVED_WITHOUT if board else ROUTE_SAVED_WITH], 409)


def _chosen(organisation):
    return models.LivingOrganismEvent.objects.filter(
        living_organism=organisation, action=Action.EFFECT_GOVERNANCE_CONFIGURATION.value).exists()


def governance_in_force(request, organisation, key, preset):
    current = drafts.in_force(organisation, Action.EFFECT_GOVERNANCE_CONFIGURATION)
    if current is not None and bool(current.governance_enabled) != bool(preset["governance_enabled"]):
        # The opposite choice is in force. That is never this press's success.
        raise OppositeChoice()
    if current is not None or _chosen(organisation):
        # An earlier press already put this same choice in force; it is not recorded twice.
        return
    # Main has no field for a preset on a setting's first version. The request reference,
    # which the record keeps, names the preset and its version.
    label = preset["name"].lower().replace(" ", "-") + "-v" + str(preset["version"])
    # A version saved by a stopped press is found and finished; a second one is never saved.
    drafts.put_in_force(request, organisation, Action.EFFECT_GOVERNANCE_CONFIGURATION, key, "GOVERNANCE", dict(
        cq_active=preset["cq_active"], governance_enabled=preset["governance_enabled"],
        inherit_portal_cq_settings=False, require_cq_to_change_lo_settings=False,
        require_cq_to_change_application_question=False), label=label)


def board_in_place(request, organisation, key, seats):
    # The order main's operator command uses: the arrangement, the dormant Board, and the founder's own seat where
    # the founder said that they are on the Board. Nobody else is seated here (direction 313).
    # Each step is read from the record first, so a press that stopped part-way is finished, not repeated.
    service = boards.OrganismGovernanceService(
        authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now)
    ours = dict(credential=request.user, living_organism_uuid=organisation.organism_id)

    def keys(step):
        return dict(request_reference=f"birth:{key}:{step}", idempotency_key=f"{key}:{step}")

    rule = models.GovernedRule.objects.filter(
        scope_kind="LIVING_ORGANISM", scope_organism=organisation, code="GOVERNANCE_CONSTITUTION").first()
    if rule is None:
        at = database_now()
        body = {"seats": [dict(seat_id=f"trustee-{n}", eligibility="LO_MEMBER", admission_route="APPOINTMENT",
                               deciding_body="office:LO_COORDINATOR", term=None, vacancy_rule="BY_SEAT_ROUTE",
                               effective_from=at.isoformat()) for n in range(seats)],
                "officer_roles": [], "election_schedule": None}
        service.adopt_governing_instrument(boards.AdoptGoverningInstrumentCommand(
            **ours, **keys("ARRANGEMENT"), rule_uuid=uuid4(), version=1, body=body, effective_from=at,
            effective_at=at))
        rule = models.GovernedRule.objects.get(
            scope_kind="LIVING_ORGANISM", scope_organism=organisation, code="GOVERNANCE_CONSTITUTION")
    circle = models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").first()
    if circle is None:
        service.create_governance_circle(boards.CreateGovernanceCircleCommand(
            **ours, **keys("BOARD"), effective_at=database_now()))
        circle = models.Circle.objects.get(parent_organism=organisation, kind="GOVERNANCE")
    if not progress.founders_seat_owed(answers.kept(organisation)):
        return
    seated = models.CircleParticipation.objects.filter(
        circle=circle, seat_id=FOUNDER_SEAT, seat_rule_uuid=rule.rule_uuid,
        membership__identity=request.intevia_identity)
    if not seated.exists():
        service.seat_governance_circle(boards.SeatFoundingGovernanceCircleCommand(
            **ours, **keys("FOUNDER-SEAT"), circle_uuid=circle.circle_uuid, seat_rule_uuid=rule.rule_uuid,
            seat_id=FOUNDER_SEAT, effective_at=database_now()))


def unfinished(organisation):
    """The Board numbers kept by a Germinate press that has not finished, or None."""
    kept = answers.kept(organisation)
    return kept if kept and kept.smallest_board is not None and kept.smallest_board >= FLOOR else None


def stopped_without_board(organisation):
    # A press to start without a Board saved its choice and stopped before putting it in force.
    if unfinished(organisation) is not None or _chosen(organisation):
        return False
    saved = drafts.pending(organisation, Action.EFFECT_GOVERNANCE_CONFIGURATION)
    return saved is not None and not saved.governance_enabled


def resumable(organisation):
    # What the coming-back page can finish with one press: either stopped route.
    return unfinished(organisation) is not None or stopped_without_board(organisation)


def finish(request, organisation, key):
    # Called from the coming-back page. Whatever the stopped press recorded is read and left alone.
    if stranded(organisation):
        # Compared again before anything is written. Both records stay as they are.
        raise OppositeChoice()
    if stopped_without_board(organisation):
        # The saved choice is put in force as it was saved. Nothing is asked again and no second one is saved.
        governance_in_force(request, organisation, key, presets.for_answers(board=False))
        return
    kept = unfinished(organisation)
    governance_in_force(request, organisation, key, presets.for_answers(board=True))
    board_in_place(request, organisation, key, kept.board_seats)


def _stopped_words(organisation):
    # What a press that gave no answer left behind, read before anything is said. None when the step is
    # finished after all: the reply was lost after its last act.
    try:
        if progress.read(organisation)["next"] != progress.GERMINATE:
            return None
        if stranded(organisation):
            # The coming-back page says so itself, with its help card. No other message is true there.
            return ""
        if resumable(organisation):
            # Continue is promised here alone, where the step is unfinished and Continue can finish it.
            return HALF
        if _route_on_record(organisation) is not None:
            return SAVED
        return KEPT if answers.kept(organisation) is not None else NOT_SAVED
    except Exception as exc:
        log.error("Germinate could not read what the stopped press saved. %s", type(exc).__name__)
        return SAVED_UNREAD


def _germinate_with_board(request, organisation, journey, state, key):
    adopted_on, smallest, seats = _adopted_on(state["date"]), state["minimum"], _number(state["seats"])
    if not state["title"]:
        return _refused(request, organisation, journey, state, "No title.", answers.TITLE)
    if adopted_on is None:
        return _refused(request, organisation, journey, state, "No usable date.", answers.DATE)
    if not _agreed(organisation, state):
        return _refused(request, organisation, journey, state, "Who agreed it unanswered.", answers.AGREED)
    if not state["on_board"] and _asks_on_board(organisation):
        return _refused(request, organisation, journey, state, "Whether the founder is on the Board unanswered.", UNANSWERED)
    if (answers.kept(organisation) is None and constitution_import.size_differs(organisation, smallest, seats)
            and request.POST.get("size_seen") != f"{smallest}-{seats}"):
        # The founder is shown the difference once, with both numbers, and presses again to go on with it.
        log.info("Germinate paused. The Board size entered differs from the constitution's clause.")
        return _page(request, organisation, journey, state)
    if _other_route_saved(organisation, True):
        return _route_refused(request, organisation, journey, state, True)
    try:
        answers.keep(request.intevia_identity, organisation, title=state["title"], adopted_on=adopted_on,
                     smallest_board=smallest, board_seats=seats, agreed_by=state["agreed"],
                     agreed_resolution=state["resolution"], founder_on_board=state["on_board"])
    except answers.AnswersRefused as exc:
        if str(exc) == answers.ALREADY:
            return _mismatch(request, organisation, journey)
        return _page(request, organisation, journey, state, [str(exc)], 400)
    try:
        governance_in_force(request, organisation, key, presets.for_answers(board=True))
        board_in_place(request, organisation, key, seats)
        done = progress.read(organisation)["next"] == progress.BIRTH
    except Exception as exc:
        # Refusal and driver errors can contain private parameters.
        log.error("Germinate with a Board failed. %s %s", type(exc).__name__,
                  getattr(getattr(exc, "refusal_code", None), "value", ""))
        done = False
    words = None if done else _stopped_words(organisation)
    if words is not None:
        if words:
            messages.warning(request, words)
        return redirect("founding-continue", org=organisation.organism_id)
    messages.success(request, f"{journey['name']} is germinated.")
    return redirect("founding-continue", org=organisation.organism_id)


def _germinate_without_board(request, organisation, journey, state, key):
    adopted_on = None
    if state["constitution"] == YES:
        adopted_on = _adopted_on(state["date"])
        if not state["title"]:
            return _refused(request, organisation, journey, state, "No title.", answers.TITLE)
        if adopted_on is None:
            return _refused(request, organisation, journey, state, "No usable date.", answers.DATE)
        if not _agreed(organisation, state):
            return _refused(request, organisation, journey, state, "Who agreed it unanswered.", answers.AGREED)
    if state["votes"] != NO:
        return _refused(request, organisation, journey, state, "Vote question unanswered.", UNANSWERED)
    if _other_route_saved(organisation, False):
        return _route_refused(request, organisation, journey, state, False)
    if adopted_on is None and answers.kept(organisation) is not None:
        # This route gives no governing document, and one is already saved from an earlier press.
        return _mismatch(request, organisation, journey)
    try:
        if adopted_on is not None:
            # A Board the document allows but INTEVIA does not run is still what the document says.
            small = state["too_small"] and _number(state["seats"]) is not None
            answers.keep(request.intevia_identity, organisation, title=state["title"], adopted_on=adopted_on,
                         smallest_board=state["minimum"] if small else None,
                         board_seats=_number(state["seats"]) if small else None, agreed_by=state["agreed"],
                         agreed_resolution=state["resolution"])
    except answers.AnswersRefused as exc:
        if str(exc) == answers.ALREADY:
            return _mismatch(request, organisation, journey)
        return _page(request, organisation, journey, state, [str(exc)], 400)
    try:
        governance_in_force(request, organisation, key, presets.for_answers(board=False))
        done = progress.read(organisation)["next"] == progress.BIRTH
    except Exception as exc:
        # Refusal and driver errors can contain private parameters.
        log.error("Germinate failed. %s %s", type(exc).__name__,
                  getattr(getattr(exc, "refusal_code", None), "value", ""))
        done = False
    words = None if done else _stopped_words(organisation)
    if words is not None:
        if words:
            messages.warning(request, words)
        return redirect("founding-continue", org=organisation.organism_id)
    messages.success(request, f"{journey['name']} is germinated.")
    return redirect("founding-continue", org=organisation.organism_id)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def germinate(request, org):
    organisation = models.LivingOrganism.objects.filter(
        organism_id=org, founder_identity=request.intevia_identity).first()
    if organisation is None:
        log.warning("Germinate refused. Not this person's organisation.")
        return render(request, "core/organisation_unavailable.html",
                      {"refused_submission": request.method == "POST"}, status=404)
    if request.method != "POST":
        return _open(request, org, organisation)
    try:
        # One press at a time for one organisation. Everything below is read after the hold is taken.
        with press.hold(organisation):
            return _open(request, org, organisation)
    except press.Taken:
        return press.busy(request, "Germinate")


def _open(request, org, organisation):
    try:
        journey = progress.read(organisation)
        kept = answers.kept_for(request.intevia_identity, organisation)
        stuck = journey["next"] == progress.GERMINATE and stranded(organisation)
    except Exception as exc:
        log.error("Germinate could not read the organisation. %s", type(exc).__name__)
        return render(request, "core/founding/continue.html", {
            "error": "We could not open this page. Nothing has changed. Please try again."}, status=503)
    if journey["next"] != progress.GERMINATE:
        # Already germinated, or Conceive is unfinished: the coming-back page says which.
        return redirect("founding-continue", org=org)
    if stuck:
        # No press here can finish it. The coming-back page says so, and what the founder can do.
        log.warning("Germinate refused. The saved answers and the choice of governance on the record do not agree.")
        return redirect("founding-continue", org=org)
    if request.method != "POST":
        state = _state({}, kept)
        sources = {}
        if kept is None:
            # What the founder confirmed while checking their constitution is shown filled in, each with its
            # source. They still read it here and press Germinate themselves.
            found, sources = constitution_import.filled(organisation)
            if found:
                state = _state(found, None)
        saved = stopped_without_board(organisation)
        if saved and kept is not None:
            # The saved route answered the vote question too; it is shown again with the kept answers.
            state = _state({"constitution": YES, "title": state["title"], "date": state["date"], "board": state["board"],
                            "agreed": state["agreed"], "resolution": state["resolution"],
                            "smallest": state["smallest"], "seats": state["seats"], "votes": NO}, None)
        return _page(request, organisation, journey, state, saved_without=ROUTE_SAVED_WITHOUT if saved else "",
                     sources=sources)
    state = _state(request.POST, None)
    try:
        binding, key = signing.loads(request.POST.get("command", ""), salt=_SALT, max_age=6 * 3600)
        if binding != [conceive._scope(request), str(org)] or type(key) is not str:
            raise ValueError("another session")
    except (signing.BadSignature, ValueError, TypeError):
        return _refused(request, organisation, journey, state, "Confirmation missing, old or from another session.", STALE)
    act = request.POST.get("act", "")
    if act == "wait" and state["guidance"]:
        log.info("Germinate left waiting for a constitution. Nothing recorded.")
        messages.info(request, WAITING)
        return redirect("founding-continue", org=org)
    if act == "start" and state["constitution"] in (NOT_YET, NOT_SURE):
        return _page(request, organisation, journey, _state({**request.POST.dict(), "start_without": "1"}, None))
    if act != "germinate":
        return _page(request, organisation, journey, state)
    if state["ask_numbers"] and (state["minimum"] is None or _number(state["seats"]) is None):
        return _refused(request, organisation, journey, state, "A Board number is missing or not whole.",
                        answers.WHOLE)
    from core.demonstration import room
    if room(organisation.pk) and (not state["with_board"] or state["on_board"] != "yes"):
        return _page(request, organisation, journey, state,
                     ["For a demonstration, choose a Board with yourself as a trustee."], 400)
    if state["ask_votes"]:
        return _germinate_without_board(request, organisation, journey, state, key)
    if state["with_board"]:
        return _germinate_with_board(request, organisation, journey, state, key)
    return _refused(request, organisation, journey, state, "A question is unanswered.", UNANSWERED)
