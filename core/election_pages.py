"""The pages of an election for a Board office: its vacancy on the office page, and the call."""

import logging
from datetime import datetime
from uuid import UUID, uuid4, uuid5

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse
from django.views.decorators.http import require_http_methods

from core import discussion_forms as forms
from core import vote_words
from core.cache import personal_response
from core.ui_views import is_prefetch
from src.intevia.services import cq, discussion, discussion_posts, election_pages, elections, member_navigation
from src.intevia.services.care_assistance import SettingRefused
from src.intevia.services.decision_words import empty_election

log = logging.getLogger(__name__)

SILENT = "INTEVIA holds no rule for filling this office yet."
SEVERAL = "More than one of your organisation's rules names this office. The Board must settle which one applies."
VOTING_OFF = "Voting is switched off for this organisation. An election needs it switched on in the organisation's settings."
MEMBERS = "Your organisation's rule says the members elect this office. INTEVIA cannot yet open a members' election from this page."
NOMINATION = {
    "A": "A member nominates another member. A nominee is a candidate only if they accept.",
    "B": "The Organisation Coordinator nominates. A nominee is a candidate only if they accept.",
    "C": "A person puts their own name forward.",
}
NOMINATION_DAYS = 7
SECOND_ASKED = "A nomination needs a second trustee to support it before it goes to the vote."
NOT_SECONDED = "A name that was not seconded did not go to the vote."
_FRACTIONS = {(2, 3): "two thirds", (3, 4): "three quarters", (3, 5): "three fifths"}
NO_APPOINTMENT_PAGE = "INTEVIA has no page for that yet, so this page offers no election."
APPOINTED = "Your organisation's rule says this vacancy is filled by appointment, by {who}. " + NO_APPOINTMENT_PAGE
COOPTED = "Your organisation's rule says {who} fills this vacancy by co-option. " + NO_APPOINTMENT_PAGE
_BODIES = {"GOVERNANCE": "the Board", "LO_MEMBERSHIP": "the members", "office:LO_COORDINATOR": "the Organisation Coordinator"}


def _appointer(authority):
    name = (authority or "").removeprefix("body:")
    if name in _BODIES:
        return _BODIES[name]
    if name.startswith("office:"):
        return "the " + name.removeprefix("office:").replace("_", " ").title()
    return "the body your bylaw names"


def appointment_words(instruction):
    """The sentence for a vacancy the constitution fills without an election, or None where it does not."""
    route = (instruction or {}).get("route")
    if route not in ("APPOINTMENT", "COOPTION"):
        return None
    return (APPOINTED if route == "APPOINTMENT" else COOPTED).format(who=_appointer(instruction.get("authority")))


def _days(number):
    return f"{number} day{'' if number == 1 else 's'}"


def _day(stamp):
    day = datetime.fromisoformat(stamp)
    return f"{day.day} {day:%B %Y}"


def rule_label(rule):
    return f"{rule['provision']} · Version {rule['version_number']}"


# What a clause's own quorum brings, and what an office's own quorum replaces whole (migration 0241).
_QUORUM = ("quorum_form", "quorum_value", "waive_minimum", "quorum_share_numerator", "quorum_share_denominator",
           "quorum_share_rounding")


def will_count(settings, counting):
    """The rules an election is counted by: the Board's, with the office's own laid over them.

    An office's rule that gives its own quorum replaces the Board's quorum whole. No share and no waived minimum of
    the Board's stays behind it (direction 213; migration 0241 makes the ballot do the same).
    """
    counting = {key: value for key, value in (counting or {}).items() if key != "method"}
    kept = {key: value for key, value in settings.items() if key not in _QUORUM or "quorum_form" not in counting}
    return kept | counting


def counting_facts(counting):
    """How an election is decided and how many must take part, in the words the call and the ballot share."""
    base = {"ELIGIBLE": "everyone who may vote", "PARTICIPANTS": "everyone who takes part, abstentions included"}.get(
        counting.get("threshold_base"), "the votes cast")
    if counting.get("threshold") == "FRACTION":
        pair = (counting.get("numerator"), counting.get("denominator"))
        share = "At least " + _FRACTIONS.get(pair, f"{pair[0]}/{pair[1]}")
    else:
        share = "More than half"
    quorum = {
        "MAJORITY": "More than half of those who may vote must take part.",
        "ABSOLUTE": f"At least {counting.get('quorum_value')} of those who may vote must take part.",
        "PERCENT": f"At least {counting.get('quorum_value')}% of those who may vote must take part.",
        "NO_FLOOR": "Your rule sets no minimum." if counting.get("waive_minimum") else
                    "Your rule sets no minimum, so INTEVIA's own applies: at least 3 must take part.",
    }.get(counting.get("quorum_form"), "INTEVIA cannot put this rule into words. Read the bylaw.")
    if counting.get("quorum_form") == "ABSOLUTE" and counting.get("quorum_share_denominator"):
        # A number or a share, whichever is greater (direction 172): said as the organisation's own pages say it.
        from core import voting_rules
        quorum = voting_rules.take_part_words(counting, "voters") + " That many must take part."
    if counting.get("quorum_form") in ("MAJORITY", "PERCENT") and counting.get("waive_minimum") is False:
        quorum += " It is never fewer than 3."
    return [("Decided by", f"{share} of {base}. A tie elects nobody."),
            ("Abstaining", "A voter may abstain." if counting.get("abstention") else "The ballot offers no abstention."),
            ("Quorum", quorum)]


def _term(term):
    if term.get("months"):
        years, months = divmod(term["months"], 12)
        length = (f"{years} year" + ("" if years == 1 else "s")) if years and not months else (
            f"{term['months']} month" + ("" if term["months"] == 1 else "s"))
        return f"{length}, from the day the result is declared."
    return f"Until {_day(term['end'])}" if term.get("end") else "Your rule gives no end date."


def rule_facts(plan, settings, label):
    """The rows of "What your constitution says", from the election's own plan and the settings it will use."""
    term = plan.get("term") or {}
    ruled = plan.get("nomination_days") or (NOMINATION_DAYS if plan.get("type") == "OFFICE" else None)
    periods = f"Nominations stay open for up to {_days(ruled or settings['preparation_days'])}. "
    if settings.get("clarity_stage"):
        periods += f"Trustees then have up to {_days(settings['clarity_days'])} to say they are clear on the list. "
    periods += f"Voting then stays open for {_days(settings['vote_days'])}."
    source = (" These come from your organisation's voting settings." if not ruled else
              " The days for nominations come from your election rule. The rest come from your organisation's voting settings."
              if plan.get("nomination_days") else
              " An election of an office keeps nominations open seven days unless its rule gives another number. "
              "The rest come from your organisation's voting settings.")
    return [
        ("Rule", label),
        ("Who votes", "The Board" if plan.get("body") == "GOVERNANCE" else "The members"),
        ("Nominations", NOMINATION.get(plan.get("nomination"), "Read the bylaw.")),
        *counting_facts(will_count(settings, plan.get("counting"))),
        ("Term", _term(term)),
        ("A second", SECOND_ASKED if plan.get("second") else "Your rule asks for no second."),
        ("Periods", periods + source),
        ("Notice", f"Your rule asks for {_days(plan['notice_days'])} of notice. Voting opens that long after the election "
                   "is called." if plan.get("notice_days") else "Your rule asks for no notice."),
    ]


def _rule_url(org):
    try:
        return reverse("election_rule", args=(org,)), "State the election rule"
    except NoReverseMatch:
        return reverse("organisation_laws", args=(org,)), "Open the organisation's laws"


def office_vacancy(credential, org, office, facts, board, can_start):
    """What the office page says under "Vacant": how the place is to be filled, and the way to begin."""
    code = facts.get("code")
    if not code:
        return None
    try:
        record = election_pages.open_vacancy(credential=credential, organism_uuid=org, code=code)
        called = election_pages.open_call(credential=credential, organism_uuid=org, code=code, circle_uuid=board)
        rules = election_pages.office_rules(credential=credential, organism_uuid=org, code=code)
        fills = election_pages.vacancy_rules(credential=credential, organism_uuid=org, code=code)
    except (discussion.DiscussionUnavailable, DatabaseError):
        log.warning("The office page could not read how this vacancy is filled.")
        return None
    vacancy = {"since": record["effective_at"] if record else None, "office": facts.get("label")}
    # The instruction recorded when the office fell vacant decides. A place never yet held has none, and
    # then a single vacancy clause that appoints is read, where no election rule names the office.
    appointed = appointment_words(record.get("instruction")) if record else None
    clause = fills[0] if not record and not rules and len(fills) == 1 else None
    if called:
        vacancy["unfinished"] = called.get("unfinished")
        vacancy["shared"] = called.get("shared")
        vacancy["withdraw_closed"] = called.get("withdraw_closed")
        vacancy.update(state="called", called_at=called["effective_at"],
                       url=reverse("discussion_topic", args=(org, board, called["thread_uuid"])) if board else None)
    elif appointed or (clause and appointment_words(clause["rule"])):
        vacancy.update(state="appointment", message=appointed or appointment_words(clause["rule"]))
        if clause:
            vacancy.update(rule=rule_label(clause), rule_url=reverse(
                "organisation_law_version", args=(org, clause["binding_uuid"], clause["version_number"])))
    elif len(rules) > 1:
        vacancy.update(state="silent", message=SEVERAL)
    elif not rules:
        url, label = _rule_url(org)
        vacancy.update(state="silent", message=SILENT, url=url, url_label=label)
    else:
        rule = rules[0]
        members = rule["rule"].get("body") != "GOVERNANCE"
        vacancy.update(state="rule", rule=rule_label(rule), members=members, message=MEMBERS,
                       rule_url=reverse("organisation_law_version", args=(org, rule["binding_uuid"], rule["version_number"])),
                       url=reverse("election_call", args=(org, office)) if can_start and board and not members else None)
    return vacancy


def _context(request, org, office, *, allow_existing=False):
    """Everything the call needs, read afresh: the office, the Board, its one rule and the planner's answer."""
    from src.intevia.services.office_record import office_record

    page = office_record(credential=request.user, organism_uuid=org, office_definition_uuid=office)
    facts = page["office"]
    code = facts.get("code")
    directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
    board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
    if not code or board is None or not any(term["state"] == "vacant" for term in page["tenure"]):
        raise discussion.DiscussionUnavailable()
    circle = board["circle_uuid"]
    categories = [row for row in forms._board_listing(request.user, org, circle, governance_only=True)["categories"]
                  if row["can_start_topic"]]
    rules = election_pages.office_rules(credential=request.user, organism_uuid=org, code=code)
    if not categories or len(rules) != 1 or rules[0]["rule"].get("body") != "GOVERNANCE":
        raise discussion.DiscussionUnavailable()
    called, latest = election_pages.calls(credential=request.user, organism_uuid=org, code=code)
    if called:
        if not allow_existing:
            raise discussion.DiscussionUnavailable()
        return {
            "office": facts, "office_org": org, "office_uuid": office, "board_circle": circle, "library_org": org,
            "organisation_url": reverse("organisation_home", args=(org,)),
            "office_url": reverse("office_page", args=(org, office)),
            "existing_url": reverse("discussion_topic", args=(org, circle, called["thread_uuid"])) + "#vote",
            "problem": CALL_ALREADY,
        }, None, None
    rule = rules[0]
    record = election_pages.open_vacancy(credential=request.user, organism_uuid=org, code=code)
    citation = dict(binding_uuid=rule["binding_uuid"], version_id=rule["version_id"], provision=rule["provision"],
                    place=code, vacancy_uuid=record["ending"] if record else None)
    proposal = elections.attachment(organism_uuid=org, **citation)
    answer = election_pages.plan(credential=request.user, organism_uuid=org, circle_uuid=circle, proposal=proposal)
    # The call promises what the ballot will use: the Board's clauses are laid over the general settings, as main
    # lays them (direction 155). The election rule's own counting is laid over that in rule_facts.
    from core import voting_rules
    plan, settings = answer["plan"], voting_rules.as_an_election_counts(answer["settings"], circle)
    context = {
        "office": facts, "office_org": org, "office_uuid": office, "board_circle": circle, "library_org": org,
        "organisation_url": reverse("organisation_home", args=(org,)),
        "office_url": reverse("office_page", args=(org, office)),
        "title": f"Elect {vote_words.article(facts['label'])} {facts['label']}", "markdown": "",
        # The latest election for this office, finished or not: the form is signed for it, as the nomination form carries it.
        "latest": str(latest) if latest else None,
    }
    if not settings.get("enabled"):
        context["refused"] = VOTING_OFF
    elif "code" in plan:
        context["refused"] = plan.get("reason") or cq.MESSAGES.get(plan["code"], discussion.UNAVAILABLE)
    else:
        context["facts"] = rule_facts(plan, settings, rule_label(rule))
    category = next((row for row in categories if row["functional_code"] == "DISCUSSION"), categories[0])
    return context, citation, category["category_uuid"]


CALL_ALREADY = "An election for this office is already open. This press opened no other election. Copy your words below if you need them."
CALL_FORM_IS_OLD = "This page was not up to date. No election was called. Read it again, then press."
HELD_SINCE = ("An election for this office was held while your page was open, and it has ended. No election was called. "
              "If you press again, a new election opens.")


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def call(request, org, office):
    """The page that calls an election for an office: it shows what the constitution says, and a press opens a Topic
    with its vote. If an election for the office is open already, the press leads to that one. If one was held and
    ended since the page was drawn, nothing is opened and the page says so."""
    posting = request.method == "POST"
    context = None
    if posting and (is_prefetch(request) or any("prerender" in request.headers.get(key, "").lower()
                                                for key in ("Purpose", "Sec-Purpose"))):
        return forms.refusal(request, "preview")
    try:
        context, citation, category = _context(request, org, office, allow_existing=posting)
        circle = context["board_circle"]
        if context.get("existing_url"):
            context.update(title=forms._one(request.POST, "title", ""), markdown=forms._one(request.POST, "markdown", ""))
            return render(request, "core/election_call.html", context, status=409)
        if not posting or "refused" in context:
            context["command"] = forms.issue_form(request, "election", org, circle, office=office,
                                                  confirmation={"latest": context["latest"]})
            return render(request, "core/election_call.html", context, status=409 if posting else 200)
        token = forms._envelope(request, forms._one(request.POST, "command"), "election", org, circle, None)
        if token["office"] != str(office):
            raise discussion.DiscussionRefused(code="form")
        context.update(title=forms._one(request.POST, "title"), markdown=forms._one(request.POST, "markdown"),
                       command=forms._one(request.POST, "command"))
        if not context["title"].strip() or not context["markdown"].strip():
            context["problem"] = "Give the election a title and a few words for the Board."
            return render(request, "core/election_call.html", context, status=400)
        key, thread = UUID(token["request"]), UUID(token["thread"])
        scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
        drawn, now = token.get("confirmation") or {}, None
        try:
            # One transaction holds the Topic and its election: if the call is refused, no Topic is left behind.
            with transaction.atomic():
                there, latest = election_pages.one_at_a_time(credential=request.user, organism_uuid=org,
                                                             code=context["office"]["code"])
                now = {"latest": str(latest) if latest else None}
                if there:
                    # Somebody opened it since this page was read. The press leads to that one and makes no other.
                    thread = there["thread_uuid"]
                elif drawn == now:
                    topic = discussion_posts.start_topic(**scope, category_uuid=category, post_uuid=UUID(token["post"]),
                                                         request_uuid=key, title=context["title"],
                                                         markdown=context["markdown"], topic_type="SUGGESTION")
                    elections.call(**scope, **citation, request_uuid=uuid5(key, "election-call"),
                                   version_uuid=topic["version"])
        except IntegrityError as error:
            cq.translate_refusal(error)
        if there:
            context.update(problem=CALL_ALREADY,
                           existing_url=reverse("discussion_topic", args=(org, circle, thread)) + "#vote")
            return render(request, "core/election_call.html", context, status=409)
        if drawn != now:
            # Drawn before an election that has been held since: the person is told, and presses again on a fresh form.
            context.update(problem=HELD_SINCE if "latest" in drawn else CALL_FORM_IS_OLD,
                           command=forms.issue_form(request, "election", org, circle, office=office, confirmation=now))
            return render(request, "core/election_call.html", context, status=409)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable, SettingRefused):
        return forms._unavailable(request, org, refused_submission=posting)
    except discussion.DiscussionRefused as refused:
        if refused.code == "DISC_UNAVAILABLE":
            return forms._unavailable(request, org, refused_submission=posting)
        if context is None:
            return forms.refusal(request, refused.code)
        context["problem"] = str(refused) if isinstance(refused, cq.CQRefused) else forms.REASONS.get(
            refused.code, (409, discussion.UNAVAILABLE))[1]
        return render(request, "core/election_call.html", context, status=409)
    response = HttpResponseRedirect(reverse("discussion_topic", args=(org, circle, thread)) + "#vote")
    response.status_code = 303
    return response


NOT_RECORDED = "INTEVIA could not record this. Nothing was changed. Open the election again and check its list."
LIVE = ("PREPARATION", "CLARITY", "VOTING")


def nominating(election):
    """Whether nominations can still be made or answered: the phase, and the database's own clock."""
    return election.get("open", election["phase"] == "PREPARATION")


def _state(row):
    if row["withdrawn"]:
        return "withdrawn"
    if row.get("unfinished"):
        return "unfinished"
    return "accepted" if row["stood"] or row["accepted"] else "waiting"


def second_facts(request, org, circle, thread, election, row):
    if not election["plan"].get("second") or row["withdrawn"]:
        return {}
    if row.get("seconded_by"):
        return {"second": "given", "seconded_by": row["seconded_by"]}
    if not nominating(election):
        return {"second": "missing"}
    facts = {"second": "needed"}
    reader = election["reader"]
    if election.get("on_body", True) and reader not in (row["person"], row.get("nominator")):
        facts.update(second_command=forms.issue_form(request, "nomination", org, circle, thread=thread,
                                                     confirmation={"nomination": str(row["nomination"])}),
                     second_url=reverse("election_second", args=(org, circle, thread)))
    return facts


def leaves_alone(row):
    """Whether this nomination is closed by the election's own act alone, leaving the office record as it is."""
    # The election's own act is the only step left or the only safe one: the office record is shared with another
    # nomination, or already says that the nominee left. The office record is not touched.
    return bool(row.get("half_left") or row.get("shared") and not row["withdrawn"])


def still_named(rows):
    """The people who cannot be nominated again yet: those on the slate, or leaving it half done."""
    # Main takes no second nomination of a person until the election itself has recorded that they left the first.
    return {row["person"] for row in rows if not row["withdrawn"] or row.get("half_left")}


def _answer_form(request, org, circle, thread, row, *buttons):
    # The form holds the answer on the record as it is drawn, and what its buttons are for (finding 73).
    return forms.issue_form(request, "nomination", org, circle, thread=thread, confirmation={
        "nomination": str(row["nomination"]), "answer": _state(row), "buttons": list(buttons)})


def answer_forms(request, org, circle, thread, row):
    """The nominee's own Accept and Decline, for the Topic and for the page where trustees are nominated."""
    if row.get("unfinished"):
        return {"command": _answer_form(request, org, circle, thread, row, "accept", "withdraw"),
                "accept_url": reverse("election_accept", args=(org, circle, thread)),
                "withdraw_url": reverse("election_decline", args=(org, circle, thread))}
    return {"command": _answer_form(request, org, circle, thread, row, "accept", "decline"),
            "accept_url": reverse("election_accept", args=(org, circle, thread)),
            "decline_url": reverse("election_decline", args=(org, circle, thread))}


def nominations_panel(request, org, circle, thread):
    """What a reader sees of an election in its Topic: the candidates, and the forms they may use now. While
    nominations are open these are to stand, nominate, second, accept or decline; a nominee who accepted may withdraw
    until the vote ends; afterwards the ballot takes their place. None where the Topic holds no election, or it cannot
    be read."""
    try:
        election = election_pages.nominations(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                              thread_uuid=thread)
    except (discussion.DiscussionUnavailable, DatabaseError):
        return None
    if election is None:
        return None
    plan, reader, open_ = election["plan"], election["reader"], nominating(election)
    rows = []
    for row in election["rows"]:
        state = _state(row)
        own = row["person"] == reader
        entry = {"name": row["name"], "statement": row["statement"], "state": state, "own": own,
                 "stood": row["stood"], "nominated_by": row["nominated_by"], "at": row["effective_at"]}
        entry.update(second_facts(request, org, circle, thread, election, row))
        if leaves_alone(row) and election["phase"] in LIVE:
            entry.update(shared=row["shared"], half_left=row["half_left"], withdraw_closed=row.get("withdraw_closed"))
            if own and not row.get("withdraw_closed"):
                entry.update(command=_answer_form(request, org, circle, thread, row, "withdraw"),
                             withdraw_url=reverse("election_decline", args=(org, circle, thread)))
        elif own and state in ("waiting", "unfinished") and open_:
            entry.update(answer_forms(request, org, circle, thread, row))
        elif own and state == "accepted" and election["phase"] in LIVE and not row.get("withdraw_closed"):
            entry.update(command=_answer_form(request, org, circle, thread, row, "withdraw"),
                         withdraw_url=reverse("election_decline", args=(org, circle, thread)))
        rows.append(entry)
    notice = election.get("voting_from")
    panel = {"rows": rows, "open": open_, "deadline": election["deadline"], "refused": plan.get("reason"),
             "voting_from": notice if notice and (not election["deadline"] or notice > election["deadline"]) else None,
             "waiting_to_vote": not open_ and election["phase"] == "PREPARATION",
             "second": bool(plan.get("second")),
             "not_seconded": NOT_SECONDED if any(row.get("second") == "missing" for row in rows) else "",
             "office": plan.get("place", "").replace("_", " ").title(), "waiting_own": any(
                 row["own"] and row["state"] == "waiting" for row in rows)}
    if open_ and "code" not in plan:
        taken = still_named(election["rows"])
        route = plan.get("nomination")
        others = route == "A" or election["holds_office"]
        choices = [(str(person["person"]), "Myself · " + person["name"] if person["person"] == reader else person["name"])
                   for person in election["people"]
                   if person["person"] not in taken and ((person["person"] == reader and route in ("A", "C"))
                                                         or (person["person"] != reader and others))]
        choices.sort(key=lambda choice: not choice[1].startswith("Myself · "))
        if choices:
            panel.update(choices=choices, command=forms.issue_form(request, "nominate", org, circle, thread=thread),
                         nominate_url=reverse("election_nominate", args=(org, circle, thread)),
                         heading="Stand, or nominate a trustee" if others and any(
                             choice[1].startswith("Myself · ") for choice in choices)
                         else "Nominate a trustee" if others else "Stand for this office")
    if not open_:
        _ballot_panel(request, org, circle, thread, election, panel)
    return panel


def result_page(request, org, circle, thread, result):
    """The election words for main's result page: who was elected, or why nobody was. None if they cannot be read."""
    panel = nominations_panel(request, org, circle, thread)
    words = (panel or {}).get("result")
    return words if words and str(words.get("post")) == str(result) else None


NOBODY = "Nobody is elected. The office stays vacant, and the election can be called again."
RESULTS = {
    "NOT_QUALIFIED_TIE": "The vote was tied. " + NOBODY,
    "NOT_QUALIFIED_VOTE": "No candidate reached the share of votes the rule requires. " + NOBODY,
    "NO_DECISION_FEWER_THAN_THREE": "Fewer than three people could vote. " + NOBODY,
    "NO_DECISION_SLATE_CHANGED": "A candidate withdrew during voting. " + NOBODY,
    "NO_DECISION_BOARD_BELOW_SMALLEST": "When this vote closed, the Board had fewer trustees than it needs to "
                                        "vote. So the vote is not counted. " + NOBODY,
}
SECRET = "The result shows totals only. Nobody can see how you voted, and a vote cannot be changed."


def _votes(number):
    return f"{number} vote{'' if number == 1 else 's'}"


def result_words(count, names, office):
    """The outcome of an election in plain words, with its totals and whether it was valid."""
    kind, totals = count.get("kind"), count.get("totals") or {}
    if kind == "NO_DECISION_SLATE_CHANGED":
        return {"valid": False, "lead": "Nobody is elected.", "outcome": RESULTS[kind].replace("Nobody is elected. ", ""),
                "totals": [], "took_part": None}
    lines = [f"{names.get(person, 'A candidate')}: {_votes(number)}" for person, number in totals.items()
             if person not in ("ABSTAIN", "QUALIFIED", "NOT_QUALIFIED")]
    lines += [f"{label}: {_votes(totals[key])}" for key, label in (("QUALIFIED", "For"), ("NOT_QUALIFIED", "Against"),
                                                                   ("ABSTAIN", "Abstained")) if key in totals]
    took_part = f"{count.get('participated', 0)} of {count.get('eligible', 0)} who could vote took part."
    if kind == "QUALIFIED":
        return {"valid": True, "outcome": f"{names.get(count.get('winner'), 'The candidate')} is elected {office}.",
                "totals": lines, "took_part": took_part}
    if kind == "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION":
        needed = count.get("required")
        return {"valid": False, "lead": "This election is not valid.",
                "outcome": took_part + (f" At least {needed} were needed. " if needed else " ") + NOBODY,
                "totals": [], "took_part": None}
    reason = empty_election(count)
    if reason:
        return {"valid": False, "lead": "Nobody is elected.",
                "outcome": reason + " The office stays vacant, and the election can be called again.",
                "totals": lines, "took_part": took_part}
    if kind == "NO_DECISION_BOARD_BELOW_SMALLEST":
        seated, smallest = count.get("board_seated"), count.get("board_smallest")
        why = (f"When this vote closed, the Board had {seated} trustee{'' if seated == 1 else 's'}. It needs "
               f"at least {smallest}. So the vote is not counted. " + NOBODY) if smallest else RESULTS[kind]
        return {"valid": False, "lead": "This election is not valid.", "outcome": why, "totals": [], "took_part": None}
    return {"valid": False, "lead": "Nobody is elected.",
            "outcome": RESULTS.get(kind, NOBODY).replace("Nobody is elected. ", ""), "totals": lines, "took_part": took_part}


def _ballot_panel(request, org, circle, thread, election, panel):
    try:
        ballot = election_pages.ballot(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    except (discussion.DiscussionUnavailable, DatabaseError):
        return
    if not ballot:
        return
    names = {str(row["person"]): row["name"] for row in election["rows"]}
    office = panel["office"]
    result = ballot.get("result")
    if result:
        panel["result"] = result_words(result["count"], names, office)
        panel["result"]["post"] = result.get("post_uuid")
        effect = ballot.get("effect")
        if effect and panel["result"]["valid"]:
            panel["result"].update(term_start=effect.get("term_start"), term_end=effect.get("term_end"))
        if election.get("role"):
            panel["result"]["office_url"] = reverse("office_page", args=(org, election["role"]))
        return
    slate = ballot.get("slate") or []
    if ballot.get("phase") != "VOTING" or not slate:
        return
    # A ballot is counted by the rules it opened with, so those are shown as they are.
    counting = ballot.get("rule") or will_count(election.get("settings") or {}, election["plan"].get("counting"))
    panel["voting"] = {"voted": ballot.get("own_receipt") is not None, "secret": SECRET,
                       "facts": counting_facts(counting) if counting else [],
                       "count": f"{ballot.get('participated', 0)} of {ballot.get('eligible', 0)} have voted."}
    if ballot.get("may_vote"):
        if len(slate) > 1:
            options = [(str(entry["person"]), names.get(str(entry["person"]), "A candidate")) for entry in slate]
        else:
            only = names.get(str(slate[0]["person"]), "the candidate")
            options = [("QUALIFIED", f"For {only}"), ("NOT_QUALIFIED", f"Against {only}")]
        if ballot.get("abstention"):
            options.append(("ABSTAIN", "Abstain"))
        panel["voting"].update(
            options=options, legend=f"Your choice for {office}",
            url=reverse("election_vote", args=(org, circle, thread)),
            command=forms.issue_form(request, "election-vote", org, circle, thread=thread, ballot=ballot["ballot"],
                                     confirmation={"choices": [value for value, _ in options]}))


def _office_services():
    from src.intevia.services import organism_office_consent_service as consent
    from src.intevia.services import organism_role_service as roles
    from src.intevia.services.clock import database_now
    from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
    from src.intevia.services.organism_authority import S015Authority

    authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
    return roles, consent, authority, database_now


def _stamp(request, key, step, clock):
    at = clock()
    return dict(credential=request.user, occurred_at=at, effective_at=at,
                request_reference=f"election:{key}:{step}", idempotency_key=f"{key}:{step}")


def _office_answer(request, key, assignment, action, check, finish):
    # Intake must run at top level. The base service calls _execute inside authority_atomic.
    # Check before the office trigger can settle anything, then finish before that same commit.
    from core import models

    _, consent, authority, clock = _office_services()

    class NominationAnswer(consent.OfficeAppointmentConsentService):
        def _execute(self, command, *, bound):
            """Check the nomination, run the office answer, then record the election's own step."""
            check()
            result = super()._execute(command, bound=bound)
            finish()
            return result

    proposal = models.ContextualRoleAssignmentStateEvent.objects.get(assignment__assignment_uuid=assignment, sequence=1)
    NominationAnswer(authority=authority, clock=clock).record_office_consent(
        consent.RecordOfficeConsentCommand(**_attempt(request, key, action, clock), assignment_uuid=assignment,
                                           proposal_event_uuid=proposal.event_uuid, action=action))


def _attempt(request, key, step, clock):
    """Stamp one new office attempt, with a fresh idempotency key each time."""
    # Intake keeps its binding even on rollback. Each new clock reading is a new office attempt.
    # The election keeps the original form key and checks the exact nomination under lock.
    return _stamp(request, key, step, clock) | {"idempotency_key": str(uuid4())}


def _chosen(request, election):
    person = forms._one(request.POST, "person")
    chosen = next((row for row in election["people"] if str(row["person"]) == person), None)
    if chosen is None:
        raise discussion.DiscussionRefused(code="form")
    return chosen


def _proposal(request, key, election, chosen, finish):
    # Never borrow a proposal. A failed or superseded election step rolls this one back.
    roles, _, authority, clock = _office_services()
    from src.intevia.services.organism_authority import S015AuthorityError

    class NominationProposal(roles.OrganismRoleService):
        def _execute_propose(self, command, *, bound):
            """Make the office proposal, then record consent against the assignment it made."""
            result = super()._execute_propose(command, bound=bound)
            finish(result.assignment_uuid)
            return result

    try:
        NominationProposal(authority=authority, clock=clock).propose_assignment(
            roles.ProposeAssignmentCommand(**_attempt(request, key, "PROPOSE", clock),
                                           membership_uuid=chosen["membership_uuid"],
                                           role_definition_uuid=election["role"],
                                           effective_until_state="NOT_ESTABLISHED", effective_until=None))
    except (S015AuthorityError, roles.S015AssignmentCommandError) as refused:
        log.warning("An office proposal was refused. %s", type(refused).__name__)
        raise CannotPropose(NOT_PROPOSED) from refused


class CannotPropose(discussion.DiscussionRefused):
    """Main refused the office's proposal for this reader. The sentence says who can make it."""

    def __init__(self, words):
        super().__init__(code="form")
        self.words = words

    def __str__(self):
        return self.words


class MovedOn(CannotPropose):
    """Refuses a nominee's press on a page that no longer matches the record: the answer there is another, or the
    button is not one that the page offered. It carries the sentence to show, and the press writes nothing."""
    # The nominee's answer on the record is not the one their page was drawn with. Nothing is written (finding 73).
    pass


# Main asks two separate questions, and a reader may pass one and not the other (direction 183).
ONLY_BOARD_CALLS = "Only a trustee can open nominations for this office."
LEDES = {"A": "Any trustee can nominate a trustee, themselves included.",
         "B": "The Board's Coordinator nominates a trustee.",
         "C": "Any trustee can put their own name forward, and the Board's Coordinator can nominate somebody else."}
ONLY_BOARD_NOMINATES = "Only the Board's Coordinator can nominate somebody else."
NOT_PROPOSED = ("INTEVIA did not record a name for this office. Nothing was changed. Open the page and press again. "
                "If it happens again, ask an Organisation Coordinator.")


def call_proposal(credential, org, code):
    """The election this office's call would cite, as main's call builds it, or None where there is no one rule."""
    rules = election_pages.office_rules(credential=credential, organism_uuid=org, code=code)
    if len(rules) != 1:
        return None
    record = election_pages.open_vacancy(credential=credential, organism_uuid=org, code=code)
    return elections.attachment(
        organism_uuid=org, binding_uuid=rules[0]["binding_uuid"], version_id=rules[0]["version_id"],
        provision=rules[0]["provision"], place=code, vacancy_uuid=record["ending"] if record else None)


def who_may(credential, org, circle, proposal=None):
    """What this reader may do about an election for an office, asked of the database's own rules as the page is
    drawn. Nothing is written.

    ``calls``: they hold the Coordinator office of the body that runs the election, as ``elect_admin_office`` says.
    Without a ``proposal`` to ask about, it is whether they act for the Board (``disc_office``). ``opens``: they may
    open the election: as ``calls``, or as any trustee of a Board that runs it itself (``cmt_admin``, rulings VT1 and
    VU1). ``proposes``: they are an Organisation Coordinator. ``board_coordinators`` and ``organisation_coordinators``
    name the active members for whom ``calls`` and ``proposes`` are true."""
    import json
    now = "public.intevia_clock_statement()"
    cited = json.dumps(proposal, default=str) if proposal else None
    office = (f"CASE WHEN %s::jsonb IS NOT NULL AND b.board_uuid IS NOT NULL THEN "
              f"public.elect_admin_office(lo.id, b.board_uuid, %s::jsonb, i.id, {now}) "
              f"ELSE public.disc_office(lo.id, c.id, i.id, {now}) END IS NOT NULL")
    rows = discussion._rows(f"""
        SELECT {office} AS calls,
               public.circle_lo_office(lo.id, i.id, {now}, {now}) IS NOT NULL AS proposes, lo.id AS owner, c.id AS board
          FROM public.core_livingorganism lo JOIN public.core_circle c ON c.parent_organism_id=lo.id
          LEFT JOIN public.core_discboard b ON b.organism_id=lo.id AND b.circle_id=c.id
          JOIN public.core_identity i ON i.credential_id=%s
         WHERE lo.organism_id=%s AND c.circle_uuid=%s""", [cited, cited, credential.pk, org, circle])
    if not rows:
        raise discussion.DiscussionUnavailable()
    found = rows[0]
    from src.intevia.services.person_names import shown_name_sql
    people = discussion._rows(f"""
        SELECT {shown_name_sql("i.id")} AS name, {office} AS calls,
               public.circle_lo_office(lo.id, i.id, {now}, {now}) IS NOT NULL AS proposes
          FROM public.core_organismmembership m JOIN public.core_identity i ON i.id=m.identity_id
          JOIN public.core_livingorganism lo ON lo.id=m.living_organism_id
          JOIN public.core_circle c ON c.id=%s
          LEFT JOIN public.core_discboard b ON b.organism_id=lo.id AND b.circle_id=c.id
         WHERE m.living_organism_id=%s AND m.state='ACTIVE' ORDER BY 1""",
        [cited, cited, found["board"], found["owner"]])
    opens = found["calls"]
    if cited and not opens:
        # Any trustee may open an election on their own Board (migration 0254). Main's own rule, asked for the one
        # act of opening. Where main refuses to answer, the Coordinator's answer above stands.
        try:
            with transaction.atomic():
                opens = discussion._rows(f"""
                    SELECT public.cmt_admin(lo.id, b.board_uuid, %s::jsonb, i.id, {now}, NULL, 'INITIATE') IS NOT NULL AS opens
                      FROM public.core_livingorganism lo JOIN public.core_circle c ON c.parent_organism_id=lo.id
                      JOIN public.core_discboard b ON b.organism_id=lo.id AND b.circle_id=c.id
                      JOIN public.core_identity i ON i.credential_id=%s
                     WHERE lo.organism_id=%s AND c.circle_uuid=%s""", [cited, credential.pk, org, circle])[0]["opens"]
        except (DatabaseError, IndexError):
            opens = False
    return {"calls": found["calls"], "opens": opens, "proposes": found["proposes"],
            "board_coordinators": [row["name"] for row in people if row["calls"]],
            "organisation_coordinators": [row["name"] for row in people if row["proposes"]]}


NO_CHAIR = "BOARDS_COORDINATOR_NO_CHAIR"


def _acting(org, circle):
    """Who acts for an open Board now, as main's one rule says (board_leader, migration 0259): what they act as, and their
    names. ("", []) where nobody can. None for a Circle that is not an open Board."""
    from src.intevia.services.person_names import shown_name_sql
    now = "public.intevia_clock_statement()"
    if not discussion._rows(f"""
            SELECT 1 FROM public.core_circle c JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
             WHERE lo.organism_id=%s AND c.circle_uuid=%s AND c.kind='GOVERNANCE'
               AND public.circle_effective_state(c.id, {now}, {now})='ACTIVE'
               AND public.s015_fold_effective_state('core_livingorganism', lo.id, {now}, {now})='ACTIVE'""", [org, circle]):
        return None
    rows = discussion._rows(f"""
        SELECT {shown_name_sql("i.id")} AS name, public.disc_office(lo.id, c.id, i.id, {now})->>'as' AS standing
          FROM public.core_livingorganism lo JOIN public.core_circle c ON c.parent_organism_id=lo.id
          JOIN public.core_organismmembership m ON m.living_organism_id=lo.id AND m.state='ACTIVE'
          JOIN public.core_identity i ON i.id=m.identity_id
         WHERE lo.organism_id=%s AND c.circle_uuid=%s
           AND m.id IN (SELECT p.membership_id FROM public.core_circleparticipation p WHERE p.circle_id=c.id)
           AND public.disc_office(lo.id, c.id, i.id, {now}) IS NOT NULL ORDER BY 1""", [org, circle])
    return (rows[0]["standing"], [row["name"] for row in rows]) if rows else ("", [])


NOBODY_ACTS = ("The Board has no Chair. No Organisation Coordinator is a trustee who can act for it, and nobody on the Board holds "
               "the office of the Board's Coordinator. Electing a Chair is the way on.")


def _way_to_a_chair(credential, org):
    """The page where the Board gets a Chair: the nominations, once the office and its election rule are recorded, else the
    Board's offices, which say what is still missing."""
    from core import election_rule
    offices = {row["code"]: row["role_uuid"] for row in election_rule.offices(org)}
    if "CHAIR" in offices:
        rules = election_pages.office_rules(credential=credential, organism_uuid=org, code="CHAIR")
        if len(rules) == 1 and rules[0]["rule"].get("body") == "GOVERNANCE":
            return {"url": reverse("election_nominate", args=(org, offices["CHAIR"])), "label": "Nominate for Chair"}
    return {"url": reverse("board_offices", args=(org,)), "label": "Your Board's offices"}


def _why_nobody(credential, org, circle):
    """Why nobody acts for an open Board now, and the way on: ``sentence``, ``way``, and whether the Chair's office is ``held``.
    An office that somebody holds passes to nobody in silence (direction 325, findings 47 and 48)."""
    from core import election_rule
    from src.intevia.services.person_names import shown_name_sql
    chairs = discussion._rows(f"""
        SELECT {shown_name_sql("i.id")} AS name, held.on_board, i.access_state='active' AND u.is_active AS account
          FROM public.core_livingorganism lo JOIN public.core_circle c ON c.parent_organism_id=lo.id
          CROSS JOIN LATERAL public.board_chairs(lo.id, c.id, public.intevia_clock_statement()) held
          JOIN public.core_identity i ON i.id=held.person LEFT JOIN public.auth_user u ON u.id=i.credential_id
         WHERE lo.organism_id=%s AND c.circle_uuid=%s ORDER BY 1""", [org, circle])
    if not chairs:
        return {"sentence": NOBODY_ACTS, "way": _way_to_a_chair(credential, org), "held": False}
    office = next((row["role_uuid"] for row in election_rule.offices(org) if row["code"] == "CHAIR"), None)
    record = ({"url": reverse("office_page", args=(org, office)), "label": "The office of Chair"} if office else
              {"url": reverse("board_offices", args=(org,)), "label": "Your Board's offices"})
    who = _and([row["name"] for row in chairs])
    if len(chairs) > 1:
        both = len(chairs) == 2
        return {"way": record, "held": True, "sentence":
                f"{who} {'both' if both else 'all'} hold the office of Chair now. A Board has one Chair, so {'neither' if both else 'none'} "
                f"of them can act for the Board, and nobody stands in. It is put right when one Chair who can act remains, or when nobody holds the office."}
    away, closed = not chairs[0]["on_board"], not chairs[0]["account"]
    why = " and ".join(["they are not on the Board"] * away + ["their account cannot be used"] * closed)
    again = " and ".join(["they take a seat on the Board"] * away + ["their account can be used"] * closed)
    return {"held": True, "sentence":
            f"{who} is the Board's Chair and cannot act for it now, because {why}. The office is still theirs, so nobody stands in. "
            f"They can act again once {again}. If their appointment ends, the Board can elect another Chair.",
            "way": {"url": reverse("circle_page", args=(org, circle)) + "#trustees", "label": "The Board's seats"} if away else record}


def chairs_part(credential, org, circle):
    """Who does the Chair's part on this Board now (ruling XC3), for a page or a refusal. ``who`` is fit for a
    sentence, and "" where nobody can. ``sentence`` says why somebody other than a Chair acts, or why nobody can, and
    is "" where the Chair acts. ``way`` is a link that helps where nobody can act. ``held`` says whether anybody holds
    the Chair's office. None for a Circle that is not an open Board, and where it could not be read."""
    try:
        with transaction.atomic():
            found = _acting(org, circle)
            if found is None:
                return None
            standing, names = found
            if not names:
                return {"who": ""} | _why_nobody(credential, org, circle)
            if standing == "CHAIR":
                return {"who": "the Board Chair", "sentence": "", "way": None, "held": True}
            who = _and(names)
            return {"who": _names(names), "way": None, "held": False,
                    "sentence": f"Until the Board has a Chair, {who} {'does' if len(names) == 1 else 'do'} the Chair's part."}
    except Exception as error:  # Every page and refusal stands without this sentence.
        log.warning("Who acts for the Board could not be read. %s", type(error).__name__)
        return None


def boards_coordinator(credential, org, circle):
    """The ``line`` on the Board's page that names who acts as its Coordinator now and why (rulings XC3 and AAD1), and
    a ``way`` on where nobody can act. Where a Chair or a stand-in acts and somebody else holds the Board's own
    Coordinator office, the line names that person too and says that the office has not been ended. None for a Circle
    that is not an open Board. A failed read is raised to the caller."""
    from src.intevia.services.person_names import shown_name_sql
    now = "public.intevia_clock_statement()"
    found = _acting(org, circle)
    if found is None:
        return None
    standing, names = found
    one = len(names) == 1
    if not names:
        nobody = _why_nobody(credential, org, circle)
        return {"line": nobody["sentence"], "way": nobody["way"]}
    who = _and(names)
    if standing == "CHAIR":
        acts, why = f"The Board's Coordinator is {who}, its Chair.", "While the Board has a Chair, the Chair acts."
    elif standing == NO_CHAIR:
        acts = (f"{who} {'holds' if one else 'hold'} the office of the Board's Coordinator, and {'acts' if one else 'act'} for the Board "
                "until it has a Chair. No Organisation Coordinator is a trustee who can act for it.")
        return {"line": acts, "way": None}
    else:
        acts = (f"{who}, {'an Organisation Coordinator' if one else 'the Organisation Coordinators'}, "
                f"{'stands' if one else 'stand'} in as the Board's Coordinator until the Board has a Chair.")
        why = f"Until the Board has a Chair, {'an' if one else 'each'} Organisation Coordinator who is a trustee acts."
    seated = [row["name"] for row in discussion._rows(f"""
        SELECT {shown_name_sql("i.id")} AS name FROM public.core_circle c
          CROSS JOIN LATERAL public.circle_holders(c.id, {now}, {now}) h JOIN public.core_identity i ON i.id=h.person
         WHERE c.circle_uuid=%s AND public.disc_office(c.parent_organism_id, c.id, i.id, {now}) IS NULL ORDER BY 1""", [circle])]
    if seated:
        acts = (f"{acts} {_and(seated)} {'holds' if len(seated) == 1 else 'hold'} the office of the Board's Coordinator on the record, "
                f"and it has not been ended. {why}")
    return {"line": acts, "way": None}


def _and(names):
    return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1]


def _names(names):
    return ", ".join(names[:-1]) + (" or " if len(names) > 1 else "") + names[-1] if names else ""


def cannot(may, *, called):
    """The sentence for a reader who cannot open nominations, in a list, or an empty list. It is empty too when the
    election is already ``called``. Who may nominate whom is not judged here."""
    lines = []
    if not called and not may["opens"]:
        lines.append(ONLY_BOARD_CALLS)
    return lines


NOT_YET = "You are nominated already. You are a candidate only once you accept. Press Accept nomination."


def _in_time(election):
    # Use the election deadline, including while its phase has yet to catch up.
    if not nominating(election):
        raise cq.CQRefused("ELECT_SLATE_LOCKED")


def _nominate(request, scope, key, election, before, opened=True):
    # The election and a self-proposal commit together, including a first call.
    chosen = _chosen(request, election)
    own = chosen["person"] == election["reader"]
    done = "You are a candidate." if own else f"{chosen['name']} is nominated, and is a candidate once they accept."
    statement = forms._one(request.POST, "statement", "").strip()
    there = next((row for row in election["rows"] if row["person"] == chosen["person"] and not row["withdrawn"]), None)
    if there:
        if statement and statement != (there.get("statement") or "").strip():
            raise MovedOn("This person is already on the list. Your new words were not saved. Nothing was changed.")
        # A second press, or a second trustee choosing the same person: the nomination is there. Nothing is made twice.
        if _state(there) == "accepted":
            return "You are a candidate already." if own else f"{chosen['name']} is a candidate already."
        return NOT_YET if own else f"{chosen['name']} is nominated already. They are a candidate once they accept."
    if opened:
        _in_time(election)
    # A person's own name carries their own proposal for the office. A nomination of another carries the person
    # alone: the nominee's own acceptance makes the office's record (migration 0255).
    def act(assignment=None):
        before()
        nomination = elections.nominate(**scope, request_uuid=key, person_uuid=chosen["person"], assignment_uuid=assignment,
                                         statement=statement)
        # A repeated request can return its original act even after the nominee has declined.
        # Confirm this nomination, not a later nomination of the same person.
        current = election_pages.nominations(**scope)
        saved = next((row for row in current["rows"] if str(row["nomination"]) == str(nomination)), None)
        if (not saved or saved["person"] != chosen["person"] or saved["withdrawn"]
                or (assignment and saved["assignment"] != assignment)
                or (statement and statement != (saved.get("statement") or "").strip())):
            raise MovedOn(MOVED.format(why=NOT_UP_TO_DATE))

    if own and election["plan"].get("type") == "OFFICE":
        _proposal(request, key, election, chosen, act)
    else:
        _alone(act)
    return done


def _still_open(scope, election):
    """For a press on the Topic's own form, asked in the transaction that writes: the Topic names its election, so
    this very election must still be the one open for its office, under the organisation's lock."""
    def check():
        """Refuse if this Topic is no longer the open election for its place."""
        called, _ = election_pages.one_at_a_time(credential=scope["credential"], organism_uuid=scope["organism_uuid"],
                                                 code=election["plan"]["place"])
        if not called or str(called["thread_uuid"]) != str(scope["thread_uuid"]):
            raise cq.CQRefused("ELECT_SLATE_LOCKED")
    return check


def _alone(act):
    """An election act with no office step before it: one transaction, as it always was."""
    with transaction.atomic():
        return act()


ACCEPTED = "You accepted the nomination. You are a candidate."
DECLINED = "You declined the nomination."
LEFT = "You are no longer a candidate."
LEFT_AND_ENDED = "You are no longer a candidate. The vote has ended without a result."
MOVED = "Nothing was changed, because {why}."
NOT_UP_TO_DATE = "the page you pressed was not up to date"
SINCE = {"accepted": "you had already accepted this nomination when you pressed",
         "left": "you had already withdrawn your name when you pressed",
         "declined": "you had already declined this nomination when you pressed"}


def _own_row(election, nomination):
    return next((row for row in (election or {"rows": ()})["rows"] if str(row["nomination"]) == str(nomination)
                 and row["person"] == election["reader"]), None)


def _moved(row):
    state = _state(row)
    if state == "withdrawn":
        state = "left" if row["stood"] or row["accepted"] or row.get("withdrew_consent") else "declined"
    return MovedOn(MOVED.format(why=SINCE.get(state, NOT_UP_TO_DATE)))


def _left(row):
    # What a nominee whose withdrawal is on the record is told: at the press that made it, and at every press after.
    if not (row["stood"] or row["accepted"] or row.get("withdrew_consent")):
        return DECLINED
    return LEFT_AND_ENDED if row["ended_vote"] else LEFT


def _answer(request, scope, key, election, token, accept, *, before_consent=None):
    held = token.get("confirmation") or {}
    row = _own_row(election, held.get("nomination"))
    if row is None:
        raise discussion.DiscussionRefused(code="form")
    nomination, drawn, state = row["nomination"], held.get("answer"), _state(row)
    buttons = held.get("buttons") or ()
    button = "accept" if accept else "withdraw" if "withdraw" in buttons else "decline"
    alone_only = leaves_alone(row)
    allowed = {"waiting": ("accept", "decline"), "accepted": ("withdraw",), "unfinished": ("accept", "withdraw")}
    if button not in buttons or button not in (("withdraw",) if alone_only else allowed.get(drawn, ())):
        raise MovedOn(MOVED.format(why=NOT_UP_TO_DATE))
    if accept and state == "accepted":
        return ACCEPTED
    if row.get("half_left") and button == "withdraw":
        # A signed Withdraw for this nomination can finish it even if the office has acted since.
        # The locked check still requires the same assignment and an outstanding election step.
        drawn = state
    elif state == "withdrawn" and (button == "withdraw" or button == "decline" and not row["accepted"]):
        return _left(row)
    if state != drawn:
        raise _moved(row)

    left = []

    def check():
        """Lock the organisation and refuse if the nomination moved, or its time closed, since the page was drawn."""
        discussion._actor(scope["credential"])
        discussion._lock_registered_organism("default", scope["organism_uuid"])
        current = election_pages.nominations(**scope)
        actual = _own_row(current, nomination)
        if not actual or leaves_alone(actual) != alone_only:
            raise MovedOn(MOVED.format(why=NOT_UP_TO_DATE))
        if _state(actual) != drawn:
            raise _moved(actual)
        if actual["assignment"] != row["assignment"]:
            raise MovedOn(MOVED.format(why=NOT_UP_TO_DATE))
        if accept or drawn == "unfinished":
            _in_time(current)
            if accept and before_consent is not None:
                before_consent()
        elif current["phase"] not in LIVE or actual.get("withdraw_closed"):
            raise cq.CQRefused("ELECT_SLATE_LOCKED")

    def finish():
        """Record the election's step: consent, or withdrawal where the office step has not already ended the vote."""
        if accept:
            elections.consent(**scope, request_uuid=key, nomination_uuid=nomination)
        else:
            # The office trigger may already have settled this very ballot.
            actual = _own_row(election_pages.nominations(**scope), nomination)
            if actual is None:
                raise MovedOn(MOVED.format(why=NOT_UP_TO_DATE))
            if not actual["ended_vote"]:
                elections.withdraw(**scope, request_uuid=key, nomination_uuid=nomination)
            # Read before the commit: a read that fails after it would say that nothing was changed.
            left.append(_own_row(election_pages.nominations(**scope), nomination))

    def alone():
        """Answer where no office step is needed: check, then record the election's step."""
        check()
        finish()

    if accept and election.get("role") and not row["assignment"] and not row["stood"]:
        _in_time(election)
        me = next((p for p in election["people"] if p["person"] == election["reader"]), None)
        if me is None:
            raise discussion.DiscussionRefused(code="form")

        def accept_proposal(assignment):
            """Check, then consent to the nomination against the office assignment just proposed."""
            check()
            elections.consent(**scope, request_uuid=key, nomination_uuid=nomination, assignment_uuid=assignment)

        _proposal(request, key, election, me, accept_proposal)
    elif row["assignment"] and not alone_only and not (accept and drawn == "unfinished"):
        action = "CONSENT" if accept else "WITHDRAW" if button == "withdraw" else "DECLINE"
        _office_answer(request, key, row["assignment"], action, check, finish)
    else:
        _alone(alone)
    return ACCEPTED if accept else _left(left[-1])


def _second(scope, key, election, token):
    wanted = (token.get("confirmation") or {}).get("nomination")
    row = next((row for row in election["rows"] if str(row["nomination"]) == wanted and not row["withdrawn"]), None)
    if row is None:
        raise discussion.DiscussionRefused(code="form")
    _alone(lambda: elections.second(**scope, request_uuid=key, nomination_uuid=row["nomination"]))
    return f"You seconded the nomination of {row['name']}."


def _vote(request, scope, key, token):
    choice = forms._one(request.POST, "choice", "")
    if choice not in (token.get("confirmation") or {}).get("choices", ()) or not token.get("ballot"):
        raise discussion.DiscussionRefused(code="form")
    _alone(lambda: cq.answer(**scope, request_uuid=key, ballot_uuid=UUID(token["ballot"]),
                             choice=choice if choice in cq.BALLOT_OPTIONS else UUID(choice)))
    return "Your vote is recorded."


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def nomination(request, org, circle, thread, action):
    """Stand or nominate, accept, decline or withdraw, second, or vote, then return to the election's Topic."""
    from django.contrib import messages

    if is_prefetch(request) or any("prerender" in request.headers.get(key, "").lower() for key in ("Purpose", "Sec-Purpose")):
        return forms.refusal(request, "preview")
    topic = reverse("discussion_topic", args=(org, circle, thread)) + "#vote"
    nomination_words = ""
    try:
        token = forms._envelope(request, forms._one(request.POST, "command"),
                                {"nominate": "nominate", "vote": "election-vote"}.get(action, "nomination"),
                                org, circle, thread)
        election = election_pages.nominations(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                              thread_uuid=thread)
        if election is None or "code" in election["plan"]:
            raise discussion.DiscussionUnavailable()
        key = UUID(token["request"])
        scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
        if action == "nominate":
            nomination_words = forms._one(request.POST, "statement", "")
        try:
            # Office intake stays top level. Its business transaction includes the election act.
            done = (_nominate(request, scope, key, election, _still_open(scope, election)) if action == "nominate"
                    else _vote(request, scope, key, token) if action == "vote"
                    else _second(scope, key, election, token) if action == "second"
                    else _answer(request, scope, key, election, token, action == "accept"))
        except IntegrityError as error:
            cq.translate_refusal(error)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return forms._unavailable(request, org, refused_submission=True)
    except discussion.DiscussionRefused as refused:
        if refused.code == "DISC_UNAVAILABLE":
            return forms._unavailable(request, org, refused_submission=True)
        if nomination_words.strip() and isinstance(refused, (cq.CQRefused, MovedOn)):
            return render(request, "core/election_nomination_refused.html", {
                "why": str(refused), "statement": nomination_words, "topic_url": topic,
            }, status=409)
        messages.error(request, str(refused) if isinstance(refused, (cq.CQRefused, CannotPropose)) else forms.REASONS.get(
            refused.code, (409, NOT_RECORDED))[1])
    except Exception as error:  # The office services refuse by their own classes. Say so plainly and name none.
        # A fault in our own code is logged with its traceback. A refusal by another service is named by its kind.
        ours = isinstance(error, (AssertionError, AttributeError, ImportError, LookupError, NameError, TypeError))
        log.warning("An election nomination was not recorded (%s).", type(error).__name__, exc_info=ours)
        messages.error(request, NOT_RECORDED)
    else:
        messages.success(request, done)
    response = HttpResponseRedirect(topic)
    response.status_code = 303
    return response
