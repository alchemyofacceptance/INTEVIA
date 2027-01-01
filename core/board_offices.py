"""Your Board's offices: the Organisation Coordinator adds an office and the clause that creates it.

One page over main's one act (organism_role_definition_service.record_role_definition).
The Board elects every office added here. The office cites the clause by its number, and
the election rule for it is later filed under that same number, so one adoption is enough.
Where the constitution's approved copy names an office the Board chooses, the page shows it
with its clause and asks "Is this right?"; one press adds those the Coordinator ticks.
"""
import json
import logging
import re
from urllib.parse import urlencode
from uuid import UUID, uuid4, uuid5

from django import forms as django_forms
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import discussion_forms as forms
from core import election_rule, models
from core.cache import personal_response
from core.founding import progress
from src.intevia.services import constitution_reader as reader
from src.intevia.services import circle_requests, discussion, first_laws, member_navigation
from src.intevia.services import election_pages as election_reads
from src.intevia.services import organism_role_definition_service as definitions
from src.intevia.services.organism_authority import S015AuthorityDenied

log = logging.getLogger(__name__)

STANDARD = [("CHAIR", "Chair"), ("VICE_CHAIR", "Vice Chair"), ("TREASURER", "Treasurer"), ("SECRETARY", "Secretary")]
OWN = "OWN"
NO_DOCUMENT = ("Record your governing document first. An office is created by a clause of it, "
               "and INTEVIA has no governing document for this organisation yet.")
VOTING_ON = "Voting is on, so the Board decides by its vote whether an office is added."
THEN_ADDED = "When the vote carries, an Organisation Coordinator adds the office here. The Board then elects the person."
VOTED = "The Board voted to add the {label}, from clause {clause}."
ASK_FAILED = "The Board was not asked. The office or your constitution may have changed. Read this page again."
NOT_ADDED = "The office was not added. Nothing was changed."
FAILURE = "We could not add this office. Nothing was changed. Please try again."
FOUND_FAILURE = "We could not add these offices. Nothing was changed. Please try again."
FOUND_PART = "Added: {added}. Not added: {missing}. Add the rest from the list below."
FOUND_THERE = "These offices are on your Board's list."
NONE_TICKED = "Tick each office that is right. Then add them."
BOARD_CHOOSES = "Your constitution names a {label} in clause {part}. Your Board chooses it."
NOT_SAID = "Your constitution names a {label} in clause {part}. It does not say who chooses it."
ONLY_IF = "Tick this only if your Board chooses its {label}."
MEMBERS_ELECT = ("Your constitution names a {label} in clause {part}. Clause {where} says the members elect it. "
                 "INTEVIA holds an election by the members from version 1.1. Nothing is added for this office here.")
TERM_AT_A_MEETING = ("Clause {where} ends the term at a meeting. INTEVIA holds a term as a length of time, "
                     "so the election rule asks you for it.")
SEVERAL_RULES = "More than one election rule names this office. Open the office to read them."
MEMBERS_HOLD = "The election rule for this office says the members elect it. INTEVIA cannot hold that election from this page yet."
ANOTHER_BODY = "The election rule for this office gives the election to another body. Open the office to read it."
AT_THE_VOTE = "The Board is voting on the election rule for the {label}."
STATE_RULE = "State the election rule"
NEEDS_RULE = "Next, the Board adopts the election rule for the {label}. Then any trustee can nominate."
NEEDS_RULE_FIRST = "The {label} needs an election rule before any trustee can nominate."


def said(org):
    # What the approved copy's kept clauses say of the Board's offices. No copy, or no reading: nothing.
    from core.founding import constitution_import
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    copy = organisation and constitution_import.approved(organisation)
    if not copy:
        return None, None
    template = copy.template.content if copy.template_id else None
    return copy, reader.offices(list(copy.clauses.filter(left_out_note="").order_by("position")), template)


def _length(months):
    count, unit = (months // 12, "year") if months % 12 == 0 else (months, "month")
    return f"{count} {unit}{'' if count == 1 else 's'}"


def suggestions(read, taken):
    # One row for each office the constitution names and the Board does not have yet. Only an office the Board
    # chooses, or one whose chooser the words leave open, can be ticked; the members' own are said plainly.
    rows = []
    for office in (read.found if read else ()):
        if office.code in taken:
            continue
        row = {"code": office.code, "label": office.label, "part": office.part, "clause": office.clause,
               "quote": office.quote, "term": ""}
        if office.chosen_by == "MEMBERS":
            row.update(kind="members", words=MEMBERS_ELECT.format(
                label=office.label, part=office.part, where=office.chosen_from or office.part))
        elif office.chosen_by == "BOARD":
            row.update(kind="board", words=BOARD_CHOOSES.format(label=office.label, part=office.part))
        else:
            row.update(kind="ask", words=NOT_SAID.format(label=office.label, part=office.part),
                       only_if=ONLY_IF.format(label=office.label))
        if office.term_months:
            row["term"] = f"Clause {office.term_from} gives a term of {_length(office.term_months)}."
        elif office.term_words:
            row["term"] = TERM_AT_A_MEETING.format(where=office.term_from)
        rows.append(row)
    return rows


def carried(query):
    # The election rule page's starting values, kept while a person comes here to add the office and goes back.
    names = set(election_rule.ElectionRuleForm.base_fields) - {"office"}
    return {name: query[name] for name in query
            if name in names or (name.endswith("_from") and name[:-5] in names)}


def rule_values(row, copy, read, kept=None):
    # What the office's clause says, as the election rule form's starting values: its number, its answered facts, its term.
    from core.founding import constitution_words
    values = {}
    clause = copy.clauses.filter(number=row["cited"], left_out_note="").first() if copy and row.get("cited") else None
    if clause is not None:
        answered = [fact for fact in copy.facts.select_related("clause").filter(confirmed__isnull=False, clause=clause)
                    if (fact.found if fact.confirmed else fact.entered).strip()]
        values, _ = constitution_words.rule_values(answered, clause.pk, clause.number)
    elif row.get("cited"):
        values = {"clause": row["cited"][:20]}
    office = next((found for found in read.found if found.code == row["code"]), None) if read else None
    if office is not None and office.term_months:
        years = office.term_months % 12 == 0
        values.update(term_length=office.term_months // 12 if years else office.term_months,
                      term_unit="years" if years else "months", term_length_from=office.term_from[:20])
    values.update(kept or {})
    values["office"] = row["code"]
    return values


def rule_link(org, row, copy, read, kept=None):
    return reverse("election_rule", args=(org,)) + "?" + urlencode(rule_values(row, copy, read, kept))


def _names_office(content, code):
    try:
        rules = json.loads(content).get("elections") or {}
    except (ValueError, AttributeError):
        return False
    return any(isinstance(rule, dict) and rule.get("place") == code for rule in rules.values())


def step(credential, org, row, proposed, link):
    # The one thing an office still needs before a trustee can nominate. None when nothing is missing.
    rules = election_reads.office_rules(credential=credential, organism_uuid=org, code=row["code"])
    label = row.get("label") or election_rule._record_names.office_label(row["code"])
    if len(rules) == 1 and rules[0]["rule"].get("body") == "GOVERNANCE":
        return None
    if len(rules) > 1:
        return {"words": SEVERAL_RULES}
    if rules:
        # One rule, and it gives the election to the members or to another body: said as that (direction 213).
        members = rules[0]["rule"].get("body") == "LO_MEMBERSHIP"
        return {"words": MEMBERS_HOLD if members else ANOTHER_BODY}
    asked = next((law for law in proposed if law["at_vote"] and _names_office(law["content"], row["code"])), None)
    from core import outside_meeting
    if asked:
        notice = outside_meeting.question_notice(asked["vote"]["thread"])
        return {"words": notice or AT_THE_VOTE.format(label=label),
                "label": "See the question" if notice else "See the Board's vote", "url": reverse(
            "discussion_topic", args=(org, asked["vote"]["circle"], asked["vote"]["thread"])) + "#vote"}
    return {"words": NEEDS_RULE_FIRST.format(label=label) + " " + outside_meeting.only_words()
            if outside_meeting.meeting_only(org) else NEEDS_RULE.format(label=label), "label": STATE_RULE, "url": link}


def for_board_page(credential, org, offices):
    # For the Board's own page: each vacant office with the one thing it still needs, and one sentence for
    # what the constitution names that the Board does not have yet.
    from core import office_holders
    from src.intevia.services.clock import database_now
    known = {str(row["role_uuid"]): row for row in election_rule.offices(org)}
    copy, read = said(org)
    proposed = first_laws.proposed(org)
    shown, today = [], database_now().date()
    for office in offices:
        row = known.get(str(office["office_definition_uuid"]))
        needs = None
        if row is not None and office.get("vacant"):
            needs = step(credential, org, row | {"label": office["label"]}, proposed, rule_link(org, row, copy, read))
        shown.append(office | {"step": needs, "appointed": "" if office.get("vacant") else office_holders.shown(
            org, [office["office_definition_uuid"]], office.get("holder_name"), today)})
    waiting = [row for row in suggestions(read, {row["code"] for row in known.values()}) if row["kind"] != "members"]
    named = ""
    if waiting:
        listed = [f"a {row['label']} in clause {row['part']}" for row in waiting]
        named = "Your constitution names " + (listed[0] if len(listed) == 1 else ", ".join(listed[:-1]) + " and " + listed[-1]) + "."
    return shown, named


def office_code(choice, own_name):
    """The code main keeps for an office: one of the four standard ones, or the person's own name in capitals."""
    if choice != OWN:
        return choice
    return re.sub(r"[^A-Z0-9]+", "_", own_name.upper()).strip("_")[:40]


def constitution(org):
    """The version of the governing document in force, and its kept clauses as (number, label) pairs."""
    rows = discussion._rows("""
        SELECT b.version_id FROM public.core_organismlawbinding b
          JOIN public.core_livingorganism lo ON lo.id=b.organism_id
         WHERE lo.organism_id=%s AND b.law_class='ARTICLE' AND b.scope_kind='LIVING_ORGANISM' AND b.in_force_until IS NULL
         ORDER BY b.in_force_from DESC LIMIT 1""", [org])
    if not rows:
        return None, []
    from core.founding import constitution_import
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    copy = organisation and constitution_import.approved(organisation)
    clauses = [] if not copy else [
        (clause.number, f"{clause.number} · {clause.heading}" if clause.heading else clause.number)
        for clause in copy.clauses.filter(left_out_note="").order_by("position")]
    return str(rows[0]["version_id"]), clauses


def still_to_add(org):
    """The offices the constitution names, that this page can add and that are not added yet, by their names."""
    try:
        with transaction.atomic():
            taken = [row["code"] for row in election_rule.offices(org)]
            return [row["label"] for row in suggestions(said(org)[1], taken) if row["kind"] != "members"]
    except DatabaseError as unread:
        log.warning("The constitution's offices could not be read. %s", type(unread).__name__)
        return []


def has_chair(org):
    """Whether the Chair is among the Board's offices. A list that cannot be read asks for nothing."""
    try:
        with transaction.atomic():
            return any(row["code"] == "CHAIR" for row in election_rule.offices(org))
    except DatabaseError as unread:
        log.warning("The Board's offices could not be read. %s", type(unread).__name__)
        return True


def voting_on(org):
    # Main's own answer to "do the members decide such a change now?" for an office: voting is on.
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    return bool(organisation and progress.voting_switch(organisation))


def by_vote(credential, org):
    """What the Board's vote on its offices needs on this page: the votes that carried and wait to be added, those that are
    open, by code, and whether this person may put an office to the Board."""
    with transaction.atomic():
        actor, owner, at, state = member_navigation._admitted_scope(credential, org)
        voted = discussion._rows("SELECT act, thread, code, clause, version FROM public.board_offices_voted(%s,%s) ORDER BY at", [owner, at])
        for row in voted:
            row["words"] = VOTED.format(label=election_rule._record_names.office_label(row["code"]), clause=row["clause"])
            row["label"] = election_rule._record_names.office_label(row["code"])
        waiting = discussion._rows("""
            SELECT DISTINCT ON (2) i.thread_uuid AS thread, i.request#>>'{attachment,spec,code}' AS code
              FROM public.core_cqact i JOIN public.cq_phases h ON h.thread_uuid=i.thread_uuid
             WHERE i.organism_id=%s AND i.operation='INITIATE' AND i.request#>>'{attachment,kind}'='BOARD_OFFICE'
               AND h.phase IN ('PREPARATION','CLARITY','VOTING') ORDER BY 2, i.ordinal DESC""", [owner])
        for row in waiting:
            row["label"] = election_rule._record_names.office_label(row["code"])
        from core import outside_meeting
        may_ask = (state == "ACTIVE" and circle_requests.standing(owner, at)["board"]
                   and circle_requests.on_the_board(owner, actor.pk, at) and not outside_meeting.meeting_only(org))
        return {"voted": voted, "waiting": waiting, "may_ask": may_ask,
                "busy": {row["code"] for row in (*voted, *waiting)}}


def ask_the_board(credential, org, key, code, clause, version):
    """Put one office to the Board as its ordinary Suggestion. Returns the Topic's address."""
    from src.intevia.services import cq
    return circle_requests.put_attachment(
        credential=credential, org=org, key=key,
        title=f"Add the office of {election_rule._record_names.office_label(code)}",
        attachment=cq.board_office_attachment(organism_uuid=org, code=code, clause=clause, version=version))


def may_add(credential, org):
    rows = discussion._rows("""
        SELECT public.lib_policy_source(lo.id,i.id,'COORDINATOR_ROUTE',public.intevia_clock_statement(),
                                        public.intevia_clock_statement()) IS NOT NULL AS coordinator
          FROM public.core_livingorganism lo, public.core_identity i
         WHERE lo.organism_id=%s AND i.credential_id=%s""", [org, credential.pk])
    return bool(rows and rows[0]["coordinator"])


class OfficeForm(django_forms.Form):
    office = django_forms.ChoiceField(label="Which office?", widget=django_forms.RadioSelect,
                                      choices=STANDARD + [(OWN, "Another office")])
    own_name = django_forms.CharField(required=False, max_length=40, label="Its name",
                                      help_text="Only for another office, such as Membership Secretary.")
    clause = django_forms.CharField(max_length=40, label="Which clause of your constitution creates it?")
    key = django_forms.UUIDField(widget=django_forms.HiddenInput)

    def __init__(self, *args, clauses=(), taken=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.taken = set(taken)
        if clauses:
            self.fields["clause"] = django_forms.ChoiceField(
                label="Which clause of your constitution creates it?", choices=list(clauses),
                help_text="These are the clauses INTEVIA read from your governing document.")
        else:
            self.fields["clause"].help_text = "Its number as printed, such as 12.3."
        self.order_fields(["office", "own_name", "clause", "key"])

    def clean(self):
        data = super().clean()
        code = office_code(data.get("office", ""), data.get("own_name", ""))
        if data.get("office") == OWN and not code:
            self.add_error("own_name", "Give the office a name.")
        elif code == "COORDINATOR" or code.startswith("INTEVIA_"):
            self.add_error("own_name", "INTEVIA keeps that name for itself. Choose another.")
        elif code in self.taken:
            self.add_error("office", "Your Board already has this office.")
        data["code"] = code
        return data


def add_office(credential, org, key, code, clause, version):
    """Main's one act: define a Board office, elected by the Board, citing the clause that creates it."""
    from src.intevia.services.clock import database_now
    from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
    from src.intevia.services.organism_authority import S015Authority

    at = database_now()
    service = definitions.OrganismRoleDefinitionService(
        authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now)
    return service.record_role_definition(definitions.RecordRoleDefinitionCommand(
        credential=credential, living_organism_uuid=org if isinstance(org, UUID) else UUID(str(org)),
        event_action="DEFINE", request_reference=f"board-office:{key}", idempotency_key=f"{key}:define",
        occurred_at=at, effective_at=at,
        content=definitions.DefinitionContent(
            code=code, kind="BOARD_OFFICE", appointing_authority="NAMED_BODY",
            appointing_body_reference="body:GOVERNANCE", participation_required=True,
            provisions=tuple(definitions.DefinitionProvision(kind, clause, version) for kind in (
                "OFFICE_BASIS", "APPOINTING_AUTHORITY", "PARTICIPATION_REQUIRED")))))


def _vote_press(request, org, context, version, clauses, taken, here):
    """While voting is on: a trustee puts an office to the Board, or an Organisation Coordinator adds one that the Board voted."""
    from django.contrib import messages
    from src.intevia.services import cq
    do, votes = request.POST["do"], context["votes"]
    if do == "voted":
        row = next((row for row in votes["voted"] if str(row["act"]) == request.POST.get("act")), None)
        if row is None or not context["coordinator"]:
            return forms._unavailable(request, org, refused_submission=True)
        try:
            add_office(request.user, org, row["act"], row["code"], row["clause"], row["version"])
        except (definitions.S015RoleDefinitionRefused, definitions.S015RoleDefinitionMalformed, PermissionError,
                S015AuthorityDenied, DatabaseError) as refused:
            log.warning("An office the Board voted was not added. %s", type(refused).__name__)
            return render(request, "core/board_offices.html", context | {"problem": FAILURE}, status=409)
        messages.success(request, f"The {row['label']} is added to your Board's offices.")
    else:
        if not context["may_ask"]:
            return forms._unavailable(request, org, refused_submission=True)
        if do == "ask":
            row = next((row for row in context["found"] if row["code"] == request.POST.get("code")
                        and row["kind"] != "members" and row["code"] not in votes["busy"]), None)
            try:
                asked = row and (uuid5(UUID(request.POST.get("key", "")), row["code"]), row["code"], row["clause"])
            except ValueError:
                asked = None
            if not asked:
                return forms._unavailable(request, org, refused_submission=True)
        else:
            form = OfficeForm(request.POST, clauses=clauses, taken={*taken, *votes["busy"]})
            if not form.is_valid():
                return render(request, "core/board_offices.html", context | {"form": form}, status=400)
            asked = form.cleaned_data["key"], form.cleaned_data["code"], form.cleaned_data["clause"]
        try:
            return HttpResponseRedirect(ask_the_board(request.user, org, *asked, version))
        except (cq.CQRefused, discussion.DiscussionRefused, discussion.DiscussionUnavailable) as refused:
            log.warning("An office was not put to the Board. %s", type(refused).__name__)
            why, link = ASK_FAILED, None
            if getattr(refused, "code", "") == "CQ_FIRST_BUSINESS":
                from core import first_business
                why, link = str(refused), first_business.link(org)
            return render(request, "core/board_offices.html", context | {
                "problem": why, "problem_link": link, "form": OfficeForm(initial={"key": uuid4()}, clauses=clauses, taken={*taken, *votes["busy"]})}, status=409)
    response = HttpResponseRedirect(here + "#offices")
    response.status_code = 303
    return response


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def page(request, org):
    """Your Board's offices: each office on the record with its next step, the offices that the constitution names,
    and forms to add them, for a member who may. If the constitution cannot be read, the page still stands and offices
    are added by hand. Where somebody holds the Chair's office and nobody can act for the Board, it says why, as the
    Board's own page does."""
    posting = request.method == "POST"
    try:
        directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
        board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
        if board is None:
            raise discussion.DiscussionUnavailable()
        known = [election_rule.office_facts(row) | {"role": row["role_uuid"]} for row in election_rule.offices(org)]
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return forms._unavailable(request, org, refused_submission=posting)
    coordinator = may_add(request.user, org)
    decided_by_vote = voting_on(org)
    can_add = coordinator and not decided_by_vote
    votes = by_vote(request.user, org) if decided_by_vote else None
    version, clauses = constitution(org)
    kept = carried(request.GET)
    here = reverse("board_offices", args=(org,)) + ("?" + urlencode(kept) if kept else "")
    taken = [row["code"] for row in known]
    try:
        with transaction.atomic():
            copy, read = said(org)
            proposed = first_laws.proposed(org)
            for row in known:
                row["step"] = step(request.user, org, row, proposed, rule_link(org, row, copy, read, kept))
            from core import office_holders
            vacant = {row["office_definition_uuid"] for row in member_navigation.member_navigation(
                credential=request.user, organism_uuid=org, include_offices=True)["board_offices"] if row.get("vacant")}
            office_holders.for_offices(request.user, org, known, coordinator, vacant)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable, DatabaseError) as unread:
        # The page stands without the constitution's reading: offices are then added by hand, as before.
        log.warning("The constitution's offices could not be read. %s", type(unread).__name__)
        copy, read = None, None
    found = suggestions(read, taken)
    from core import corrected_clauses
    corrected = corrected_clauses.read(org)
    for row in known:
        row["corrected"] = corrected_clauses.note(corrected, row.get("cited"))
    context = {"organisation": directory["organisation"], "home": reverse("organisation_home", args=(org,)),
               "board_url": reverse("circle_page", args=(org, board["circle_uuid"])),
               "board_uuid": board["circle_uuid"], "board_name": board.get("full_name") or "Board", "offices": known, "can_add": can_add,
               "rule_url": reverse("election_rule", args=(org,)) + ("?" + urlencode(kept) if kept else ""),
               "action": here, "found": found, "found_key": request.POST.get("found_key") or uuid4(),
               "can_tick": can_add and version is not None and any(row["kind"] != "members" for row in found),
               # Two or more offices waiting for a rule: one page states them together, for one vote of the Board.
               "rules_url": reverse("election_rules", args=(org,)) + ("?" + urlencode(kept) if kept else "")
               if sum(1 for row in known if (row.get("step") or {}).get("label") == STATE_RULE) > 1 else "",
               "mentioned": read.mentioned if read else [], "cannot": read.cannot if read and copy else [],
               "no_document": NO_DOCUMENT if can_add and version is None else "",
               "decided_by_vote": VOTING_ON if decided_by_vote else "", "then_added": THEN_ADDED, "votes": votes,
               "may_ask": bool(votes and votes["may_ask"] and version is not None), "coordinator": coordinator}
    # Where nobody can act for the Board, this page says what the Board's own page says. It never links to itself (C1-2319).
    from core import election_pages, outside_meeting
    context["meeting_only"] = outside_meeting.only_words() if outside_meeting.meeting_only(org) else ""
    part = election_pages.chairs_part(request.user, org, board["circle_uuid"])
    if part and not part["who"]:
        way = part["way"] if (part["way"] or {}).get("url") != reverse("board_offices", args=(org,)) else None
        context["nobody_acts"] = part | {"way": way}
    if posting and decided_by_vote and request.POST.get("do") in ("ask", "ask-other", "voted"):
        return _vote_press(request, org, context, version, clauses, taken, here)
    if posting and decided_by_vote:
        # The page shows no such button now. A press from an older page is answered here, and nothing is asked of main.
        return render(request, "core/board_offices.html", context | {"problem": NOT_ADDED}, status=409)
    if posting and request.POST.get("do") == "found":
        from django.contrib import messages

        asked = {name[4:] for name in request.POST if name.startswith("yes_")}
        if can_add and asked and asked <= set(taken):
            # A second press after the offices were added: they are there, and the page says so (direction 173).
            messages.success(request, FOUND_THERE)
            response = HttpResponseRedirect(here + "#offices")
            response.status_code = 303
            return response
        if not context["can_tick"]:
            return forms._unavailable(request, org, refused_submission=True)
        agreed = [row for row in found if row["kind"] != "members" and request.POST.get("yes_" + row["code"])]
        context["form"] = OfficeForm(initial={"key": uuid4()}, clauses=clauses, taken=taken)
        context["ticked"] = {row["code"] for row in agreed}
        if not agreed:
            context["found_problem"] = NONE_TICKED
            return render(request, "core/board_offices.html", context, status=400)
        try:
            key = UUID(request.POST.get("found_key", ""))
            # Each office is main's own command, and main's command takes its own top-level transaction, so they
            # are not wrapped in one here (direction 166). Each has its own key from the form's: if one stops, the
            # offices before it are kept, the page shows the rest still to add, and a second press finishes them.
            for row in agreed:
                add_office(request.user, org, uuid5(key, row["code"]), row["code"], row["clause"], version)
        except (definitions.S015RoleDefinitionRefused, definitions.S015RoleDefinitionMalformed, PermissionError,
                S015AuthorityDenied, DatabaseError, ValueError) as refused:
            log.warning("Offices from the constitution not added. %s", type(refused).__name__)
            # Each office is its own command, so some may be in. The offices are read again and the page says
            # which were added and which were not (direction 173). It never says "nothing was changed" unread.
            try:
                now = {row["code"] for row in election_rule.offices(org)}
            except DatabaseError:
                now = None
            added = [row["label"] for row in agreed if now and row["code"] in now]
            if now is not None and added:
                messages.error(request, FOUND_PART.format(
                    added=", ".join(added),
                    missing=", ".join(row["label"] for row in agreed if row["code"] not in now)))
                response = HttpResponseRedirect(here + "#offices")
                response.status_code = 303
                return response
            context["found_problem"] = FOUND_FAILURE if now is not None else (
                "We could not add all of these offices, and could not read which were added. Open this page again.")
            return render(request, "core/board_offices.html", context, status=409)
        response = HttpResponseRedirect(here + "#offices")
        response.status_code = 303
        return response
    if context["may_ask"]:
        context["form"] = OfficeForm(initial={"key": uuid4()}, clauses=clauses, taken={*taken, *votes["busy"]})
    if can_add and version is not None:
        form = OfficeForm(request.POST, clauses=clauses, taken=taken) if posting else OfficeForm(
            initial={"key": uuid4()}, clauses=clauses, taken=taken)
        context["form"] = form
        if posting and form.is_valid():
            data = form.cleaned_data
            try:
                add_office(request.user, org, data["key"], data["code"], data["clause"], version)
            except (definitions.S015RoleDefinitionRefused, definitions.S015RoleDefinitionMalformed) as refused:
                context["problem"] = str(refused) or FAILURE
                return render(request, "core/board_offices.html", context, status=409)
            except S015AuthorityDenied:
                # Voting was switched on between the page and the press.
                context.update(decided_by_vote=VOTING_ON, form=None, problem=NOT_ADDED)
                return render(request, "core/board_offices.html", context, status=409)
            except (PermissionError, DatabaseError) as refused:
                log.warning("Office not added. %s", refused)
                context["problem"] = FAILURE
                return render(request, "core/board_offices.html", context, status=409)
            response = HttpResponseRedirect(here + "#offices")
            response.status_code = 303
            return response
    elif posting:
        return forms._unavailable(request, org, refused_submission=True)
    return render(request, "core/board_offices.html", context, status=400 if posting else 200)
