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
from django.views.decorators.http import require_http_methods

from core import corrected_clauses, models, voting_rules
from core.cache import personal_response
from core.founding import constitution_import
from src.intevia.services import cq, discussion, library_laws, member_navigation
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


def body_lines(settings, body, links, corrected=None, who="people", size=None, silent=(), unread=False):
    """One body's four lines from main's settings: the organisation's own values, with a provision's laid over them.

    ``silent`` names the lines of which an approved copy was read and gives no clause. Only there does a page say that
    the constitution does not say (direction 301). ``unread`` is a constitution with no approved copy."""
    values = {key: settings[key] for key in voting_rules.USUAL_VALUES}
    values.update({key: None for key in voting_rules.SHARE_KEYS})
    cited = {}
    for law in settings.get("provisions", []):
        if law.get("stage") == "VOTE" and law.get("decision") == "ALL_DECISIONS" and law.get("setting") in KEYS and (
                law.get("body") in body):
            values.update({key: value for key, value in law["value"].items() if key in values})
            cited[KEYS[law["setting"]]] = law
    said = voting_rules.words(values, who, size)
    usual = voting_rules.words(voting_rules.USUAL_VALUES)
    lines = []
    for key, label in voting_rules.LABELS:
        law = cited.get(key)
        lines.append({"label": label, "words": said[key], "clause": law and law["provision"],
                      "url": links.get(str(law["binding"])) if law and "binding" in law else None,
                      "corrected": corrected_clauses.note(corrected, law["provision"]) if law else None,
                      "source": "" if law else (voting_rules.USUAL + (SILENT if key in silent else UNREAD if unread else ".") if said[key] == usual[key]
                                                else "Your organisation's own choice. No clause is cited."),
                      "locked": SET_BY_CLAUSE if law else ""})
    days = settings.get("vote_days") or voting_rules.USUAL_VOTE_DAYS
    lines.append({"label": voting_rules.LASTS, "words": voting_rules.lasts_words(days), "clause": None, "url": None,
                  "corrected": None, "locked": "",
                  "source": voting_rules.USUAL if days == voting_rules.USUAL_VOTE_DAYS else "Your organisation's own choice."})
    return lines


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
    corrected = corrected_clauses.read(org)
    board = next((circle for circle in directory["circles"] if circle["kind"] == "GOVERNANCE"), None)
    board_uuid = board and board["circle_uuid"]
    # Keep the preview separate from main's current settings and history.
    preview = (voting_rules.as_switched_on(organisation, board_uuid, settings)
               if organisation and not settings.get("enabled") else settings)
    bodies = []
    state = voting_rules.constitution(organisation)
    quiet = voting_rules.silent(organisation)
    said_of = lambda body: {"silent": {line for whose, line in quiet if whose == body}, "unread": state == voting_rules.UNREAD}
    if board is not None:
        bodies.append({"heading": voting_rules.HEADINGS["BOARD"][0],
                       "lines": body_lines(preview, ("ALL_BOARDS", str(board["circle_uuid"])), links, corrected,
                                           "trustees", _seats(organisation), **said_of("BOARD"))})
    bodies.append({"heading": voting_rules.HEADINGS["MEMBERS"][0], "lines": body_lines(preview, ("ALL_BOARDS", "LO"), links, corrected, "members",
                                                                                             **said_of("MEMBERS"))})
    unchecked = voting_rules.to_check(organisation) if organisation and not settings.get("enabled") else []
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
    except Exception as exc:
        log.error("The constitution's voting rules could not be read. %s", type(exc).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    if differs or nobodys:
        # An unplaced clause or a difference is not evidence of silence.
        for line in (line for body in bodies for line in body["lines"]):
            if line["source"].startswith(voting_rules.USUAL + ". "):
                line["source"] = voting_rules.USUAL + "."
    may_record = _may_record(organisation, request, settings)
    if may_record and not unchecked:
        # Checked, and main holds another rule: the same page asks which is right.
        unchecked = voting_rules.differences(organisation, board_uuid, preview)
    by_hand_url = reverse("voting_rules_by_hand", args=[org]) if may_record else None
    cited = any(line["clause"] for body in bodies for line in body["lines"])
    return render(request, "core/voting_rules.html", {
        "organisation": owner, "library_org": org, "bodies": bodies, "on": bool(settings.get("enabled")), "cited": cited,
        "steps": path(history, names), "differs": differs,
        "chose": chose, "earlier": earlier,
        # A share nobody has said how to round (C1-1835). The Organisation Coordinator is asked; others are told who can say.
        "ask_rounding": asked, "rounding": {"ask_rounding": asked}, "may_round": bool(asked) and _is_coordinator(organisation, request),
        "rounding_unread": asked is None and ROUNDING_UNREAD, "rounding_unread_lines": ROUNDING_UNREAD_LINES,
        "rounding_url": reverse("voting_rules_rounding", args=[org]),
        "ask_coordinator": [voting_rules.ROUNDING_ASK_COORDINATOR.format(clause=entry["clause"]) for entry in asked or ()],
        "no_board": no_board, "no_board_why": voting_rules.NO_BOARD, "unanswered": nobodys,
        "unanswered_effect": "INTEVIA does not count votes by it." if settings.get("enabled") else
                             "INTEVIA does not use it until your Organisation Coordinator says.",
        "meetings": meetings, "no_meeting_vote": voting_rules.NO_MEETING_VOTE,
        "by_hand_url": by_hand_url,
        "unread": voting_rules.unread_lines(organisation, settings, may_record), "read": state == voting_rules.READ,
        "check_url": reverse("voting_rules_check", args=[org]) if unchecked and may_record else None,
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


BY_HAND_ONLY_OFF = "Voting is on. A change to these rules is now decided by vote."
BY_HAND_REFUSED = "INTEVIA could not record these rules. Nothing has changed."
SHARES = {"2/3": (2, 3, "At least two thirds"), "3/4": (3, 4, "At least three quarters"), "3/5": (3, 5, "At least three fifths"),
          "ALL": (1, 1, "Everyone")}


class ByHandForm(django_forms.Form):
    """The rules an Organisation Coordinator records by hand while voting is off: main's own values, with no clause."""

    take_part = django_forms.ChoiceField(
        label="How many must take part?", widget=django_forms.RadioSelect, initial="MAJORITY",
        choices=[("MAJORITY", "More than half of those who may vote"), ("ABSOLUTE", "At least a number of people"),
                 ("PERCENT", "At least a percentage of those who may vote")])
    take_part_value = django_forms.IntegerField(
        required=False, min_value=1, label="That number or percentage",
        help_text="By hand, a number of people is 3 or more and a percentage is 51 to 100. INTEVIA holds a smaller "
                  "number or share only as a clause of a constitution.")
    carried = django_forms.ChoiceField(
        label="What counts as carried?", widget=django_forms.RadioSelect, initial="MAJORITY",
        # The same list as the page where each rule is checked (addition A to direction 196).
        choices=[(key, words) for key, words, _ in voting_rules.AGREE])
    carried_percent = django_forms.IntegerField(required=False, min_value=51, max_value=100,
                                                label="Another percentage, from 51 to 100")
    base = django_forms.ChoiceField(label="What is it counted from?", initial="VOTES_CAST",
                                    choices=list(voting_rules.BASE_WORDS.items()))
    abstain = django_forms.ChoiceField(label="May a person abstain?", widget=django_forms.RadioSelect,
                                       choices=[("no", "No"), ("yes", "Yes")], initial="no")
    switch_on = django_forms.BooleanField(required=False, label="Switch voting on with these rules",
                                          help_text=None)

    def clean(self):
        data = super().clean()
        kind, value = data.get("take_part"), data.get("take_part_value")
        if kind == "ABSOLUTE" and (value is None or value < 3):
            self.add_error("take_part_value", "Give a number of people, 3 or more.")
        if kind == "PERCENT" and (value is None or not 51 <= value <= 100):
            self.add_error("take_part_value", "Give a percentage from 51 to 100.")
        if data.get("carried") == "PERCENT" and data.get("carried_percent") is None:
            self.add_error("carried_percent", "Give a percentage from 51 to 100.")
        if data.get("carried") == "OTHER":
            self.add_error("carried", voting_rules.SOMETHING_ELSE)
        return data


def _agreed(data):
    # The share a person chose for what counts as carried: one of the named shares, or another percentage.
    if data["carried"] == "MAJORITY":
        return None, None
    if data["carried"] == "PERCENT":
        return data["carried_percent"], 100
    return SHARES[data["carried"]][:2]


def by_hand_changes(data, current):
    """The patch main is sent: only what differs from the settings as they stand. No clause is cited."""
    wanted = {"quorum_form": data["take_part"],
              "quorum_value": data["take_part_value"] if data["take_part"] != "MAJORITY" else None,
              "threshold": "MAJORITY" if data["carried"] == "MAJORITY" else "FRACTION",
              "numerator": _agreed(data)[0], "denominator": _agreed(data)[1],
              "threshold_base": data["base"], "abstention": data["abstain"] == "yes"}
    if data.get("switch_on"):
        wanted["enabled"] = True
    return {key: value for key, value in wanted.items() if current.get(key) != value}


BY_HAND_DIFFERS = ("These rules differ from what was confirmed from your constitution. Nothing is recorded yet. "
                   "Read both below, then record them only if the rules you entered are the right ones.")
BY_HAND_CHANGED = ("The rules INTEVIA holds have changed since this page was shown. Nothing is recorded yet. It now holds: "
                   "{held}. Press again only if the rules you entered are the right ones.")
BY_HAND_UNCOMPARED = ("INTEVIA could not compare these rules with what was checked before just now. Nothing has changed. "
                      "Please try again.")


def entered_rule(data):
    """The rules entered by hand, whole, in main's own values."""
    return {**voting_rules.USUAL_VALUES, **{key: value for key, value in by_hand_changes(data, {}).items() if key != "enabled"}}


def by_hand_differences(organisation, data, standing=None):
    """Where the rules entered by hand differ from the rules a person said are right, or from the approved answers.

    ``standing`` holds the checks (voting_rules.checked). Where a line has one, it is what is compared, by
    everything main counts by (direction 206); a line nobody has checked is compared with the approved answer.

    The approved answers are compared whether or not the constitution's words are law yet (direction 166): rules by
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
        reads = "At least one third of those who may vote" if entry.get("third") else voting_rules.words(dict(
            voting_rules.USUAL_VALUES, **{key: value for key, value in entry["value"].items() if key != "waive_minimum"}))[line]
        if entry.get("share"):
            reads = voting_rules.take_part_words(dict(entry["value"], **entry["share"]), voting_rules.WHO[body])
        if reads != entered[line]:
            rows.append({"clause": entry["clause"], "body": voting_rules.BODIES[body], "label": entry["label"],
                         "said": entry["said"], "reads": reads, "why": "", "entered": entered[line]})
    for gap in reading["gaps"]:
        if gap["line"] not in entered or (gap["body"], gap["line"]) in said_lines:
            continue
        rows.append({"clause": gap["clause"], "body": voting_rules.BODIES[gap["body"]], "label": gap["label"],
                     "said": gap["said"], "reads": "", "why": gap["why"], "entered": entered[gap["line"]]})
    return rows


def _say_entered(organisation, person, data, standing):
    """What is recorded by hand after the checks is that person's newest word: each check it differs from is said anew."""
    whole, made = entered_rule(data), []
    for check in standing.values():
        apart = voting_rules.rules_differ(voting_rules.said_rule(check), whole)
        if set(apart) - {"abstain"}:
            check = voting_rules.say_recorded(organisation, person, check, check.line, whole)
            made.append(check.pk)
        if check.line == "carried" and voting_rules.said_rule(check)["abstention"] != whole["abstention"]:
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

    A press reads, compares and writes in the organisation's turn, so no other press comes between (direction 209).
    """
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    if request.method != "POST" or organisation is None:
        return _by_hand(request, org)
    try:
        with voting_rules.taking_turns(organisation):
            return _by_hand(request, org)
    except voting_rules.TurnTaken:
        return _by_hand(request, org, taken=True)


def _by_hand(request, org, taken=False):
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
               "key": request.POST.get("key") or uuid4(), "seen": str(current["version"]) if not posting else request.POST.get("seen", "")}
    if current["settings"].get("enabled"):
        return render(request, "core/voting_rules_by_hand.html", context | {"closed": BY_HAND_ONLY_OFF}, status=409 if posting else 200)
    settings = current["settings"]
    carried = next((key for key, (top, bottom, _) in SHARES.items()
                    if (settings.get("numerator"), settings.get("denominator")) == (top, bottom)),
                   "PERCENT" if settings.get("denominator") == 100 else "MAJORITY")
    form = ByHandForm(request.POST if posting else None, initial=None if posting else {
        "take_part": settings["quorum_form"] if settings["quorum_form"] in ("ABSOLUTE", "PERCENT") else "MAJORITY",
        "take_part_value": settings.get("quorum_value"), "carried": carried, "base": settings["threshold_base"],
        "carried_percent": settings.get("numerator") if carried == "PERCENT" else None,
        "abstain": "yes" if settings["abstention"] else "no", "switch_on": True})
    context["form"] = form
    if taken:
        context["problem"] = voting_rules.TURN_TAKEN
        return render(request, "core/voting_rules_by_hand.html", context, status=409)
    if posting and form.is_valid():
        if context["seen"] != str(current["version"]):
            # An old page does not replace rules recorded since, unseen (direction 209). A page sent back for any
            # other reason keeps its old mark: only this one shows the rules held now, and so takes theirs (210).
            context["seen"] = str(current["version"])
            said = voting_rules.words({key: settings[key] for key in voting_rules.USUAL_VALUES})
            context["problem"] = BY_HAND_CHANGED.format(held="; ".join(
                f"{label.lower()}, {said[key].rstrip('.')}" for key, label in voting_rules.LABELS))
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        changes = by_hand_changes(form.cleaned_data, settings)
        left = voting_rules.to_check(organisation) if changes.get("enabled") else []
        if left:
            # Voting is switched on once every rule read from the constitution is checked (direction 196).
            context["problem"] = voting_rules.not_checked_words(left) + " Nothing has changed."
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        try:
            standing = voting_rules.checked(organisation)
            differ = by_hand_differences(organisation, form.cleaned_data, standing)
        except DatabaseError:
            raise
        except Exception as exc:
            log.error("Rules by hand could not be compared with the constitution. %s", type(exc).__name__)
            context["problem"] = BY_HAND_UNCOMPARED
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        if not changes and not any(row.get("checked") for row in differ):
            context["problem"] = "These are the rules INTEVIA already holds. Nothing has changed."
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        if differ and request.POST.get("shown") != shown_mark(differ):
            # Not recorded: the Coordinator is shown the clause and the entry side by side first.
            context.update(differ=differ, shown=shown_mark(differ), differs=BY_HAND_DIFFERS)
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        # What is said is kept first, so that voting is never on by a rule nobody said; where main refuses the
        # change, what was said is taken back with it.
        made = []
        try:
            with transaction.atomic():
                made = _say_entered(organisation, request.intevia_identity, form.cleaned_data, standing)
            if changes:
                cq.change_settings(**scope, predecessor=current["version"], changes=changes,
                                   request_uuid=uuid5(UUID(str(context["key"])), "voting-rules-by-hand"))
        except (cq.CQRefused, ValueError, DatabaseError) as refused:
            models.VotingRuleCheck.objects.filter(pk__in=made).delete()
            log.warning("Voting rules by hand not recorded. %s", type(refused).__name__)
            context["problem"] = (str(refused) if isinstance(refused, cq.CQRefused) else "") or BY_HAND_REFUSED
            return render(request, "core/voting_rules_by_hand.html", context, status=409)
        messages.success(request, "The rules are recorded." + (" Voting is on." if changes.get("enabled") else " Voting is still off."))
        return redirect(back)
    return render(request, "core/voting_rules_by_hand.html", context, status=400 if posting and form.errors else 200)
