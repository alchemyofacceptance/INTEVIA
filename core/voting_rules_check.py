"""Check how your organisation votes: INTEVIA reads, and a person who knows the constitution says each rule is right.

Direction 196 with addition A (captures XF and XG). Each rule is shown beside its whole clause. "Yes, this is our
rule" keeps INTEVIA's suggestion as that person's word; "Change it" keeps the rule they choose. Nothing INTEVIA
read is followed until then (core/voting_rules.py: suggested, say, checked). The page changes none of main's
settings but one: where main holds a rule recorded by hand that is not the rule a person said is right, both are
shown here and the person says which is right (direction 206). Voting is switched on from the Board's page, once
every line here is checked and no two rules differ.
"""
import logging
import re
from hashlib import sha256
from uuid import uuid5

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_http_methods

from core import models, voting_rules
from core.cache import personal_response
from core.voting_rules_page import or_unavailable
from src.intevia.services import cq, discussion, member_navigation

log = logging.getLogger(__name__)
ON = "Voting is on. Once there is a Board, a change to these rules is decided by its vote."
NOT_SHOWN = "The clause or the rule has changed since this page was shown. Read it again below. Nothing was kept."
CHOOSE = "Choose each part of the rule. Nothing was kept."
TAKE_PART = (("MAJORITY", "More than half of those who may vote"), ("ABSOLUTE", "At least a number of people"),
             ("PERCENT", "At least a percentage of those who may vote"),
             ("GREATER", "A number or a share, whichever is greater"), ("OTHER", "Our rule is something else"))
# The share in "a number or a share, whichever is greater", as a person chooses it: main's own two numbers.
SHARES = (("1/3", "One third", (1, 3)), ("1/4", "One quarter", (1, 4)), ("1/5", "One fifth", (1, 5)), ("1/10", "One tenth", (1, 10)),
          ("1/2", "One half", (1, 2)), ("2/3", "Two thirds", (2, 3)), ("PERCENT", "Another percentage", None))
_LARGER = re.compile(r"such (?:larger|greater|higher) number", re.IGNORECASE)
LARGER = "Your clause lets the trustees set a larger number. If they have, press Change it."
VOTES = {"BOARD": "For the Board's votes in Discussion", "MEMBERS": "For the members' votes in Discussion"}


def _options(body, ask_whose):
    basis = "those who may vote"
    if ask_whose:
        basis = "all trustees in office at the close for a Board vote, or eligible members for a members’ vote"
    elif body == "BOARD":
        basis = voting_rules.SEATED
    return {
        "take_part_options": [(key, label.replace("those who may vote", basis)) for key, label in TAKE_PART],
        "base_options": [(key, basis.capitalize() if key == "ELIGIBLE" and (body == "BOARD" or ask_whose) else label)
                         for key, label in voting_rules.BASE_WORDS.items()],
        "share_label": "The share of " + basis,
    }


def _name(person):
    """Give back the name to show for who said a rule is right, or "the Board's vote" where there is no person."""
    if person is None:
        return "the Board's vote"  # A clause the Board corrected: its own vote is the check (WF1).
    from src.intevia.services import person_names
    return person_names.shown(person)


def cards(organisation, size=None, settings=None, board_uuid=None, version=None):
    """One card for each line that must be checked: the whole clause, what INTEVIA would do, and what was said.

    With main's ``settings`` each worked example is by the rule main would really use, clauses laid over them."""
    # What was last said is read before anything the card shows. A rule said while the page is being drawn then leaves
    # an old mark on a new card, and the press is asked again; it never leaves a new mark on an old card (210).
    newest = {key: row.pk for key, row in voting_rules._newest(organisation).items()}
    held = voting_rules.as_switched_on(organisation, board_uuid, settings) if settings else None
    made, standing, wait = voting_rules.suggested(organisation), voting_rules.checked(organisation), voting_rules.waiting(organisation)
    from core.voting_rules_page import _named_rules
    choices = _named_rules(organisation, version)
    named = voting_rules.clauses_to_name(organisation)
    shown = []
    bodies = voting_rules.bodies_of(organisation)
    for body, line in voting_rules.required(organisation):
        one, check = made[(body, line)], standing.get((body, line))
        who = voting_rules.WHO[body]
        seats = size if body == "BOARD" else None
        label = dict(voting_rules.LABELS)[line].lower()
        clauses = [{"pk": clause.pk, "number": clause.number, "heading": clause.heading, "words": voting_rules.clause_words(clause)}
                   for clause in one["clauses"]]
        # A clause's rule is the person's to check. A no-clause acknowledgement
        # retains its stored usual-rule marker, but shows the Board default, not the
        # old raw members' values. A named choice remains a choice.
        used = voting_rules.main_counts_by(held or {}, body, board_uuid, choices)
        def displayed(rule):
            shown_rule = dict(rule)
            if body == "BOARD":
                if line == "carried" and "base" not in choices and used.get("threshold_base") == "ELIGIBLE":
                    shown_rule["threshold_base"] = "ELIGIBLE"
                if line == "take_part" and "take_part" not in choices and used.get("quorum_form") == "NO_FLOOR":
                    shown_rule.update(quorum_form="NO_FLOOR", quorum_value=None)
            return shown_rule
        shown_rule = (displayed(one["rule"]) if not clauses else one["rule"]) if one["rule"] else None
        words = voting_rules.rule_words(line, shown_rule, who).rstrip(".") if shown_rule else ""
        suggestion = shown_rule and voting_rules.used_example(line, shown_rule, shown_rule if clauses else used, seats, who)
        card = {
            "id": f"{body}.{line}", "anchor": f"{body.lower()}-{line.replace('_', '-')}", "line": line, "body": body,
            "heading": (f"Clause {clauses[0]['number']}" if len(clauses) == 1 else voting_rules.BODIES[body]) + f": {label}",
            "votes": VOTES[body], "clauses": clauses, "found": one["found"], "ask": one["ask"], "rule": one["rule"],
            "meeting_numbers": [c.number for c in one.get("meetings", [])],
            "words": words, "example": suggestion or "",
            "larger": LARGER if line == "take_part" and one["rule"] and any(_LARGER.search(c["words"]) for c in clauses) else "",
            # What INTEVIA read where it still asks: said, and never chosen for the person (direction 212).
            "read": one["read"], "read_clause": one["read_clause"] and one["read_clause"].pk,
            "read_words": voting_rules.rule_words(line, one["read"], who).rstrip(".") if one["read"] else "",
            "read_example": voting_rules.example(line, one["read"], seats, who) if one["read"] else "",
            # Where INTEVIA found nothing, the person may still name the clause that gives their rule.
            "name_clause": [] if clauses else [
                {"pk": clause.pk, "number": clause.number, "heading": clause.heading} for clause in named
                if voting_rules.board_clause_applies(clause, line)],
            "ask_whose": one["ask_whose"], "waiting": (body, line) in wait,
            "whose_before": [WHOSE_BEFORE.format(which=f"clause {number}" if len(clauses) > 1 else "this",
                                                   owner=voting_rules.OWNED[whose])
                             for number, whose in one.get("whose_before", ())] if one["ask_whose"] else [],
            **_options(body, one["ask_whose"]),
            "checked": None,
        }
        # A mark of exactly what was shown: the clause's words and the suggestion. A press keeps a rule only
        # when the page it came from showed these, and nobody has said another since (direction 209).
        card["mark"] = sha256(repr((card["id"], [(c["pk"], c["words"]) for c in clauses], one["rule"], words, one["ask"], one["read"], one["ask_whose"],
                                    # Where the person also says whose vote it is, either body's rule may be replaced.
                                    [newest.get((whose, line)) for whose in (
                                        bodies if one["ask_whose"] else (body,))])
                                   ).encode()).hexdigest()[:24]
        if check is not None:
            checked_rule = displayed(check.rule) if check.clause_id is None and check.rule == voting_rules.usual_rule(line) else check.rule
            card["checked"] = {"words": voting_rules.rule_words(line, checked_rule, who).rstrip("."), "by": _name(check.checked_by),
                               "at": check.checked_at, "clause": check.clause_number,
                               # A clause the person named, which INTEVIA found nothing in, is shown whole beside its rule.
                               "beside": "" if check.clause_id in {c["pk"] for c in clauses} else check.clause_words,
                               "example": voting_rules.used_example(line, checked_rule, used, seats, who)}
        shown.append(card)
    return shown


WHOSE_BEFORE = "At Birth {which} was said to be {owner} rule."
NOT_SAVED = mark_safe("INTEVIA could not save your answer.<br>Nothing was kept.<br>Try again.")
SETTLED = {"said": "Kept. INTEVIA will count by the rule you said is right.",
           "hand": "Kept. The rule recorded by hand is now the rule you said is right."}
NOT_SETTLED = "INTEVIA could not change the rule it holds. Nothing has changed."


def settling(organisation, board_uuid, current, size=None):
    """Each place where main would count by a rule other than the one said to be right: both, whole, to choose from."""
    rows = voting_rules.differences(organisation, board_uuid,
                                    voting_rules.as_switched_on(organisation, board_uuid, current["settings"]))
    for row in rows:
        who, seats = voting_rules.WHO[row["body"]], size if row["body"] == "BOARD" else None
        row.update(id=f"{row['body']}.{row['part']}", votes=VOTES[row["body"]], label=dict(voting_rules.LABELS)[row["part"]].lower(),
                   said_words=voting_rules.part_words(row["part"], row["said"], who),
                   used_words=voting_rules.part_words(row["part"], row["used"], who),
                   by=_name(row["check"].checked_by), at=row["check"].checked_at,
                   example="" if row["part"] == "abstain" else voting_rules.example(
                       row["part"], voting_rules._own(row["part"], row["used"]), seats, who))
        # A press settles only the two rules that were on the page, by the settings as they stood.
        row["mark"] = sha256(repr((row["id"], row["said_words"], row["used_words"], row["check"].pk,
                                   str(current["version"]))).encode()).hexdigest()[:24]
    return rows


def settle(scope, organisation, person, current, rows, sent):
    """One press on two rules that differ. Returns the words for the person. ValueError where nothing was changed."""
    row = next((one for one in rows if one["id"] == sent.get("settle")), None)
    if row is None or sent.get("mark") != row["mark"] or sent.get("right") not in SETTLED:
        raise ValueError(NOT_SHOWN)
    if sent["right"] == "hand":
        voting_rules.say_recorded(organisation, person, row["check"], row["part"], row["used"])
        return SETTLED["hand"]
    # The whole answer is a choice, including fields whose values are already held.
    # The Board's ballot distinguishes such a named choice from an unnamed default.
    keys = {"take_part": ("quorum_form", "quorum_value"), "abstain": ("abstention",),
            "carried": ("threshold", "numerator", "denominator", "threshold_base")}[row["part"]]
    try:
        cq.change_settings(**scope, predecessor=current["version"], changes={key: row["said"].get(key) for key in keys},
                           request_uuid=uuid5(organisation.organism_id, f"as-said:{current['version']}:{row['id']}"))
    except (cq.CQRefused, DatabaseError) as refused:
        log.warning("The rule a person said was not recorded. %s", type(refused).__name__)
        raise ValueError((str(refused) if isinstance(refused, cq.CQRefused) else "") or NOT_SETTLED)
    return SETTLED["said"]


def _whole(value, low, high):
    return int(value) if (value or "").isdigit() and low <= int(value) <= high else None


def _number_or_share(sent):
    """A number or a share, whichever is greater, from its three parts. Each part not given is asked for by name."""
    number, part = _whole(sent.get("tp_value"), 1, 999), {key: share for key, _, share in SHARES}.get(sent.get("tp_share"))
    if sent.get("tp_share") == "PERCENT":
        percent = _whole(sent.get("tp_share_percent"), 1, 99)
        part = percent and (percent, 100)
    way = sent.get("tp_round")
    if number is None or not part:
        raise ValueError("Give the number of people and the share. Nothing was kept.")
    if way not in voting_rules.ROUNDINGS:
        raise ValueError("Say how the share is rounded to a whole person. Nothing was kept.")
    if way == "NEAREST" and part[1] % 2 == 0:
        raise ValueError("With this share, “nearest” can fall exactly between two whole people. Say whether it is rounded "
                         "up or down. Nothing was kept.")
    return voting_rules.rule_of("take_part", {"quorum_form": "ABSOLUTE", "quorum_value": number, "quorum_share_numerator": part[0],
                                              "quorum_share_denominator": part[1], "quorum_share_rounding": way})


def said_rule(card, sent):
    """The rule a person chose on a card, in main's own values. ValueError with what to do where it is not whole."""
    if card["line"] == "take_part":
        form = sent.get("tp")
        if form not in dict(TAKE_PART) or form == "OTHER":
            raise ValueError(CHOOSE)
        if form == "GREATER":
            return _number_or_share(sent)
        value = None if form == "MAJORITY" else _whole(sent.get("tp_value"), 1, 100 if form == "PERCENT" else 999)
        if form != "MAJORITY" and value is None:
            raise ValueError("Give the number of people, or the percentage from 1 to 100. Nothing was kept.")
        return voting_rules.rule_of("take_part", {"quorum_form": form, "quorum_value": value})
    choice = {key: share for key, _, share in voting_rules.AGREE}
    agree, base = sent.get("agree"), sent.get("base")
    if agree not in choice or agree == "OTHER" or base not in voting_rules.BASE_WORDS:
        raise ValueError(CHOOSE)
    if agree == "MAJORITY":
        return voting_rules.rule_of("carried", {"threshold": "MAJORITY", "numerator": None, "denominator": None, "threshold_base": base})
    share = choice[agree]
    if agree == "PERCENT":
        percent = _whole(sent.get("agree_percent"), 51, 100)
        if percent is None:
            raise ValueError("Give a percentage from 51 to 100. Nothing was kept.")
        share = (percent, 100)
    return voting_rules.rule_of("carried", {"threshold": "FRACTION", "numerator": share[0], "denominator": share[1], "threshold_base": base})


def keep(organisation, person, card, sent):
    """Keep one press on one card. Returns the words for the person. ValueError where nothing was kept."""
    if sent.get("mark") != card["mark"]:
        raise ValueError(NOT_SHOWN)
    press, choose_clause = sent.get("say"), "Choose the clause this rule comes from. Nothing was kept."
    clause_pks, chosen = [clause["pk"] for clause in card["clauses"]], _whole(sent.get("clause"), 1, 10 ** 12)
    if press == "read" and card["read"]:
        picked = card["read_clause"]  # INTEVIA read the rule in this clause, and the page said so.
    elif clause_pks:
        picked = chosen if len(clause_pks) > 1 else clause_pks[0]
        if picked not in clause_pks:
            raise ValueError(choose_clause)
    else:
        picked = chosen
        if picked and picked not in [clause["pk"] for clause in card["name_clause"]]:
            raise ValueError(choose_clause)
    clause = models.ConstitutionClause.objects.get(pk=picked) if picked else None
    body = card["body"]
    if card["ask_whose"]:
        body = sent.get("whose")
        if (body, card["line"]) not in voting_rules.required(organisation):
            raise ValueError("Say whose vote this rule is for. Nothing was kept.")
    if press == "other" or (press != "read" and sent.get("tp" if card["line"] == "take_part" else "agree") == "OTHER"):
        voting_rules.say_something_else(organisation, person, body, card["line"], clause)
        return voting_rules.SOMETHING_ELSE
    if press == "yes" and card["rule"] is not None:
        rule, clause = card["rule"], clause if clause_pks else None  # INTEVIA's suggestion, now this person's word.
    elif press == "read" and card["read"]:
        rule = card["read"]
    elif press in ("yes", "change"):
        rule = said_rule(card, sent)
        if clause is None and rule != voting_rules.usual_rule(card["line"]):
            raise ValueError(choose_clause if card["name_clause"] else voting_rules.NO_CLAUSE)
    else:
        raise ValueError(CHOOSE)
    voting_rules.say(organisation, person, body, card["line"], rule, clause)
    return "Kept. " + (card["words"] if press == "yes" and card["rule"] is not None else
                       voting_rules.rule_words(card["line"], rule, voting_rules.WHO[body]).rstrip(".")) + "."


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@or_unavailable
def page(request, org):
    """A press reads, compares and writes in the organisation's turn, so no other press comes between."""
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    if request.method != "POST" or organisation is None:
        return _page(request, org)
    try:
        with voting_rules.taking_turns(organisation):
            return _page(request, org)
    except voting_rules.TurnTaken:
        return _page(request, org, taken=True)


def _page(request, org, taken=False):
    from core import board_seats, essential_answers
    from core.voting_rules_page import _seats, _trustees

    scope = {"credential": request.user, "organism_uuid": org}
    posting = request.method == "POST"
    try:
        with transaction.atomic():
            owner = member_navigation.member_organisation_name(**scope)
            directory = member_navigation.member_navigation(**scope)
            current = cq.settings(**scope)
        organisation = models.LivingOrganism.objects.get(organism_id=org)
        person = request.intevia_identity
        if not (organisation.founder_identity_id == person.pk or board_seats._coordinator(organisation, person)):
            raise discussion.DiscussionUnavailable()
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable, models.LivingOrganism.DoesNotExist):
        return render(request, "core/organisation_unavailable.html", {"refused_submission": posting}, status=404)
    back = reverse("voting_rules", args=[org])
    board = next((circle for circle in directory["circles"] if circle["kind"] == "GOVERNANCE"), None)
    context = {"organisation": owner, "library_org": org, "back": back,
               "board_url": reverse("circle_page", args=[org, board["circle_uuid"]]) if board else None,
               "shares": [(key, words) for key, words, _ in SHARES],
               "roundings": [(key, words.capitalize()) for key, words in voting_rules.ROUNDINGS.items()], "agree": [(key, words) for key, words, _ in voting_rules.AGREE],
               "support": voting_rules.SOMETHING_ELSE, "ask_whose": voting_rules.ASK_WHOSE}
    if voting_rules.has_board(organisation):
        from core import outside_meeting
        context["outside_url"] = outside_meeting.link(org)
        context["outside"] = outside_meeting.summary(outside_meeting.latest(org))
    if current["settings"].get("enabled"):
        from core import whose_rules
        whose = whose_rules.beside_the_rules(organisation, board["circle_uuid"]) if board else None
        return render(request, "core/voting_rules_check.html", context | {"closed": ON, "whose": whose}, status=409 if posting else 200)
    # The people in office, once there are enough of them. Before that, the seats there will be.
    held = _trustees(organisation)
    board_uuid, size = board["circle_uuid"] if board else None, held if held >= 3 else _seats(organisation)
    try:
        essential = essential_answers.panel(organisation) if voting_rules.has_board(organisation) else None
        context.update(essential=essential, edit_answers=request.GET.get("answers") == "change")
        context["bodies"] = [(key, voting_rules.BODIES[key]) for key in voting_rules.bodies_of(organisation)]
        reading = voting_rules.reading_of(organisation)
        context["no_board"] = voting_rules.no_board_lines(reading)
        context["meetings"] = voting_rules.meeting_cards(reading) if essential else []
        context["no_meeting_vote"] = "" if voting_rules.meetings_open() else voting_rules.NO_MEETING_VOTE
        shown = cards(organisation, size, current["settings"], board_uuid, current["version"])
        rows = settling(organisation, board_uuid, current, size)
    except DatabaseError as exc:
        log.error("The rules to check could not be read. %s", type(exc).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    context["no_board_why"], status = voting_rules.NO_BOARD, 200
    if taken:
        status, context["problem"] = 409, voting_rules.TURN_TAKEN
    elif posting and request.POST.get("essentials"):
        try:
            essential_answers.save(organisation, person, essential, request.POST)
            return redirect(reverse("voting_rules_check", args=[org]) + "#essential-answers")
        except ValueError as refused:
            status, context["problem"] = 409, str(refused)
            context["edit_answers"] = True
        except DatabaseError:
            status, context["problem"] = 503, NOT_SAVED
    elif posting and request.POST.get("settle"):
        try:
            messages.success(request, settle(scope, organisation, person, current, rows, request.POST))
            return redirect(reverse("voting_rules_check", args=[org]))
        except ValueError as refused:
            status, context["problem"] = 409, str(refused)
        except DatabaseError as exc:
            log.error("Which of two rules is right could not be saved. %s", type(exc).__name__)
            status, context["problem"] = 503, NOT_SAVED
    elif posting:
        card = next((one for one in shown if one["id"] == request.POST.get("line")), None)
        try:
            if card is None:
                raise ValueError(NOT_SHOWN)
            messages.success(request, keep(organisation, person, card, request.POST))
            return redirect(reverse("voting_rules_check", args=[org]) + "#" + card["anchor"])
        except ValueError as refused:
            status = 409
            if card is not None:
                card["problem"] = str(refused)
            else:
                context["problem"] = str(refused)
        except DatabaseError as exc:
            log.error("A rule that a person checked could not be saved. %s", type(exc).__name__)
            status, card["problem"] = 503, NOT_SAVED
    # "Change it" is a link that opens the same choices on the same page, with no script.
    for card in shown:
        card["open"] = bool(card.get("problem")) or request.GET.get("change") == card["id"] or (
            card["rule"] is None and not card["checked"])
        card["change_url"] = f"?change={card['id']}#{card['anchor']}"
    done = sum(1 for card in shown if card["checked"])
    context.update(cards=shown, settle=rows, done=done, total=len(shown), all_checked=done == len(shown) and not rows
                   and not (essential and essential["problem"]))
    return render(request, "core/voting_rules_check.html", context, status=status)
