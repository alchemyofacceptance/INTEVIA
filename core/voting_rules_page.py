"""How your organisation votes: main's own voting settings, the clause each comes from, and the path to them.

A page under Organisation settings that every member may read. It changes nothing. The settings are main's
(cq.settings, cq.settings_history); a change goes the way main asks.
"""
import logging
from functools import wraps
from hashlib import sha256
from uuid import UUID, uuid4, uuid5

from django import forms as django_forms
from django.contrib import messages

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.http import require_http_methods

from core import corrected_clauses, models, voting_rules, outside_meeting
from core.cache import personal_response
from core.founding import constitution_import
from src.intevia.services import cq, discussion, library_laws, member_navigation, voting_policy
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism
from src.intevia.services.person_names import shown_name_sql

log = logging.getLogger(__name__)
UNTIL_CHECKED = voting_rules.USUAL + ", until your constitution's rules are checked."
SILENT, UNREAD = ". Your constitution does not say.", ". It was not read from your constitution."
SET_BY_CLAUSE = "Your constitution sets this. Change the clause first."
KEYS = {"CQPT": "take_part", "CQPT_SHARE": "take_part", "CQT": "carried", "BASE": "base", "ABSTENTION": "abstain"}
ROUNDING_UNREAD = "INTEVIA could not check one thing on this page"
ROUNDING_UNREAD_LINES = ("INTEVIA could not read whether your constitution leaves the rounding of a share open.",
                         "The rest of this page was read as usual.", "Open this page again later.")
CHANGED = {"take_part": ("quorum_form", "quorum_value"), "carried": ("threshold", "numerator", "denominator"),
           "base": ("threshold_base",), "abstain": ("abstention",)}


def _law_links(credential, org):
    # Each law of the organisation's own, by its binding: the page of the version in force, for a clause's link.
    rows = library_laws.our_laws(credential=credential, organism_uuid=org)["laws"]
    return {str(row["binding"]): reverse("organisation_law_version", args=[org, row["binding"], row["version_number"]])
            for row in rows if not row["inherited"]}


def _from_policy(policy):
    from core import whose_rules
    return whose_rules.policy_name(policy).replace("the", "The", 1) + "."


def _clarity_lines(policy, link):
    # Clarity as the Policy sets it. Its days are the ones that the Policy's own words say.
    rules, said = policy["rules"], {"clause": None, "url": None, "corrected": None, "locked": "", "source": _from_policy(policy), "policy": link}
    if not rules["clarity_stage"]:
        return [dict(said, label="Clarity", words="Off")]
    share = rules["cdpt_percent"]
    return [dict(said, label="Clarity", words="On · 7 days"),
            dict(said, label="Who must be clear", words="Everyone who answers, and more than half of all trustees" if share is None else
                 "Every trustee" if share == 100 else f"At least {share}% of all trustees")]


def _policy_notice(policy):
    # An adopted Policy that is not followed is never left unsaid.
    if not policy or policy["state"] == "IN_FORCE":
        return None
    from core import whose_rules
    name = whose_rules.policy_name(policy)
    why = ([f"INTEVIA does not count by {name}.", "Its words are no longer the ones that INTEVIA writes for its rules.", "Ask Support to help with this."]
           if policy["state"] == "OTHER_WORDS" else [f"{name.replace('the', 'The', 1)}, has ended."])
    if policy["state"] == "ENDED" and discussion._rows(
            "SELECT 1 FROM public.core_organismlawending WHERE binding_id=%s AND successor_id IS NOT NULL", [policy["binding"]]):
        # The Board gave it other words by a vote. It has not ended, and no vote can be counted by words that INTEVIA did not write.
        why = [f"The Board has changed the words of {name}.", "INTEVIA counts only by words that it writes itself.", "Ask Support to help with this."]
    return {"title": "The Board’s voting Policy is not in force", "lines": [*why, "The Board’s votes are counted by the rules below."]}


def _board_words(values, words):
    """A trustee in office still counts when unable to vote in Discussion."""
    board = words.copy()
    if values["threshold_base"] == "ELIGIBLE":
        board["base"] = ALL_TRUSTEES
    if values["quorum_form"] in ("MAJORITY", "PERCENT", "NO_FLOOR"):
        board["take_part"] = voting_rules.discussion_minimum(values, "trustees")
    return board


def body_lines(settings, body, links, corrected=None, who="people", size=None, silent=(), unread=False, named=None, held=0,
               policy=None, policy_url=None):
    """One body's four lines from main's settings: the organisation's own values, with a provision's laid over them.

    ``silent`` names the lines of which an approved copy was read and gives no clause. Only there does a page say that
    the constitution does not say. ``unread`` is a constitution with no approved copy."""
    values = {key: settings[key] for key in voting_rules.USUAL_VALUES}
    values.update({key: None for key in voting_rules.SHARE_KEYS})
    cited = {}
    for law in settings.get("provisions", []):
        if law.get("stage") == "VOTE" and law.get("decision") == "ALL_DECISIONS" and law.get("setting") in KEYS and (
                law.get("body") in body):
            values.update({key: value for key, value in law["value"].items() if key in values})
            cited[KEYS[law["setting"]]] = law
    board = who == "trustees" and named is not None
    if board:
        _board_defaults(values, set(named) | set(cited))
    ruled = policy["rules"] if board and policy else {}
    if ruled:
        laid = voting_policy.over(values, cited.values(), policy)
        values = {key: laid.get(key) for key in values}
    link = {"url": policy_url, "label": f"Board Policy · Version {policy['version']}"} if ruled and policy_url else None
    said = voting_rules.words(values, who, size)
    if board:
        said = _board_words(values, said)
    usual = voting_rules.words(voting_rules.USUAL_VALUES)
    lines = []
    for key, label in voting_rules.LABELS:
        law = cited.get(key)
        if board and key == "take_part" and values["quorum_form"] == "NO_FLOOR" and not law:
            continue
        if law:
            source = ""
        elif CHANGED[key][0] in ruled:
            source = _from_policy(policy)
        elif named is not None and key in named:
            source = _source(named[key])
            if board and key == "take_part":
                source = _worked_minimum(source, values, held)
        elif named is not None or said[key] == usual[key]:
            source = voting_rules.USUAL + (SILENT if key in silent else UNREAD if unread else ".")
        else:
            source = "Your organisation's own choice. No clause is cited."
        lines.append({"label": label, "words": said[key], "clause": law and law["provision"],
                      "url": links.get(str(law["binding"])) if law and "binding" in law else None,
                      "corrected": corrected_clauses.note(corrected, law["provision"]) if law else None,
                      "source": source, "policy": link if not law and CHANGED[key][0] in ruled else None,
                      "locked": SET_BY_CLAUSE if law else ""})
    days = ruled.get("vote_days") or settings.get("vote_days") or voting_rules.USUAL_VOTE_DAYS
    lines.append({"label": voting_rules.LASTS, "words": voting_rules.lasts_words(days), "clause": None, "url": None,
                  "corrected": None, "locked": "", "policy": link if ruled else None,
                  "source": _from_policy(policy) if ruled else voting_rules.USUAL if days == voting_rules.USUAL_VOTE_DAYS else "Your organisation's own choice."})
    return (_clarity_lines(policy, link) if ruled else []) + lines


def path(history, names):
    """The versions of the settings, newest first: what changed, when, and by whom or by which vote."""
    steps = []
    for number, row in enumerate(history, start=1):
        facts = row["facts"]
        new, old = facts["settings"], facts.get("previous") or {}
        before, after = voting_rules.words({**voting_rules.USUAL_VALUES, **{k: old.get(k, v) for k, v in voting_rules.USUAL_VALUES.items()}}), \
            voting_rules.words({key: new[key] for key in voting_rules.USUAL_VALUES})
        changed = []
        if new.get("enabled") and not old.get("enabled"):
            changed.append("Voting switched on")
        elif old.get("enabled") and not new.get("enabled"):
            changed.append("Voting switched off")
        changed += [f"{label}: {after[key]}" for key, label in voting_rules.LABELS if before[key] != after[key]]
        clauses = sorted({law["provision"] for law in new.get("provisions", [])} - {law["provision"] for law in old.get("provisions", [])})
        if clauses:
            changed.append("Read from your constitution")
        by_vote = row["authority_source"].get("kind") == "CQ_RESULT"
        who = "By the Board's vote" if by_vote else names.get(row.get("actor_id"), "")
        steps.append({"title": f"Version {number} · {changed[0] if changed else 'Settings changed'}", "date": row["effective_at"],
                      "line": who, "detail": "; ".join(changed[1:]),
                      "clauses": ("Clause " if len(clauses) == 1 else "Clauses ") + ", ".join(clauses) + "." if clauses else ""})
    return steps[::-1]


def difference(organisation, board, settings, history):
    """While voting is on: where votes are counted by a rule other than the one a person said is right (direction 206).

    Both come from their own source: what was said, from the checks; what counts, from main's settings as they
    stand. A rule with no clause that a vote has decided since is not asked about again. Nothing changes by itself.
    """
    if organisation is None or not settings.get("enabled"):
        return []
    rows = voting_rules.differences(organisation, board and board["circle_uuid"], settings)
    voted = max((row["effective_at"] for row in history if row["authority_source"].get("kind") == "CQ_RESULT"), default=None)
    return [{"line": f"{voting_rules.BODIES[row['body']]}, {dict(voting_rules.LABELS)[row['part']].lower()}",
             "said": voting_rules.part_words(row["part"], row["said"], voting_rules.WHO[row["body"]]),
             "used": voting_rules.part_words(row["part"], row["used"], voting_rules.WHO[row["body"]])}
            for row in rows if row["check"].clause_id and row["part"] != "abstain" or voted is None or row["check"].checked_at > voted]


def _seats(organisation):
    # The Board's size as the founder gave it, for the worked example beside a rule of a number or a share.
    return getattr(voting_rules.answers.kept(organisation), "board_seats", None) if organisation else None


def _may_record(organisation, request, settings):
    # While voting is off, the Organisation Coordinator may record the rules by hand. Once it is on, a change is a vote.
    from core import board_seats
    return bool(organisation and not settings.get("enabled")
                and board_seats._coordinator(organisation, request.intevia_identity))


def _is_coordinator(organisation, request):
    from core import board_seats
    return bool(organisation and board_seats._coordinator(organisation, request.intevia_identity))


def _asked(organisation):
    """The rounding questions still open: an empty list where there is none, and None where they cannot be read."""
    # The page still opens where this cannot be read (C1-2320), and a notice says so (ruling ADQ, C1-2455).
    if organisation is None:
        return []
    try:
        with transaction.atomic():
            return voting_rules.rounding_asked(organisation)
    except Exception as exc:
        log.error("The question about rounding could not be read. %s", type(exc).__name__)
        return None


def _constitution_lines(organisation):
    # What the page says of the constitution beside the rules votes follow, from one reading: the rules for a Board that does
    # not exist, the rules that nobody has said an owner for, and the rules for votes at a meeting (findings 80, 81 and 112).
    if organisation is None:
        return [], [], []
    reading, nobodys = voting_rules.placed(organisation)
    return (voting_rules.no_board_lines(reading), [voting_rules._clause_line(entry) for entry in nobodys.values()],
            voting_rules.meeting_cards(reading))


def or_unavailable(view):
    # A voting page that cannot be read says so, and is never drawn with a part left out (finding 114).
    @wraps(view)
    def shown(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except DatabaseError as exc:
            log.error("A page about how your organisation votes could not be read. %s", type(exc).__name__)
            return render(request, "core/organisation_unavailable.html", {"refused_submission": request.method == "POST"}, status=503)
    return shown


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
@or_unavailable
def page(request, org):
    """How your organisation votes, for its members: the rules in force for the Board and for the members with the
    clause behind each, how they came to change, and what people have said about the constitution's clauses. It also
    asks what is still open: an Organisation Coordinator is offered the forms, and others are told who can answer.
    Reading writes nothing."""
    scope = {"credential": request.user, "organism_uuid": org}
    try:
        with transaction.atomic():
            owner = member_navigation.member_organisation_name(**scope)
            directory = member_navigation.member_navigation(**scope)
            # Read before anything below uses it (direction 182: it was once read after its first use).
            organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
            chose = voting_rules.chosen_lines(organisation) if organisation else []
            earlier = voting_rules.earlier_lines(organisation) if organisation else []
            asked = _asked(organisation)
            current = cq.settings(**scope)
            history = cq.settings_history(**scope)
            links = _law_links(request.user, org)
            people = sorted({row["actor_id"] for row in history if row.get("actor_id")})
            names = {row["id"]: row["name"] for row in discussion._rows(
                f"SELECT p.id, {shown_name_sql('p.id')} AS name FROM public.core_identity p WHERE p.id = ANY(%s)", [people])}
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return render(request, "core/organisation_unavailable.html", status=404)
    except DatabaseError as exc:
        log.error("How your organisation votes could not be read. %s", type(exc).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    settings = current["settings"]
    needs_board = NEEDS_BOARD if not settings.get("enabled") and cq.voting_needs_a_board(org) else None
    corrected = corrected_clauses.read(org)
    board = next((circle for circle in directory["circles"] if circle["kind"] == "GOVERNANCE"), None)
    board_uuid = board and board["circle_uuid"]
    # Keep the preview separate from main's current settings and history.
    preview = (voting_rules.as_switched_on(organisation, board_uuid, settings)
               if organisation and not settings.get("enabled") else settings)
    # The return from the form must distinguish an equal entry from a default, even after voting is on.
    named = _named_rules(organisation, current["version"]) if organisation else None
    held = _trustees(organisation) if board and named and "take_part" in named else 0
    bodies = []
    from core import whose_rules
    adopted = voting_policy.adopted(organisation) if organisation and board else None
    in_force = adopted if adopted and adopted["state"] == "IN_FORCE" and settings.get("enabled") else None
    policy_url = reverse("organisation_law_version", args=[org, in_force["binding"], in_force["version"]]) if in_force else None
    state = voting_rules.constitution(organisation)
    quiet = voting_rules.silent(organisation)
    said_of = lambda body: {"silent": {line for whose, line in quiet if whose == body}, "unread": state == voting_rules.UNREAD}
    if board is not None:
        bodies.append({"heading": voting_rules.HEADINGS["BOARD"][0],
                       "lines": body_lines(preview, ("ALL_BOARDS", str(board["circle_uuid"])), links, corrected,
                                           "trustees", _seats(organisation), named=named if named is not None else {}, held=held,
                                           policy=in_force, policy_url=policy_url, **said_of("BOARD")),
                       "policy": {"url": policy_url, "label": f"Board Policy · Version {in_force['version']}", "day": whose_rules._day(in_force["adopted_at"])} if in_force else None})
    bodies.append({"heading": voting_rules.HEADINGS["MEMBERS"][0], "lines": body_lines(preview, ("ALL_BOARDS", "LO"), links, corrected, "members", named=named,
                                                                                             **said_of("MEMBERS"))})
    from core import essential_answers
    if organisation and not settings.get("enabled") and essential_answers.settings(organisation):
        for entry in bodies:
            for line in entry["lines"]:
                if line["label"] == dict(voting_rules.LABELS)["abstain"] and not line["clause"]:
                    line["source"] = "From the answers checked before voting opens."
    said = essential_answers.latest(organisation) if organisation and settings.get("enabled") and essential_answers.answers(organisation) else None
    if said and said.checked_by_id and named and named.get("abstain", {}).get("kind") != "CQ_RESULT" and (said.rule.get("abstain") == "YES") == bool(settings["abstention"]):
        # Voting took this answer when it was switched on. Nobody recorded it by hand.
        from src.intevia.services import person_names
        for line in (line for entry in bodies[:1] for line in entry["lines"]):
            if line["label"] == dict(voting_rules.LABELS)["abstain"] and not line["clause"]:
                line["source"] = f"Said by {person_names.shown(said.checked_by)} on {said.checked_at.day} {said.checked_at:%B %Y}."
    board_alone = bool(organisation and essential_answers.answers(organisation).get("members") == "NO" and board)
    if board_alone:
        bodies = bodies[:1]
    unchecked = voting_rules.to_check(organisation) if organisation and not settings.get("enabled") else []
    missing = essential_answers.problem(organisation) if organisation and not settings.get("enabled") else ""
    if unchecked:
        # Until its rules are checked, INTEVIA does not say that a constitution is silent (direction 196).
        for line in (line for body in bodies for line in body["lines"]):
            if line["source"].startswith(voting_rules.USUAL + "."):
                line["source"] = UNTIL_CHECKED
    try:
        differs = difference(organisation, board, settings, history)
    except Exception as exc:
        log.error("What was said and what counts could not be compared. %s", type(exc).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    try:
        no_board, nobodys, meetings = _constitution_lines(organisation)
        approved = constitution_import.approved(organisation) if organisation and board else None
        ties = essential_answers.casting(approved.clauses.filter(left_out_note="").order_by("position"), essential_answers.answers(organisation, approved)) if approved else []
    except Exception as exc:
        log.error("The constitution's voting rules could not be read. %s", type(exc).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    if differs or nobodys:
        # An unplaced clause or a difference is not evidence of silence.
        for line in (line for body in bodies for line in body["lines"]):
            if line["source"].startswith(voting_rules.USUAL + ". "):
                line["source"] = voting_rules.USUAL + "."
    if named is not None:
        for body in bodies:
            for line in body["lines"][:-1]:
                if line["source"].startswith(voting_rules.USUAL):
                    line["source"] = line["source"].replace(voting_rules.USUAL, DEFAULT_LABEL, 1)
    whose = None
    if organisation and board and settings.get("enabled") and not in_force:
        whose = whose_rules.beside_the_rules(organisation, board_uuid)
    may_record = _may_record(organisation, request, settings)
    if may_record and not unchecked:
        # Checked, and main holds another rule: the same page asks which is right.
        unchecked = voting_rules.differences(organisation, board_uuid, preview)
    by_hand_url = reverse("voting_rules_by_hand", args=[org]) if may_record else None
    cited = any(line["clause"] for body in bodies for line in body["lines"])
    from core import voting_policy_board, voting_policy_pages
    return render(request, "core/voting_rules.html", {
        "policy": voting_policy_pages.offered(request, organisation) if board else None, "policy_notice": _policy_notice(adopted),
        "no_constitution": state == voting_rules.NO_CONSTITUTION,
        "outside_url": outside_meeting.link(org) if board else None,
        "outside": outside_meeting.summary(outside_meeting.latest(org)) if board else None,
        "whose": whose, "board_alone": board_alone, "organisation": owner, "library_org": org, "bodies": bodies, "on": bool(settings.get("enabled")), "cited": cited,
        "steps": sorted([*(voting_policy_board.steps(organisation) if organisation and board else []), *path(history, names)], key=lambda step: step["date"], reverse=True), "differs": differs,
        "chose": chose, "earlier": earlier,
        # A share nobody has said how to round (C1-1835). The Organisation Coordinator is asked; others are told who can say.
        "ask_rounding": asked, "rounding": {"ask_rounding": asked}, "may_round": bool(asked) and _is_coordinator(organisation, request),
        "rounding_unread": asked is None and ROUNDING_UNREAD, "rounding_unread_lines": ROUNDING_UNREAD_LINES,
        "rounding_url": reverse("voting_rules_rounding", args=[org]),
        "ask_coordinator": [voting_rules.ROUNDING_ASK_COORDINATOR.format(clause=entry["clause"]) for entry in asked or ()],
        "no_board": no_board, "no_board_why": voting_rules.NO_BOARD, "unanswered": nobodys,
        "unanswered_effect": "INTEVIA does not count votes by it." if settings.get("enabled") else
                             "INTEVIA does not use it until your Organisation Coordinator says.",
        "ties": ties, "meetings": meetings, "no_meeting_vote": "" if voting_rules.meetings_open() else voting_rules.NO_MEETING_VOTE,
        "by_hand_url": by_hand_url, "needs_board": needs_board,
        "unread": voting_rules.unread_lines(organisation, settings, may_record), "read": state == voting_rules.READ,
        "check_url": reverse("voting_rules_check", args=[org]) if (unchecked or missing) and may_record else None,
        "board_url": reverse("circle_page", args=[org, board["circle_uuid"]]) if board else None,
        "settings_url": reverse("organisation_settings", args=[org]),
    })


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def rounding(request, org):
    """The press by which an Organisation Coordinator says how a share is rounded, where the constitution does not say
    and nobody has answered (C1-1835). The office is asked again under the lock, so somebody whose office has just
    ended is refused. It records the answer and changes no voting setting. Then it returns to the page with what was
    recorded and what was not."""
    back = reverse("voting_rules", args=[org])
    try:
        with transaction.atomic():
            member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
            organisation = models.LivingOrganism.objects.get(organism_id=org)
            if not _is_coordinator(organisation, request):
                raise discussion.DiscussionUnavailable()
        # The turn is held until what was said is saved, so that no other press reads between the two.
        with voting_rules.taking_turns(organisation), transaction.atomic():
            # Asked again in the transaction that writes, under the locks main takes to end an office: the person
            # first, then the organisation (finding 45). A person whose office has ended since is refused here.
            _lock_actor(database_alias="default", credential=request.user, unavailable=discussion.DiscussionUnavailable)
            _lock_registered_organism("default", organisation.organism_id)
            if not _is_coordinator(organisation, request):
                raise discussion.DiscussionUnavailable()
            refused = voting_rules.rounding_refused(organisation, request.POST)
            kept = voting_rules.keep_rounding(organisation, request.intevia_identity, request.POST)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable, models.LivingOrganism.DoesNotExist):
        return render(request, "core/organisation_unavailable.html", {"refused_submission": True}, status=404)
    except voting_rules.TurnTaken:
        messages.error(request, voting_rules.TURN_TAKEN)
        return redirect(back)
    except DatabaseError as exc:
        log.error("How a share is rounded could not be recorded. %s", type(exc).__name__)
        messages.error(request, "INTEVIA could not record this just now. Nothing was recorded. Try again.")
        return redirect(back)
    for line in kept:
        messages.success(request, line)
    for line in refused.values():
        messages.warning(request, line)
    if not kept and not refused:
        messages.error(request, voting_rules.ROUNDING_NOT_KEPT)
    return redirect(back + "#rounding")


def election_counts(credential, org, board_uuid):
    """The rules an election with no counting of its own is counted by, for each body, in main's own values."""
    try:
        held = cq.settings(credential=credential, organism_uuid=org)["settings"]
        return {"BOARD": voting_rules.as_an_election_counts(held, board_uuid), "MEMBERS": voting_rules.as_an_election_counts(held, "LO")}
    except Exception as exc:
        log.error("How an election is counted could not be read. %s", type(exc).__name__)
        return {}


def for_election(credential, org, board_uuid):
    """The Board's four lines as an election is counted, and this page's address. None where they cannot be read.

    Main starts an election from the organisation's settings (migration 0079, cq_ballot_facts): how many must take
    part and whether a person may abstain come from them as they stand; what counts as winning and what it is
    counted from come from a cited clause, and are otherwise more than half of the votes cast.
    """
    try:
        held = cq.settings(credential=credential, organism_uuid=org)["settings"]
        # One reading of what the ballot will use (direction 155). The clauses stay, so each line can name its own.
        settings = dict(voting_rules.as_an_election_counts(held, board_uuid), provisions=held.get("provisions", []))
        return (body_lines(settings, ("ALL_BOARDS", str(board_uuid)), {}, corrected_clauses.read(org)),
                reverse("voting_rules", args=[org]))
    except Exception as exc:
        log.error("An election page could not read how the organisation votes. %s", type(exc).__name__)
        return None, None


NEEDS_BOARD = ["Voting needs a Board, and your organisation has no Board.",
               "Your Organisation Coordinator decides, and each decision is recorded."]
BY_HAND_ONLY_OFF = "Voting is on. A change to these rules is now decided by vote."
BY_HAND_REFUSED = "INTEVIA could not record these rules. Nothing has changed."
SHARES = {"2/3": (2, 3, "At least two thirds"), "3/4": (3, 4, "At least three quarters"), "3/5": (3, 5, "At least three fifths"),
          "ALL": (1, 1, "Everyone")}


DEFAULT = "DEFAULT"
DEFAULT_LABEL = "INTEVIA's default"
ALL_TRUSTEES = voting_rules.SEATED.capitalize()
FIRST = (DEFAULT, DEFAULT_LABEL)
HAND_VERSION = "choices:"
OLD_FORM = ("This page has changed.", "Nothing was recorded.",
            "Choose the rules you want to record on this page and check them before you continue.")
EMPTY_HAND = ("You left every rule at INTEVIA's default.", "Voting is still off.",
              "Choose a rule or tick the box to switch voting on.")
EQUAL_HAND = ("The values you chose match the settings INTEVIA already holds.",
              "No new choices were recorded by hand.",
              "You can record them with a change to another rule or when you switch voting on.",
              "Voting is still off.")
HAND_COPY = {
    "off": "Voting is off.",
    "choose": "Choose only the rules you want to record for the Board and the members.",
    "keep": "Leaving a line at INTEVIA's default keeps any earlier entry.",
    "leave": "Leave a line at INTEVIA's default to use the default for each group.",
    "priority": "A rule set by your constitution comes first.",
    "nothing": "Nothing was recorded",
    "use": "Use this page for a rule INTEVIA could not record from your constitution.",
    "no_clause": "No clause is cited for a rule recorded here.",
    "choice": "Your choice",
    "when": "When to switch voting on",
    "switch": "You can switch voting on without recording a rule by hand.",
    "decide": "Once voting is on, a change is decided by vote.",
    "by_vote": "By vote",
    "by_hand": "Recorded by hand",
    "only_switch": "Voting is on. No new rules were recorded by hand.",
    "recorded": "The rules are recorded.",
    "on": "Voting is on.",
    "still_off": "Voting is still off.",
}
HAND_HELP = {
    "take_part": ("For the Board, there is no separate minimum when all trustees count.",
                  "For the members, more than half of those who may vote must take part, with a minimum of three."),
    "carried": ("More than half must vote for the proposal.",),
    "base": ("For the Board in Discussion, count all trustees in office when the vote closes.",
             "For the members, count the votes cast."),
    "abstain": ("No.",),
}
NUMBER_HELP = "Give a number of people, 3 or more."
PERCENT_HELP = "Give a percentage from 51 to 100."
HAND_EXAMPLE = {
    "take": "{required} trustees must take part.",
    "silent": "If {silent} stay silent, {votes} votes for are not enough.",
    "one": "If one stays silent, {votes} votes for are not enough.",
    "impossible": "Your Board has only {size} trustees, so it cannot meet this minimum.",
    "number": "Number of people", "percent": "Percentage",
    "cast": "Only votes for and against count towards the majority.",
    "participants": "Everyone taking part counts, including anyone who abstains.",
    "minimum": "For the Board, more than half of all trustees must take part.",
}


BY_HAND_DIFFERS = ("These rules differ from what was confirmed from your constitution.", "Nothing is recorded yet.",
                   "Read both below, then record them only if the rules you entered are the right ones.")
EARLIER_HAND = ("You chose no new rule.", "The rules recorded earlier still stand.",
                "To change one, choose another rule on its line.")
BY_HAND_CHANGED = ("The rules INTEVIA holds have changed since this page was shown. Nothing is recorded yet. It now holds: "
                   "{held}. Press again only if the rules you entered are the right ones.")
BY_HAND_UNCOMPARED = ("INTEVIA could not compare these rules with what was checked before just now. Nothing has changed. "
                      "Please try again.")


class ByHandForm(django_forms.Form):
    """Keep an untouched rule distinct from an explicit choice with the same value."""

    take_part = django_forms.ChoiceField(label="How many must take part", initial=DEFAULT,
        choices=[FIRST, ("MAJORITY", "More than half"), ("ABSOLUTE", "At least a number"),
                 ("PERCENT", "At least a percentage")])
    take_part_value = django_forms.IntegerField(required=False, min_value=1, label="Number or percentage")
    carried = django_forms.ChoiceField(label="What counts as carried", initial=DEFAULT,
        choices=[FIRST, *((key, words) for key, words, _ in voting_rules.AGREE)])
    carried_percent = django_forms.IntegerField(required=False, min_value=51, max_value=100,
                                                label="Another percentage, from 51 to 100")
    base = django_forms.ChoiceField(label="What it is counted from", initial=DEFAULT,
        choices=[FIRST, ("VOTES_CAST", "The votes cast"), ("PARTICIPANTS", "Everyone taking part"),
                 ("ELIGIBLE", "Everyone who may vote")])
    abstain = django_forms.ChoiceField(label="May a person abstain", initial=DEFAULT,
                                       choices=[FIRST, ("no", "No"), ("yes", "Yes")])
    switch_on = django_forms.BooleanField(required=False, label="Switch voting on with these rules")

    def clean(self):
        """Ignore an abandoned number but validate every number the selected rule needs."""
        data = super().clean()
        kind, value = data.get("take_part"), data.get("take_part_value")
        if kind not in ("ABSOLUTE", "PERCENT"):
            self.errors.pop("take_part_value", None)
            data["take_part_value"] = None
        elif kind == "ABSOLUTE" and (value is None or value < 3):
            self.add_error("take_part_value", NUMBER_HELP)
        elif kind == "PERCENT" and (value is None or not 51 <= value <= 100):
            self.add_error("take_part_value", PERCENT_HELP)
        if data.get("carried") != "PERCENT":
            self.errors.pop("carried_percent", None)
            data["carried_percent"] = None
        elif data.get("carried_percent") is None:
            self.add_error("carried_percent", PERCENT_HELP)
        if data.get("carried") == "OTHER":
            self.add_error("carried", voting_rules.SOMETHING_ELSE)
        return data


def _agreed(data):
    """Translate the selected share without changing how that share was entered."""
    if data["carried"] == "MAJORITY":
        return None, None
    if data["carried"] == "PERCENT":
        return data["carried_percent"], 100
    return SHARES[data["carried"]][:2]


def by_hand_changes(data, current):
    """Send every chosen group intact, including equal values and obsolete fields cleared to null."""
    wanted = {}
    if data["take_part"] != DEFAULT:
        wanted.update(quorum_form=data["take_part"],
                      quorum_value=None if data["take_part"] == "MAJORITY" else data["take_part_value"])
    if data["carried"] != DEFAULT:
        top, bottom = _agreed(data)
        wanted.update(threshold="MAJORITY" if top is None else "FRACTION", numerator=top, denominator=bottom)
    if data["base"] != DEFAULT:
        wanted["threshold_base"] = data["base"]
    if data["abstain"] != DEFAULT:
        wanted["abstention"] = data["abstain"] == "yes"
    if data.get("switch_on"):
        wanted["enabled"] = True
    return wanted


def _named_rules(organisation, version):
    """Read only rule names and sources, up to the same version as the displayed values."""
    if not version:
        return {}
    rows = discussion._rows("""
        SELECT DISTINCT ON (k.name) k.name, a.ordinal, a.effective_at, a.authority_source->>'kind' AS kind
        FROM public.core_cqact last_act
        JOIN public.core_cqact a ON a.organism_id=last_act.organism_id AND a.ordinal<=last_act.ordinal
        CROSS JOIN LATERAL jsonb_object_keys(a.request->'changes') k(name)
        WHERE last_act.organism_id=%s AND last_act.act_uuid=%s AND last_act.operation='SETTINGS'
          AND a.operation='SETTINGS' AND k.name=ANY(%s)
        ORDER BY k.name, a.ordinal DESC""",
        [organisation.pk, version, [key for group in CHANGED.values() for key in group]])
    owners = {key: line for line, keys in CHANGED.items() for key in keys}
    # Earlier forms could name just one component, such as a new number for the same fixed minimum.
    return {owners[row["name"]]: row for row in sorted(rows, key=lambda entry: entry["ordinal"])}


def _initial_choices(settings, named):
    """Reopen the recorded choices, leaving never-named fields at their first option."""
    values = {}
    if "take_part" in named and settings["quorum_form"] in ("MAJORITY", "ABSOLUTE", "PERCENT"):
        values.update(take_part=settings["quorum_form"], take_part_value=settings.get("quorum_value"))
    if "carried" in named:
        fraction = settings.get("numerator"), settings.get("denominator")
        choice = next((key for key, parts in SHARES.items() if parts[:2] == fraction), None)
        if settings["threshold"] == "MAJORITY":
            values["carried"] = "MAJORITY"
        elif choice:
            values["carried"] = choice
        elif fraction[1] == 100:
            values.update(carried="PERCENT", carried_percent=fraction[0])
    if "base" in named:
        values["base"] = settings["threshold_base"]
    if "abstain" in named:
        values["abstain"] = "yes" if settings["abstention"] else "no"
    return values


def _source(row):
    """Date a choice by its own last entry, never by the last unrelated settings change."""
    from django.utils.formats import date_format
    label = HAND_COPY["by_vote" if row["kind"] == "CQ_RESULT" else "by_hand"]
    return label + " · " + date_format(row["effective_at"], "j F Y")


def _board_defaults(values, named):
    """Only an unnamed basis or minimum can follow the Board default in Discussion."""
    voting_rules.board_defaults(values, named)


def _trustees(organisation):
    """Use the people in office today for examples, never the number of available seats."""
    from core import board_seats
    board = board_seats._board(organisation)
    return len({member for _, member in board["held"]}) if board else 0


def _share(size, top, bottom):
    """Count a whole person whenever a share would otherwise leave a fraction."""
    return (size * top + bottom - 1) // bottom


def _worked_minimum(source, values, size):
    """Explain a recorded minimum only when the votes in favour would not meet it alone."""
    from core.board_seats import NUMBERS
    if size < 3 or values["quorum_form"] not in ("ABSOLUTE", "PERCENT"):
        return source
    required = values["quorum_value"]
    if values["quorum_form"] == "PERCENT":
        required = _share(size, required, 100)
    votes = (size // 2 + 1 if values["threshold"] == "MAJORITY"
             else _share(size, values["numerator"], values["denominator"]))
    if required <= votes:
        return source
    first = HAND_EXAMPLE["take"].format(required=NUMBERS.get(required, required)).capitalize()
    silent = size - votes
    second = (HAND_EXAMPLE["impossible"].format(size=size) if required > size else
              HAND_EXAMPLE["one" if silent == 1 else "silent"].format(
                  silent=NUMBERS.get(silent, silent), votes=NUMBERS.get(votes, votes)))
    return format_html("{}<br>{}<br>{}", source, first, second)


def _hand_context(form, named, settings, size):
    """Keep the form and its live illustration on the same Board and stored choices."""
    from core.board_seats import NUMBERS
    initial = _initial_choices(settings, named)
    lines = [{"field": form[key], "source": _source(named[key]) if key in named else "",
              "help": help_text} for key, help_text in HAND_HELP.items()]
    return {"form": form, "copy": HAND_COPY, "hand_lines": lines, "default_label": DEFAULT_LABEL, "size": size,
            "example": {**HAND_EXAMPLE, "size": size, "words": NUMBERS, "initial": initial,
                        "votes": {"MAJORITY": size // 2 + 1,
                                  **{k: _share(size, v[0], v[1]) for k, v in SHARES.items()}},
                        "percentages": {n: _share(size, n, 100) for n in range(51, 101)}},
            "number_help": NUMBER_HELP, "percent_help": PERCENT_HELP, "earlier": bool(named)}


def entered_rule(data, body=None):
    """Compare the complete result without turning an omitted field into a new choice."""
    current = data.get("_held", {})
    whole = {key: current.get(key, value) for key, value in voting_rules.USUAL_VALUES.items()}
    chosen = by_hand_changes(data, current)
    chosen.pop("enabled", None)
    whole.update(chosen)
    if body == "BOARD":
        named = set(data.get("_named", {}))
        named.update(key for key in CHANGED if data[key] != DEFAULT)
        _board_defaults(whole, named)
    return whole


def _comparison_words(values, body):
    said = voting_rules.words(values, voting_rules.WHO[body])
    return _board_words(values, said) if body == "BOARD" else said


def by_hand_differences(organisation, data, standing=None):
    """Where the rules entered by hand differ from the rules a person said are right, or from the approved answers.

    ``standing`` holds the checks (voting_rules.checked). Where a line has one, it is what is compared, by
    the parts that affect the count. An unchecked line uses the approved answer.

    The approved answers are compared whether or not the constitution's words are law yet. Rules by
    hand must never displace a clause unseen. Each row names the clause, its words, how INTEVIA reads them and what
    was entered. A clause INTEVIA cannot hold is shown too, so that the entry is checked against its words.
    """
    reading, nobodys = voting_rules.placed(organisation)
    whole = entered_rule(data)
    entered = voting_rules.words(whole)
    rows, standing = [], standing or {}
    for entry in nobodys.values():
        rows.append({"clause": entry["clause"], "nobodys": True, "label": entry["label"], "said": entry["said"], "reads": "",
                     "why": voting_rules.NOBODYS, "entered": entered[entry["line"]]})
    for (body, line), check in sorted(standing.items()):
        whole = entered_rule(data, body)
        if voting_rules.rules_differ(check.rule, {key: value for key, value in whole.items() if key != "abstention"}):
            who = voting_rules.WHO[body]
            rows.append({"clause": check.clause_number, "body": voting_rules.BODIES[body], "label": dict(voting_rules.LABELS)[line],
                         "said": check.clause_words, "reads": voting_rules.part_words(line, check.rule, who), "why": "",
                         "checked": True, "entered": voting_rules.part_words(line, whole, who)})
    said_lines = {(body, part) for body, line in standing
                  for part in (("take_part", "share") if line == "take_part" else ("carried", "base"))}
    for (body, line), entry in sorted(reading["found"].items()):
        if (body, line) in said_lines:
            continue
        if line == "share":
            continue  # Said with its number, on that line. No line entered by hand is a share.
        values = {**voting_rules.USUAL_VALUES, **entry["value"], **(entry.get("share") or {})}
        reads = (voting_rules.discussion_minimum(values, voting_rules.WHO[body], third=entry.get("third"))
                 if line == "take_part" else _comparison_words(values, body)[line])
        entered = _comparison_words(entered_rule(data, body), body)
        if reads != entered[line]:
            rows.append({"clause": entry["clause"], "body": voting_rules.BODIES[body], "label": entry["label"],
                         "said": entry["said"], "reads": reads, "why": "", "entered": entered[line]})
    for gap in reading["gaps"]:
        if gap["body"] == "BOARD" and gap["where"] == "MEETING":
            continue  # The meeting page keeps the gap; a Discussion entry cannot displace that rule.
        entered = _comparison_words(entered_rule(data, gap["body"]), gap["body"])
        if gap["line"] not in entered or (gap["body"], gap["line"]) in said_lines:
            continue
        rows.append({"clause": gap["clause"], "body": voting_rules.BODIES[gap["body"]], "label": gap["label"],
                     "said": gap["said"], "reads": "", "why": gap["why"], "entered": entered[gap["line"]]})
    return rows


def _clause_left_out(board_uuid, data, changes, standing):
    """The first checked clause that this press would drop, though its line was left at INTEVIA's default, or None.

    A checked clause counts votes only once it is on the record with voting, which the Board's page does. A line left
    alone is no answer, so it must neither replace what a person confirmed nor switch voting on without it.
    """
    after = {**data["_held"], **changes}
    named = set(data["_named"]) | {key for key in CHANGED if data[key] != DEFAULT}
    for (body, line), check in sorted(standing.items()):
        if check.clause_id is None:
            continue
        used = voting_rules.main_counts_by(after, body, board_uuid)
        if body == "BOARD":
            cited = {KEYS[law["setting"]] for law in after.get("provisions", []) if law.get("setting") in KEYS
                     and law.get("stage") == "VOTE" and law.get("decision") == "ALL_DECISIONS"
                     and law.get("body") in ("ALL_BOARDS", str(board_uuid))}
            _board_defaults(used, named | cited)
        apart = voting_rules.rules_differ(voting_rules.said_rule(check), used)
        left = [part for part in apart if data[part] == DEFAULT]
        if left and (changes.get("enabled") or set(apart) - set(left) - {"abstain"}):
            return {"clause": check.clause_number, "label": dict(voting_rules.LABELS)[left[0]].lower(),
                    "anchor": f"{body.lower()}-{line.replace('_', '-')}"}
    return None


def _say_entered(organisation, person, data, standing):
    """What is recorded by hand after the checks is that person's newest word: each check it differs from is said anew."""
    made = []
    for check in standing.values():
        whole = entered_rule(data, check.body)
        apart = voting_rules.rules_differ(voting_rules.said_rule(check), whole)
        if any(part != "abstain" and data[part] != DEFAULT for part in apart):
            check = voting_rules.say_recorded(organisation, person, check, check.line, whole)
            made.append(check.pk)
        if check.line == "carried" and data["abstain"] != DEFAULT and "abstain" in apart:
            made.append(voting_rules.say_recorded(organisation, person, check, "abstain", whole).pk)
    return made


def shown_mark(rows):
    """A mark of exactly what was shown, so that a press records only after these rows were on the page."""
    return sha256(repr([sorted(row.items()) for row in rows]).encode()).hexdigest()[:24]


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@or_unavailable
def by_hand(request, org):
    """While voting is off, the Organisation Coordinator records the voting rules by hand, by main's own settings change.

    A press reads, compares and writes in the organisation's turn, so no other press comes between.
    """
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    if request.method != "POST" or organisation is None:
        return _by_hand(request, org)
    try:
        with voting_rules.taking_turns(organisation):
            return _by_hand(request, org)
    except voting_rules.TurnTaken:
        return _by_hand(request, org, taken=True)


def _prior_entry(request, organisation, key):
    """Confirm a repeat only against this person's original act, never against equal settings alone."""
    import json

    form = ByHandForm(request.POST)
    if not form.is_valid():
        return None
    try:
        act = uuid5(UUID(str(key)), "voting-rules-by-hand")
    except ValueError:
        return None
    changes = by_hand_changes(form.cleaned_data, {})
    rows = discussion._rows("""
        SELECT a.effective_at, a.facts->'settings' AS settings,
               a.request->>'predecessor' AS predecessor
        FROM public.core_cqact a
        WHERE a.act_uuid=%s AND a.organism_id=%s AND a.actor_id=%s
          AND a.operation='SETTINGS' AND a.request->'changes'=%s::jsonb""",
        [act, organisation.pk, request.intevia_identity.pk, json.dumps(changes)])
    if not rows or request.POST.get("seen") != HAND_VERSION + str(rows[0]["predecessor"]):
        return None
    row = rows[0]
    return {"at": row["effective_at"], "lines": _receipt_lines(row["settings"], changes)}


def _receipt_lines(settings, changes):
    """Name both bodies when the same recorded choice counts different people."""
    words = voting_rules.words(settings)
    board = _board_words(settings, words)
    lines = []
    for name, label in voting_rules.LABELS:
        if not any(k in changes for k in CHANGED.get(name, ())):
            continue
        if board[name] != words[name]:
            lines.append((f"{label} for the Board in Discussion", board[name]))
            lines.append((f"{label} for the members", words[name]))
        else:
            lines.append((label, words[name]))
    if changes.get("enabled"):
        lines.append(("Voting", "Switched on"))
    return lines


def _by_hand(request, org, taken=False):
    """Tie the displayed choices, comparison and write to one settings version."""
    from core import board_seats

    scope = {"credential": request.user, "organism_uuid": org}
    posting = request.method == "POST"
    try:
        with transaction.atomic():
            owner = member_navigation.member_organisation_name(**scope)
            current = cq.settings(**scope)
        organisation = models.LivingOrganism.objects.get(organism_id=org)
        if not board_seats._coordinator(organisation, request.intevia_identity):
            raise discussion.DiscussionUnavailable()
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable, models.LivingOrganism.DoesNotExist):
        return render(request, "core/organisation_unavailable.html", {"refused_submission": posting}, status=404)
    back = reverse("voting_rules", args=[org])
    context = {"organisation": owner, "library_org": org, "back": back, "settings_url": reverse("organisation_settings", args=[org]),
               # Where a copy is approved, a rule this page cannot hold is said beside its clause on the other page.
               "check_url": reverse("voting_rules_check", args=[org]) if voting_rules.clauses_to_name(organisation) else None,
               "constitution": voting_rules.constitution(organisation), "copy_kept": constitution_import.open_reading(organisation) is not None,
               "unread": voting_rules.unread_lines(organisation, current["settings"]),
               "key": request.POST.get("key") or uuid4(), "seen": HAND_VERSION + str(current["version"])}
    if voting_rules.has_board(organisation):
        context["outside_url"] = outside_meeting.link(org)
        context["outside"] = outside_meeting.summary(outside_meeting.latest(org))
    if posting and request.POST.get("seen") != context["seen"] and request.POST.get("key"):
        prior = _prior_entry(request, organisation, context["key"])
        if prior:
            context.update(prior=prior, enabled=current["settings"].get("enabled"))
            return render(request, "core/voting_rules_by_hand.html", context)
    if current["settings"].get("enabled"):
        return render(request, "core/voting_rules_by_hand.html", context | {"closed": BY_HAND_ONLY_OFF}, status=409 if posting else 200)
    if cq.voting_needs_a_board(org):
        return render(request, "core/voting_rules_by_hand.html", context | {"needs_board": NEEDS_BOARD}, status=409 if posting else 200)
    settings = current["settings"]
    named = _named_rules(organisation, current["version"])
    expected = context["seen"]
    if posting:
        context["seen"] = request.POST.get("seen", "")
    legacy = posting and not context["seen"].startswith(HAND_VERSION)
    form = ByHandForm(request.POST if posting and not legacy else None, initial=_initial_choices(settings, named))
    context.update(_hand_context(form, named, settings, _trustees(organisation)))
    if legacy:
        # The earlier page preselected real values. A repeat cannot tell us which were intentional.
        context.update(seen=expected, key=uuid4(), warning=OLD_FORM)
        return render(request, "core/voting_rules_by_hand.html", context, status=409)
    if taken:
        context["problem"] = voting_rules.TURN_TAKEN
        return render(request, "core/voting_rules_by_hand.html", context, status=409)
    if posting and form.is_valid():
        if context["seen"] != expected:
            # An old page does not replace rules recorded since, unseen (direction 209). A page sent back for any
            # other reason keeps its old mark: only this one shows the rules held now, and so takes theirs (210).
            context["seen"] = expected
            said = voting_rules.words({key: settings[key] for key in voting_rules.USUAL_VALUES})
            context["problem"] = BY_HAND_CHANGED.format(held="; ".join(
                f"{label.lower()}, {said[key].rstrip('.')}" for key, label in voting_rules.LABELS))
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        data = dict(form.cleaned_data, _held=settings, _named=named)
        changes = by_hand_changes(data, settings)
        left = voting_rules.to_check(organisation) if changes.get("enabled") else []
        if left:
            # Voting is switched on once every rule read from the constitution is checked (direction 196).
            context["problem"] = voting_rules.not_checked_words(left) + " Nothing has changed."
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        if changes.get("enabled"):
            from core import essential_answers
            missing = essential_answers.problem(organisation)
            if missing:
                context["problem"] = missing
                return render(request, "core/voting_rules_by_hand.html", context, status=409)
        if changes.get("enabled") and context.get("outside_url") and not context["outside"]:
            context["problem"] = outside_meeting.NEEDED
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        try:
            standing = voting_rules.checked(organisation)
            differ = by_hand_differences(organisation, data, standing)
        except DatabaseError:
            raise
        except Exception as exc:
            log.error("Rules by hand could not be compared with the constitution. %s", type(exc).__name__)
            context["problem"] = BY_HAND_UNCOMPARED
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        if not any(settings.get(k) != v for k, v in changes.items()):
            context["nothing"] = EQUAL_HAND if changes else (EARLIER_HAND if named else EMPTY_HAND)
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        board = models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").first()
        left_out = _clause_left_out(board and board.circle_uuid, data, changes, standing)
        if left_out:
            context["left_out"] = left_out
            context["board_url"] = reverse("circle_page", args=[org, board.circle_uuid]) if board else None
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        if changes.get("enabled"):
            essential = essential_answers.settings(organisation)
            if essential and changes.get("abstention", essential["abstention"]) != essential["abstention"]:
                context["problem"] = "This differs from the answer about abstaining. Check how your organisation votes before switching on."
                return render(request, "core/voting_rules_by_hand.html", context, status=409)
            changes.update(essential)
        if differ and request.POST.get("shown") != shown_mark(differ):
            # Not recorded: the Coordinator is shown the clause and the entry side by side first.
            context.update(differ=differ, shown=shown_mark(differ), differs=BY_HAND_DIFFERS)
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        # What is said is kept first, so that voting is never on by a rule nobody said; where main refuses the
        # change, what was said is taken back with it.
        made = []
        try:
            with transaction.atomic():
                made = _say_entered(organisation, request.intevia_identity, data, standing)
            if changes:
                cq.change_settings(**scope, predecessor=current["version"], changes=changes,
                                   request_uuid=uuid5(UUID(str(context["key"])), "voting-rules-by-hand"))
        except (cq.CQRefused, ValueError, DatabaseError) as refused:
            models.VotingRuleCheck.objects.filter(pk__in=made).delete()
            log.warning("Voting rules by hand not recorded. %s", type(refused).__name__)
            context["problem"] = (str(refused) if isinstance(refused, cq.CQRefused) else "") or BY_HAND_REFUSED
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        if set(changes) == {"enabled"}:
            messages.success(request, HAND_COPY["only_switch"])
        else:
            messages.success(request, HAND_COPY["recorded"] + " " + HAND_COPY["on" if changes.get("enabled") else "still_off"])
        return redirect(back)
    return render(request, "core/voting_rules_by_hand.html", context, status=400 if posting and form.errors else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@or_unavailable
def outside(request, org):
    """As for rounding, recheck the office under the locks that protect the write."""
    from core import outside_meeting as meeting, whose_rules

    posting = request.method == "POST"
    scope = dict(credential=request.user, organism_uuid=org)
    try:
        owner = member_navigation.member_organisation_name(**scope)
        organisation = models.LivingOrganism.objects.get(organism_id=org)
        if not voting_rules.has_board(organisation):
            raise discussion.DiscussionUnavailable()
        person = request.intevia_identity
        problem = None
        refused = False
        if posting:
            try:
                with voting_rules.taking_turns(organisation), transaction.atomic():
                    _lock_actor(database_alias="default", credential=request.user, unavailable=discussion.DiscussionUnavailable)
                    _lock_registered_organism("default", org)
                    member_navigation.member_organisation_name(**scope)
                    on = cq.settings(**scope)["settings"]["enabled"]
                    if not (_is_coordinator(organisation, request) or
                            (not on and organisation.founder_identity_id == person.pk)):
                        raise discussion.DiscussionUnavailable()
                    if whose_rules.closed_line(organisation, "outside"):
                        raise meeting.InvalidAnswer("Your Board confirmed this answer. Nothing was changed.")
                    meeting.save(organisation, person, request.POST, meeting.latest(org), meeting.choices(organisation))
                return redirect(meeting.link(org))
            except voting_rules.TurnTaken:
                problem = voting_rules.TURN_TAKEN
            except meeting.AnswerWaits:
                refused = True
            except meeting.InvalidAnswer as error:
                problem = str(error)
        on = cq.settings(**scope)["settings"]["enabled"]
        may = _is_coordinator(organisation, request) or (not on and organisation.founder_identity_id == person.pk)
        confirmed = whose_rules.closed_line(organisation, "outside")
        clauses = meeting.choices(organisation) if may else []
        row = meeting.latest(org)
        waiting = refused or (row is not None and meeting.before_board(organisation))
        show = may and not waiting and not confirmed and (not row or problem or request.GET.get("change") == "1")
        return render(request, "core/outside_meeting.html", dict(
            organisation=owner, library_org=org, back=reverse("voting_rules", args=[org]),
            question=meeting.QUESTION, options=meeting.OPTIONS, clauses=clauses, seen=meeting.mark(row, clauses),
            # Only a press can say that nothing was changed. A reader who may not correct it is not told to wait.
            waiting=meeting.WAIT if refused else meeting.WAIT[:2] if waiting and may else (), refused=refused, problem=problem, show=show, confirmed=confirmed, may=may, on=on,
            history=list(meeting.history(org)), current=meeting.summary(row)), status=409 if problem or refused else 200)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable, models.LivingOrganism.DoesNotExist):
        return render(request, "core/organisation_unavailable.html", {"refused_submission": posting}, status=404)
