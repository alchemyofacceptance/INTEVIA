"""The pages of an election for a Board office: its vacancy on the office page, and the call."""

import logging
from datetime import datetime
from uuid import UUID, uuid5

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse
from django.views.decorators.http import require_http_methods

from core import discussion_forms as forms
from core.cache import personal_response
from core.ui_views import is_prefetch
from src.intevia.services import cq, discussion, discussion_posts, election_pages, elections, member_navigation
from src.intevia.services.care_assistance import SettingRefused

log = logging.getLogger(__name__)

SILENT = "Your constitution has no rule INTEVIA can read for filling this office."
SEVERAL = "More than one rule in your constitution names this office. The Board must settle which one applies."
VOTING_OFF = "Voting is switched off for this organisation. An election needs it switched on in the organisation's settings."
MEMBERS = "Your constitution says the members elect this office. INTEVIA cannot yet open a members' election from this page."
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
APPOINTED = "Your constitution says this vacancy is filled by appointment, by {who}. " + NO_APPOINTMENT_PAGE
COOPTED = "Your constitution says {who} fills this vacancy by co-option. " + NO_APPOINTMENT_PAGE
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
        called = election_pages.open_call(credential=credential, organism_uuid=org, code=code)
        rules = election_pages.office_rules(credential=credential, organism_uuid=org, code=code)
        fills = election_pages.vacancy_rules(credential=credential, organism_uuid=org, code=code)
    except (discussion.DiscussionUnavailable, DatabaseError):
        log.warning("The office page could not read how this vacancy is filled.")
        return None
    vacancy = {"since": record["effective_at"] if record else None}
    # The instruction recorded when the office fell vacant decides. A place never yet held has none, and
    # then a single vacancy clause that appoints is read, where no election rule names the office.
    appointed = appointment_words(record.get("instruction")) if record else None
    clause = fills[0] if not record and not rules and len(fills) == 1 else None
    if called:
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


def _context(request, org, office):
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
    if election_pages.open_call(credential=request.user, organism_uuid=org, code=code):
        raise discussion.DiscussionUnavailable()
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
        "office": facts, "office_org": org, "office_uuid": office, "board_circle": circle,
        "organisation_url": reverse("organisation_home", args=(org,)),
        "office_url": reverse("office_page", args=(org, office)),
        "title": f"Election of the {facts['label']}", "markdown": "",
    }
    if not settings.get("enabled"):
        context["refused"] = VOTING_OFF
    elif "code" in plan:
        context["refused"] = plan.get("reason") or cq.MESSAGES.get(plan["code"], discussion.UNAVAILABLE)
    else:
        context["facts"] = rule_facts(plan, settings, rule_label(rule))
    category = next((row for row in categories if row["functional_code"] == "DISCUSSION"), categories[0])
    return context, citation, category["category_uuid"]


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def call(request, org, office):
    """Show what the constitution says for this office, and call its election as a Topic with a vote."""
    posting = request.method == "POST"
    context = None
    if posting and (is_prefetch(request) or any("prerender" in request.headers.get(key, "").lower()
                                                for key in ("Purpose", "Sec-Purpose"))):
        return forms.refusal(request, "preview")
    try:
        context, citation, category = _context(request, org, office)
        circle = context["board_circle"]
        if not posting or "refused" in context:
            context["command"] = forms.issue_form(request, "election", org, circle, office=office)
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
        try:
            # One transaction holds the Topic and its election: if the call is refused, no Topic is left behind.
            with transaction.atomic():
                topic = discussion_posts.start_topic(**scope, category_uuid=category, post_uuid=UUID(token["post"]),
                                                     request_uuid=key, title=context["title"],
                                                     markdown=context["markdown"], topic_type="SUGGESTION")
                elections.call(**scope, **citation, request_uuid=uuid5(key, "election-call"),
                               version_uuid=topic["version"])
        except IntegrityError as error:
            cq.translate_refusal(error)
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
# The office's own step went in and the election's did not. The list is unchanged, and a second press finishes it.
HALF_RECORDED = ("INTEVIA could not finish recording this. The election's list is unchanged. "
                 "Press again to finish it.")
LIVE = ("PREPARATION", "CLARITY", "VOTING")


def nominating(election):
    """Whether nominations can still be made or answered: the phase, and the database's own clock."""
    return election.get("open", election["phase"] == "PREPARATION")


def _state(row):
    if row["withdrawn"]:
        return "withdrawn"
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


def answer_forms(request, org, circle, thread, row):
    """The nominee's own Accept and Decline, for the Topic and for the page where trustees are nominated."""
    return {"command": forms.issue_form(request, "nomination", org, circle, thread=thread,
                                        confirmation={"nomination": str(row["nomination"])}),
            "accept_url": reverse("election_accept", args=(org, circle, thread)),
            "decline_url": reverse("election_decline", args=(org, circle, thread))}


def nominations_panel(request, org, circle, thread):
    """The candidates of this election's Topic, and the forms this reader may use during nominations."""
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
        if own and state == "waiting" and open_:
            entry.update(answer_forms(request, org, circle, thread, row))
        elif own and state == "accepted" and election["phase"] in LIVE:
            entry.update(command=forms.issue_form(request, "nomination", org, circle, thread=thread,
                                                  confirmation={"nomination": str(row["nomination"])}),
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
        taken = {row["person"] for row in election["rows"] if _state(row) != "withdrawn"}
        route = plan.get("nomination")
        others = route == "A" or election["holds_office"]
        choices = [(str(person["person"]), "Myself · " + person["name"] if person["person"] == reader else person["name"])
                   for person in election["people"]
                   if person["person"] not in taken and ((person["person"] == reader and route in ("A", "C"))
                                                         or (person["person"] != reader and others))]
        choices.sort(key=lambda choice: not choice[1].startswith("Myself · "))
        if choices and election.get("role"):
            # Main's office command asks its own question before it records a proposal. A reader it would refuse
            # is told who can, and is shown no form (direction 183).
            try:
                may = who_may(request.user, org, circle)
            except (discussion.DiscussionUnavailable, DatabaseError):
                may = None
            if may is None or not may["proposes"]:
                # Where main's answer could not be read, no form is shown either (commission 186).
                who = _names(may["organisation_coordinators"]) if may else ""
                panel["cannot_nominate"] = (ONLY_ORGANISATION_PROPOSES + (f" Ask {who}." if who else "") if may else
                                            "INTEVIA could not read who can nominate just now. Try again.")
                choices = []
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
    "NO_DECISION_BOARD_BELOW_SMALLEST": "When this vote closed, the Board had fewer trustees than your constitution "
                                        "asks for. So the vote is not counted. " + NOBODY,
}
SECRET = "The result shows totals only. Nobody can see how you voted, and a vote cannot be changed."


def _votes(number):
    return f"{number} vote{'' if number == 1 else 's'}"


def result_words(count, names, office):
    """The outcome of an election in plain words, with its totals and whether it was valid."""
    kind, totals = count.get("kind"), count.get("totals") or {}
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
    if kind == "NO_DECISION_BOARD_BELOW_SMALLEST":
        seated, smallest = count.get("board_seated"), count.get("board_smallest")
        why = (f"When this vote closed, the Board had {seated} trustee{'' if seated == 1 else 's'}. Your constitution "
               f"asks for at least {smallest}. So the vote is not counted. " + NOBODY) if smallest else RESULTS[kind]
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


def _office_answer(request, key, assignment, action):
    """Record the nominee's own answer on the office proposal the nomination cites.

    Main's command, with its own top-level transaction: never called inside another one. An answer already on the
    proposal is not sent again, so a second press goes on from it to the election's own act.
    """
    from core import models

    roles, consent, authority, clock = _office_services()
    proposal = models.ContextualRoleAssignmentStateEvent.objects.get(assignment__assignment_uuid=assignment, sequence=1)
    if models.OfficeAppointmentConsent.objects.filter(assignment__assignment_uuid=assignment, action=action).exists():
        return
    consent.OfficeAppointmentConsentService(authority=authority, clock=clock).record_office_consent(
        consent.RecordOfficeConsentCommand(**_stamp(request, key, action, clock), assignment_uuid=assignment,
                                           proposal_event_uuid=proposal.event_uuid, action=action))


def _chosen(request, election):
    person = forms._one(request.POST, "person")
    chosen = next((row for row in election["people"] if str(row["person"]) == person), None)
    if chosen is None:
        raise discussion.DiscussionRefused(code="form")
    return chosen


def _proposal(request, key, election, chosen):
    """The office's own proposal for the person nominated. None where the election is not for an office.

    Main's proposal is a command that takes its own top-level transaction (command_intake), so it goes first and
    alone, as it does for a holder (core/office_holders.py). Where an earlier press made the proposal and the
    election's act did not follow, that proposal is found and used: it is this reader's, for this person and this
    office, nobody has answered it, and no nomination cites it. It is not sent again.
    """
    from core import models

    if election["plan"].get("type") != "OFFICE":
        return None
    cited = {row["assignment"] for row in election["rows"] if row.get("assignment")}
    waiting = models.ContextualRoleAssignmentStateEvent.objects.filter(
        sequence=1, action="PROPOSE", actor__identity_id=election["reader"],
        assignment__membership__membership_uuid=chosen["membership_uuid"],
        assignment__role_definition__role_uuid=election["role"],
    ).exclude(assignment__assignment_uuid__in=cited).select_related("assignment").order_by("-pk")
    for made in waiting:
        later = models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=made.assignment, sequence__gt=1)
        answered = models.OfficeAppointmentConsent.objects.filter(assignment=made.assignment)
        if not later.exists() and not answered.exists():
            return made.assignment.assignment_uuid
    roles, _, authority, clock = _office_services()
    from src.intevia.services.organism_authority import S015AuthorityError
    try:
        return roles.OrganismRoleService(authority=authority, clock=clock).propose_assignment(
            roles.ProposeAssignmentCommand(**_stamp(request, key, "PROPOSE", clock),
                                           membership_uuid=chosen["membership_uuid"],
                                           role_definition_uuid=election["role"],
                                           effective_until_state="NOT_ESTABLISHED", effective_until=None)).assignment_uuid
    except (S015AuthorityError, roles.S015AssignmentCommandError) as refused:
        # Main's own refusal of the proposal, said in plain words (direction 183). Nothing was recorded.
        log.warning("An office proposal was refused. %s", type(refused).__name__)
        raise CannotPropose(NOT_PROPOSED) from refused


class CannotPropose(discussion.DiscussionRefused):
    """Main refused the office's proposal for this reader. The sentence says who can make it."""

    def __init__(self, words):
        super().__init__(code="form")
        self.words = words

    def __str__(self):
        return self.words


# Main asks two separate questions, and a reader may pass one and not the other (direction 183).
ONLY_BOARD_CALLS = "Only the Board's Coordinator can open nominations for this office."
ONLY_BOARD_NOMINATES = "Only the Board's Coordinator can nominate somebody else."
ONLY_ORGANISATION_PROPOSES = "Only an Organisation Coordinator can put somebody forward for an office."
NOT_PROPOSED = ("INTEVIA did not record this nomination. Only an Organisation Coordinator can put somebody forward "
                "for an office. Nothing was changed.")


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
    """Main's own two answers for this reader, read when the page is drawn. Nothing is written.

    ``calls``: the reader holds the Coordinator office of the body that runs this election: the Board, or the
    committee the Board has passed this election to. It is main's own function, ``elect_admin_office``, which
    main's rule ``elect_actor_basis`` asks through ``cmt_admin`` before an election is called. Without a
    proposal to cite it is the Board's Coordinator office, ``disc_office``.
    ``proposes``: the reader is an Organisation Coordinator. Main's office command asks this before it records
    a proposal for an office. The two lists name who can, for a reader who cannot.
    """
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
    return {"calls": found["calls"], "proposes": found["proposes"],
            "board_coordinators": [row["name"] for row in people if row["calls"]],
            "organisation_coordinators": [row["name"] for row in people if row["proposes"]]}


def _names(names):
    return ", ".join(names[:-1]) + (" or " if len(names) > 1 else "") + names[-1] if names else ""


def cannot(may, *, called, office_election):
    """What this reader cannot do on the nomination page, each with who can. Empty where they can do all of it."""
    lines = []
    if not called and not may["calls"]:
        who = _names(may["board_coordinators"])
        lines.append(ONLY_BOARD_CALLS + (f" Ask {who}." if who else " The Board has no Coordinator now."))
    if office_election and not may["proposes"]:
        who = _names(may["organisation_coordinators"])
        lines.append(ONLY_ORGANISATION_PROPOSES + (f" Ask {who}." if who else ""))
    return lines


NOT_YET = "You are nominated already. You are a candidate only once you accept. Press Accept nomination."


class HalfRecorded(Exception):
    """The office's own step is recorded and the election's act is not. A second press goes on from the first."""


def _then(act):
    """The election's own act, in its own transaction, after the office's step. A stop here is said as it is."""
    try:
        with transaction.atomic():
            return act()
    except (discussion.DiscussionRefused, discussion.DiscussionUnavailable):
        raise
    except IntegrityError as error:
        cq.translate_refusal(error)
    except DatabaseError as error:
        raise HalfRecorded() from error


def _in_time(election):
    """The election's own dates, asked before the office's step, which is on the record once it is made."""
    if not nominating(election):
        raise cq.CQRefused("ELECT_SLATE_LOCKED")


def _nominate(request, scope, key, election):
    """The office's proposal first, by its own key, and then the election's nomination that cites it."""
    chosen = _chosen(request, election)
    own = chosen["person"] == election["reader"]
    done = "You are a candidate." if own else f"{chosen['name']} is nominated, and is a candidate once they accept."
    there = next((row for row in election["rows"] if row["person"] == chosen["person"] and not row["withdrawn"]), None)
    if there:
        # A second press, or a second trustee choosing the same person: the nomination is there. Nothing is made twice.
        if _state(there) == "accepted":
            return done if own else f"{chosen['name']} is a candidate already."
        return NOT_YET if own else done
    _in_time(election)
    assignment = _proposal(request, key, election, chosen)
    statement = forms._one(request.POST, "statement", "").strip()

    def act():
        elections.nominate(**scope, request_uuid=key, person_uuid=chosen["person"], assignment_uuid=assignment,
                           statement=statement)

    _then(act) if assignment else _alone(act)
    return done


def _alone(act):
    """An election act with no office step before it: one transaction, as it always was."""
    with transaction.atomic():
        return act()


def _answer(request, scope, key, election, token, accept):
    """The nominee's answer: on the office's proposal first, by main's own command, and then in the election."""
    wanted = (token.get("confirmation") or {}).get("nomination")
    row = next((row for row in election["rows"] if str(row["nomination"]) == wanted
                and row["person"] == election["reader"] and not row["withdrawn"]), None)
    if row is None:
        raise discussion.DiscussionRefused(code="form")
    nomination = row["nomination"]
    if accept and _state(row) == "accepted":
        return "You accepted the nomination. You are a candidate."  # A second press. Nothing is recorded twice.
    if accept:
        _in_time(election)
        office = bool(row["assignment"] and not row["stood"])
        if office:
            _office_answer(request, key, row["assignment"], "CONSENT")
        (_then if office else _alone)(lambda: elections.consent(**scope, request_uuid=key, nomination_uuid=nomination))
        return "You accepted the nomination. You are a candidate."
    if election["phase"] not in LIVE:
        raise cq.CQRefused("ELECT_SLATE_LOCKED")
    if row["assignment"]:
        # Main keeps one word for each: a person who has agreed withdraws, and one who has not declines.
        _office_answer(request, key, row["assignment"], "WITHDRAW" if _state(row) == "accepted" else "DECLINE")
    (_then if row["assignment"] else _alone)(
        lambda: elections.withdraw(**scope, request_uuid=key, nomination_uuid=nomination))
    return "You are no longer a candidate." if _state(row) == "accepted" else "You declined the nomination."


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
        try:
            # Main's office command cannot join another act's transaction (command_intake), so no transaction is
            # opened here. Where an office is involved its step goes first and alone, and the election's act
            # follows in its own transaction; a second press goes on from the office's step (direction 173).
            done = (_nominate(request, scope, key, election) if action == "nominate"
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
        messages.error(request, str(refused) if isinstance(refused, (cq.CQRefused, CannotPropose)) else forms.REASONS.get(
            refused.code, (409, NOT_RECORDED))[1])
    except HalfRecorded:
        log.warning("An election act did not follow its office step.")
        messages.error(request, HALF_RECORDED)
    except Exception as error:  # The office services refuse by their own classes. Say so plainly and name none.
        log.warning("An election nomination was not recorded (%s).", type(error).__name__)
        messages.error(request, NOT_RECORDED)
    else:
        messages.success(request, done)
    response = HttpResponseRedirect(topic)
    response.status_code = 303
    return response
