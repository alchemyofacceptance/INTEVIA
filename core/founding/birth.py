"""Step 3 of 3 of Birthing: the founder chooses how people join, checks the record and births the organisation."""

import logging
from uuid import uuid4, uuid5

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connection, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models, voting_rules
from core.cache import personal_response
from core.founding import (answers, conceive, constitution_import, constitution_words, drafts, entry,
                           governing_document, press, progress)
from core.organism_contract import OrganismAction as Action
from src.intevia.services import care_assistance, library_policy
from src.intevia.services import organism_application_service as applications
from src.intevia.services import organism_formation_service as formation
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority

log = logging.getLogger(__name__)
_SALT = "founding.birth"
QUESTION = "Why would you like to join?"
PLANS = {"free": ("FREE", "Free"), "beta": ("COMPLIMENTARY_BETA", "Complimentary Beta")}
PLAN = "Choose your plan."
ACCEPT = "Tick the box to accept the plan's terms."
# INTEVIA's own organisation opens ten Circles at once (root_circles.INVENTORY), and the plan chosen at Birth
# is recorded for good.
ROOT_PLAN = ("INTEVIA's own organisation opens ten Circles, more than the Free plan holds. "
             "Choose Complimentary Beta. Nothing has changed.")
NO_TERMS = "INTEVIA's plan terms are not published yet. Nothing has changed. Please try again later."
TERMS_CHANGED = "The plan's terms have changed. Nothing has changed for your organisation. Read the new version and tick the box again."
TERMS_CHANGED_LATE = ("The plan's terms changed before {name} could be born. It is not born. "
                      "What was recorded so far is kept. Read the new version and tick the box again.")
# Said when the record could not be read after Birth was tried. Born or not is never guessed.
BIRTH_UNREAD = ("We could not confirm whether {name} is born. What was recorded is kept. "
                "Go back to see what is recorded before you press again.")
RECORD_CHANGED = ("Some of these choices were recorded while this page was open. Nothing more has changed. "
                  "What is recorded is shown below. Choose again for what is still open.")
# Said when a resumed press finds other choices on the record. It names them and does not say when they changed.
RECORD_DIFFERS = ("What is recorded for {what} differs from what you confirmed. Nothing more has changed. "
                  "What is recorded is shown below. Choose again for what is still open.")
NOTHING_CHANGED = "Nothing has changed."
STALE = "This page was open too long or in another session. Nothing has changed. Check your choices and press again."
# "Nothing is lost" is said only where the record shows it. Here the record keeps what was recorded so far.
NOT_KEPT = ("INTEVIA could not save your answers about voting.", "It asks you again before voting is switched on.")
VOTING_UNREAD = ("INTEVIA could not read your voting rules.", "You can still finish Birth.",
                 "Then check the rules on How your organisation votes.")
HALF = "We couldn't finish that step. What was recorded so far is kept. Choose Continue to finish it."
STOPPED_EFFECT = "What was recorded so far is kept. Choose Continue to finish it."
BORN_DOCUMENT_OWED = "{name} is born. Its governing document is not recorded yet. Nothing is lost."
BORN_DOCUMENT_UNREAD = "{name} is born. We could not confirm whether its governing document is recorded. Nothing is lost."
# The voting switch as it is read. The Board's opening is said in the Board row, apart from this.
VOTING_WITH_BOARD = {True: "On. Voting has its own switch.", False: "Off. Voting has its own switch.",
                     None: "Not read just now. Voting has its own switch."}
# With no Board the preset leaves voting off. The switch is read all the same, and never assumed.
VOTING_WITHOUT_BOARD = {True: "On", False: "Off", None: "Not read just now"}


# Who takes the Board's first seat, where the founder said at Germinate that they are not on the Board (direction 313).
FIRST_SEAT = {"no": "Not taken. You hold no seat on the Board, and you stay its Organisation Coordinator.",
              "not_yet": "Not taken. You hold no seat on the Board for now, and you stay its Organisation Coordinator."}


class RecordDiffers(Exception):
    pass


def _session_key(organisation):
    return "founding-birth:" + str(organisation.organism_id)


def _done(organisation, action):
    return models.LivingOrganismEvent.objects.filter(living_organism=organisation, action=action).exists()


def terms_in_force():
    # Main keeps accepted plan texts by version and has no marker for the one in force. The newest is offered.
    return models.OrganismEntitlementPolicyText.objects.order_by("-policy_version").first()


def check(organisation, person):
    """What the record already says, for "Check before you birth it". Nothing here is asked."""
    details = models.LOFoundingContentVersion.objects.filter(living_organism=organisation).order_by("version").first()
    kept = answers.kept_for(person, organisation)
    board = models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").first()
    rows = []
    if kept:
        rows.append(("Constitution", f"{kept.document_title}, {kept.document_date.day} "
                                     f"{kept.document_date:%B %Y}. Recorded when you birth it."))
    if board:
        rule = models.GovernedRule.objects.filter(
            scope_kind="LIVING_ORGANISM", scope_organism=organisation, code="GOVERNANCE_CONSTITUTION").first()
        seats = len(rule.body.get("seats") or []) if rule and type(rule.body) is dict else None
        minimum = kept.smallest_board if kept else None
        rows += [("Board", f"{seats} seats. The Board can be opened once voting is on and {minimum} people are seated."),
                 ("First seat", FIRST_SEAT.get(kept.founder_on_board if kept else "", person.display_name)), ("Voting", VOTING_WITH_BOARD[progress.voting_switch(organisation)]),
                 ("Votes show names", "Yes"), ("Share that carries a vote", "More than half of votes cast")]
    else:
        rows += [("Decisions", "You decide as Organisation Coordinator. Each decision is recorded."),
                 ("Board", "None"), ("Voting", VOTING_WITHOUT_BOARD[progress.voting_switch(organisation)])]
    if kept:
        rows.append(("Recorded as", "Sole-member Organisation Coordinator decision, straight after Birth"))
    return {"rows": rows, "name": details.name if details else "", "purpose": details.purpose if details else "",
            "vision": (details.vision or "") if details else ""}


def record_state(organisation):
    """What of Birth's own choices the record already holds: in force, or saved by a stopped step."""
    joining = drafts.in_force(organisation, Action.EFFECT_APPLICATION_SETTINGS)
    saved = joining or drafts.pending(organisation, Action.EFFECT_APPLICATION_SETTINGS)
    care = None
    if _done(organisation, "SET_CARE_ASSISTANCE"):
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled FROM public.core_careassistancesettingact WHERE organism_id=%s "
                           "ORDER BY version DESC LIMIT 1", [organisation.pk])
            row = cursor.fetchone()
        care = bool(row[0]) if row else None
    return {"joining": (bool(saved.applications_open), bool(saved.directory_listed)) if saved else None,
            "joining_in_force": joining is not None,
            "question": drafts.in_force(organisation, Action.EFFECT_APPLICATION_QUESTION) is not None,
            "care": care}


def _mark(state):
    # The signed form carries this. It changes whenever a step is recorded after the page was shown.
    return repr((state["joining"], state["joining_in_force"], state["question"], state["care"]))


def _choices(data, held=None):
    held = held or {}
    return {"applications": data.get("applications") == "on" if data else bool(held.get("applications")),
            "directory": data.get("directory") == "on" if data else bool(held.get("directory")),
            "care": data.get("care", "on") != "off" if data else held.get("care", True),
            "plan": (data.get("plan") if data.get("plan") in PLANS else "") if data else held.get("plan", ""),
            "accept": data.get("accept") == "on"}


def _page(request, organisation, journey, choices, errors=(), status=200):
    # A page shown again recorded no agreement, so it never carries the tick over. The other choices stay.
    choices = dict(choices, accept=False)
    terms = terms_in_force()
    state = record_state(organisation)
    # The form belongs to what was on the record, and to the terms, when it was shown.
    command = signing.dumps([[conceive._scope(request), str(organisation.organism_id)], uuid4().hex, _mark(state),
                             terms.policy_version if terms else 0, terms.text_sha256 if terms else ""], salt=_SALT)
    return render(request, "core/founding/birth.html", {
        "journey": journey, "choices": choices, "errors": list(errors), "command": command, "terms": terms,
        "no_terms": NO_TERMS if terms is None else "", "check": check(organisation, request.intevia_identity),
        "recorded": state, "voting": _voting(organisation), "voting_unread": VOTING_UNREAD,
        # A copy of the constitution still open: it can be checked now, or after the organisation is born.
        "copy_waiting": constitution_import.waits(organisation) and constitution_import.WAITING,
        "copy_kept": constitution_import.kept_shut(organisation),
        # Answers kept before Germinate asked who agreed the document: the founder is asked here, once.
        "ask_agreed": answers.unanswered(organisation),
        "agreed_choices": list(library_policy.AGREED_BY.items()), "declaration": library_policy.OWN_DOCUMENT, "agreed": request.POST.get("agreed", ""),
    }, status=status)


def _voting(organisation):
    # How the organisation will vote, as the founder's answers about the constitution have it. Birth never waits on it.
    try:
        shown = voting_rules.for_organisation(organisation)
        if constitution_import.waits(organisation):
            shown["correct_url"] = reverse("founding-constitution-list", args=[organisation.organism_id])
        elif constitution_import.approved(organisation) is not None:
            # An approved copy cannot be edited, so no link is offered that leads nowhere (direction 212).
            shown["correct_later"] = constitution_import.PUT_RIGHT_LATER
            shown["nothing_found"] = True
        state = voting_rules.constitution(organisation)
        if state == voting_rules.UNREAD:
            # The founder has a constitution, and INTEVIA has no approved copy of it: how its rules are kept meanwhile.
            shown["not_read"] = constitution_import.BY_HAND
        elif state == voting_rules.NO_CONSTITUTION:
            shown["usual"] = constitution_import.USUAL_RULES
        return shown
    except Exception as exc:
        log.error("Birth could not read how the organisation votes. %s", type(exc).__name__)
        return None


def _refused(request, organisation, journey, choices, cause, words, status=400):
    log.warning("Birth refused. %s", cause)
    return _page(request, organisation, journey, choices, [words], status)


def acts(request, organisation, key, chosen):
    """The acts of Birth in order. Each is read from the record first, so a repeat or a finish records nothing twice."""
    user, org = request.user, organisation.organism_id
    # Every choice the record already holds is compared with what this press confirmed, before any act.
    # A press never finishes another press's choices as its own.
    recorded, differing = record_state(organisation), []
    if recorded["joining"] is not None and recorded["joining"] != (chosen["applications"], chosen["directory"]):
        differing.append("how people join")
    if recorded["care"] is not None and recorded["care"] != chosen["care"]:
        differing.append("CARE assistance")
    plan = models.LOApplicationSettingsVersion.objects.filter(
        living_organism=organisation, entitlement_choice__isnull=False,
    ).order_by("-pk").values_list("entitlement_choice", flat=True).first()
    if plan is not None and plan != chosen["offering"]:
        differing.append("the plan")
    if differing:
        # Every recorded choice that differs is named, in one sentence.
        raise RecordDiffers(" and ".join(filter(None, [", ".join(differing[:-1]), differing[-1]])))

    def keys(step):
        return dict(request_reference=f"birth:{key}:{step}", idempotency_key=f"{key}:{step}")

    # A version saved by a stopped step holds the choices of that step. It is finished as it was saved.
    drafts.put_in_force(request, organisation, Action.EFFECT_APPLICATION_SETTINGS, key, "JOINING", dict(
        applications_open=chosen["applications"], directory_listed=chosen["directory"], expected_settings_uuid=None),
        confirm=lambda version: (version.applications_open, version.directory_listed))
    drafts.put_in_force(request, organisation, Action.EFFECT_APPLICATION_QUESTION, key, "QUESTION",
                        dict(question_text=QUESTION, answer_format="LONG_ANSWER"))
    if not _done(organisation, "SET_CARE_ASSISTANCE"):
        receipt = care_assistance.set_assistance(
            credential=user, organism_uuid=org, enabled=chosen["care"], predecessor=None,
            request_uuid=uuid5(org, "founding-birth:care:" + key))
        if receipt.get("status") != "recorded":
            raise RuntimeError("CARE choice not recorded")
    if progress.read(organisation)["phase"] == "GERMINATING":
        formation.OrganismPhaseAdvanceService(clock=database_now).advance_phase(formation.PhaseAdvanceCommand(
            credential=user, living_organism_uuid=org, from_phase="GERMINATING", to_phase="BIRTHING",
            **keys("PHASE")))
    if not models.LOBirthingSnapshot.objects.filter(living_organism=organisation).exists():
        # The committee question is asked when the Board opens, so no choice is sent here.
        # The agreement is compared with the plan terms in force inside Birth's own transaction.
        service = formation.OrganismBirthingService(clock=database_now, require_plan_terms_in_force=True)
        service.birth_living_organism(formation.BirthingCommand(
            credential=user, living_organism_uuid=org, offering_choice=chosen["offering"],
            policy_version=chosen["policy_version"], policy_text_sha256=chosen["policy_digest"], **keys("BIRTH")))


def born(organisation):
    return (models.LOBirthingSnapshot.objects.filter(living_organism=organisation).exists()
            and progress.read(organisation)["next"] == progress.BORN)


def held(request, organisation):
    """The choices of the founder's last Birth form, kept in this session, or None."""
    return request.session.get(_session_key(organisation))


def unfinished(request, organisation):
    """The whole choices of a Birth that was started and stopped, plan and agreement included, or None."""
    choices = held(request, organisation)
    return choices if choices and choices.get("offering") and not born(organisation) else None


def terms_agreed(chosen):
    """Whether the agreement these choices carry is to the terms in force now: the version and its digest both."""
    terms = terms_in_force()
    return (terms is not None and chosen.get("policy_version") == terms.policy_version
            and chosen.get("policy_digest") == terms.text_sha256)


def complete(request, organisation, key, chosen):
    """Run the acts, read the record back, then record the governing document outside Birth's own transaction.

    Returns "born", "stopped", "terms" when the agreement is to terms no longer in force and nothing was done,
    or "differs" when the record holds another choice than this press confirmed and nothing was done.
    """
    name = check(organisation, request.intevia_identity)["name"]
    if not terms_agreed(chosen):
        # The choices stay for the form; the agreement does not. The founder reads and accepts again.
        log.warning("Birth refused. The plan's terms changed after they were accepted.")
        request.session[_session_key(organisation)] = {
            k: v for k, v in chosen.items() if k not in ("offering", "policy_version", "policy_digest")}
        messages.warning(request, TERMS_CHANGED)
        return "terms"
    # The choices are held before the first act, so a stop at any point can be resumed with them.
    request.session[_session_key(organisation)] = chosen
    request.session.save()
    unread = False
    try:
        acts(request, organisation, key, chosen)
        done = born(organisation)
    except RecordDiffers as differs:
        # The record is shown, the agreement is dropped and the founder is asked again.
        log.warning("Birth refused. The record holds another choice of %s than this press confirmed. "
                    "Nothing recorded.", differs)
        request.session[_session_key(organisation)] = {
            k: v for k, v in chosen.items() if k not in ("offering", "policy_version", "policy_digest")}
        messages.warning(request, RECORD_DIFFERS.format(what=differs))
        return "differs"
    except Exception as exc:
        # Refusal and driver errors can contain private parameters.
        log.error("Birth failed. %s %s", type(exc).__name__, getattr(getattr(exc, "refusal_code", None), "value", ""))
        # A failure straight after Birth is not a failed Birth. The snapshot and the birth event are read again
        # before anything is said to have failed.
        try:
            done = born(organisation)
        except Exception as again:
            log.error("Birth could not be read back. %s", type(again).__name__)
            done, unread = False, True
    if unread:
        # Birth may have been recorded. Nothing is said of the terms or of a failure. The choices stay held,
        # so the coming-back page reads the record and offers what is true then.
        messages.warning(request, BIRTH_UNREAD.format(name=name))
        return "stopped"
    if not done:
        try:
            agreed = terms_agreed(chosen)
        except Exception as unread:
            log.error("Birth could not read the plan terms in force. %s", type(unread).__name__)
            agreed = True
        if not agreed:
            # The terms were replaced after this press began. Birth compared them inside its own transaction and
            # recorded no agreement. The choices stay for the form; the founder reads and accepts again.
            log.warning("Birth refused. The plan's terms changed before Birth was recorded.")
            request.session[_session_key(organisation)] = {
                k: v for k, v in chosen.items() if k not in ("offering", "policy_version", "policy_digest")}
            messages.warning(request, TERMS_CHANGED_LATE.format(name=name))
            return "terms"
        messages.warning(request, HALF)
        return "stopped"
    request.session.pop(_session_key(organisation), None)
    try:
        if answers.kept(organisation) is not None:
            governing_document.record(request.user, request.intevia_identity, organisation)
        # The founder's approved copy of the constitution, where there is one. Birth never waits on it.
        constitution_words.record_quietly(request.user, request.intevia_identity, organisation)
        messages.success(request, f"{name} is born.")
    except Exception as exc:
        # Birth stands. The reply can be lost just after the document is adopted, so the record is read
        # before the founder is told either way. The coming-back page carries the red card and its button.
        log.error("Born; recording the governing document gave no answer. %s", type(exc).__name__)
        try:
            owed = governing_document.owed(request.user, organisation)
        except Exception as unread:
            log.error("Born; the governing document could not be read back. %s", type(unread).__name__)
            owed = None
        # Adopted and not read back is said as "could not confirm": the adoption answered yes, so "not recorded yet"
        # would be untrue (direction 139, box 3).
        unconfirmed = isinstance(exc, governing_document.DocumentRefused) and str(exc) == governing_document.UNCONFIRMED
        if owed is None or (owed and unconfirmed):
            # The next page reads the record again. It is told what this one knew, so the two agree (direction 155).
            governing_document.carry_unconfirmed(request, organisation, True)
            messages.warning(request, BORN_DOCUMENT_UNREAD.format(name=name))
        elif owed:
            messages.warning(request, BORN_DOCUMENT_OWED.format(name=name))
        else:
            messages.success(request, f"{name} is born.")
    return "born"


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def birth(request, org):
    organisation = models.LivingOrganism.objects.filter(
        organism_id=org, founder_identity=request.intevia_identity).first()
    if organisation is None:
        log.warning("Birth refused. Not this person's organisation.")
        return render(request, "core/organisation_unavailable.html",
                      {"refused_submission": request.method == "POST"}, status=404)
    if request.method != "POST":
        return _open(request, org, organisation)
    try:
        # One press at a time for one organisation. Everything below is read after the hold is taken.
        with press.hold(organisation):
            return _open(request, org, organisation)
    except press.Taken:
        return press.busy(request, "Birth")


def _open(request, org, organisation):
    try:
        journey = progress.read(organisation)
    except Exception as exc:
        log.error("Birth could not read the organisation. %s", type(exc).__name__)
        return render(request, "core/founding/continue.html", {
            "error": "We could not open this page. Nothing has changed. Please try again."}, status=503)
    if journey["next"] != progress.BIRTH:
        return redirect("founding-continue", org=org)
    # Two-factor authentication comes before Birthing starts. It is read again here, before the first act.
    waiting = entry.unmet(request.intevia_identity, reverse("founding-birth", args=[org]))
    if waiting:
        for step in waiting:
            log.warning("Birth refused. %s", step["cause"])
        # Each step that is not met is named once, by its own card on the page. A press is also told, once and
        # in red, that nothing changed (direction 139, box 4).
        return render(request, "core/founding/before_you_start.html", {
            "steps": waiting, "error": NOTHING_CHANGED if request.method == "POST" else None}, status=403)
    if request.method != "POST":
        # Choices held from an earlier form are shown again. The agreement is never carried over.
        return _page(request, organisation, journey, _choices({}, held(request, organisation)))
    choices = _choices(request.POST)
    from core.demonstration import room
    if room(organisation.pk):
        choices.update(applications=False,directory=False,care=False,plan="free")
    try:
        binding, key, mark, version, digest = signing.loads(
            request.POST.get("command", ""), salt=_SALT, max_age=6 * 3600)
        if binding != [conceive._scope(request), str(org)] or type(key) is not str:
            raise ValueError("another session")
    except (signing.BadSignature, ValueError, TypeError):
        return _refused(request, organisation, journey, choices, "Confirmation missing, old or from another session.", STALE)
    try:
        # The founder's choices about the voting rules are kept as they were pressed, whatever Birth then does.
        # All of them are kept, or none (finding 115).
        with transaction.atomic():
            voting_rules.keep(organisation, request.intevia_identity, request.POST)
    except Exception as exc:
        log.error("Birth could not keep the choice of voting rules. %s", type(exc).__name__)
        if any(request.POST[key] for key in request.POST if key.startswith(("whose-", "round-"))):
            messages.warning(request, "\n".join(NOT_KEPT))  # A line for each sentence: the page makes each a paragraph.
    terms = terms_in_force()
    if terms is None:
        log.error("Birth refused. No plan terms are recorded.")
        return _page(request, organisation, journey, choices, [], 503)
    recorded = record_state(organisation)
    if mark != _mark(recorded):
        # Another form recorded a step after this one was shown. Its choices are not this form's to finish.
        return _refused(request, organisation, journey, dict(choices, accept=False),
                        "A step was recorded after this form was shown.", RECORD_CHANGED, 409)
    if (version, digest) != (terms.policy_version, terms.text_sha256):
        return _refused(request, organisation, journey, dict(choices, accept=False),
                        "Plan terms changed after the page was shown.", TERMS_CHANGED, 409)
    if not choices["plan"]:
        return _refused(request, organisation, journey, choices, "No plan chosen.", PLAN)
    if organisation.platform_root and choices["plan"] != "beta":
        return _refused(request, organisation, journey, dict(choices, plan=""),
                        "INTEVIA's own organisation needs the Complimentary Beta plan.", ROOT_PLAN)
    if not choices["accept"]:
        return _refused(request, organisation, journey, choices, "Plan terms not accepted.", ACCEPT)
    if answers.unanswered(organisation):
        try:
            answers.say_who_agreed(request.intevia_identity, organisation, request.POST.get("agreed", ""))
        except answers.AnswersRefused as exc:
            return _refused(request, organisation, journey, choices, "Who agreed it unanswered.", str(exc))
    chosen = {"applications": choices["applications"], "directory": choices["directory"], "care": choices["care"],
              "plan": choices["plan"], "offering": PLANS[choices["plan"]][0], "policy_version": version,
              "policy_digest": digest}
    # A choice already on the record was shown on this form as recorded, and is not asked again.
    # This press confirms it as it stands.
    if recorded["joining"] is not None:
        chosen["applications"], chosen["directory"] = recorded["joining"]
    if recorded["care"] is not None:
        chosen["care"] = recorded["care"]
    if complete(request, organisation, key, chosen) in ("terms", "differs"):
        return redirect("founding-birth", org=org)
    return redirect("founding-continue", org=org)
