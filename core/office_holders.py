"""Who holds this office today? A holder appointed before INTEVIA is entered, confirmed, then recorded.

The Organisation Coordinator enters who holds the office, who decided, when, and where it is written down.
The holder confirms it with one press: main's own proposal of the person for the office, and main's own
confirmation (elections.confirm_recognition). The Coordinator then records it by main's own recognition
(elections.recognise_incumbent). The page says "appointed before INTEVIA", never that INTEVIA held an
election. What is kept between the three presses is plain data (migration 0195).
"""
import hashlib
import json
import logging
from uuid import UUID, uuid4, uuid5

from django import forms as django_forms
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import board_offices, election_nominate, election_rule, models
from core import discussion_forms as forms
from core.cache import personal_response
from src.intevia.services import cq, discussion, elections, first_laws, member_navigation
from src.intevia.services import election_pages as election_reads
from src.intevia.services import person_names
from src.intevia.services.clock import database_now

log = logging.getLogger(__name__)

NEEDS_RULE = ("The Board adopts the election rule for the {label} first. That rule says who may record a holder "
              "appointed before INTEVIA.")
HELD = "This office is held. A holder is recorded here only for an office INTEVIA shows as vacant."
ENDED = ("This term has already ended, so there is no holder to record. The {label} is vacant: any trustee can "
         "nominate from the Board's page.")
NOT_YET = "Give a date that is not in the future."
ENDS_FIRST = "The term ends after it starts. Check the two dates."
NOT_KEPT = "We could not keep this. Nothing was changed. Please try again."
NOT_CONFIRMED = "We could not record your confirmation. Nothing was changed. Please try again."
NOT_RECORDED = "We could not record this. Nothing was changed. Please try again."
RECORDED = "{name} is recorded as holding the office of {label}, appointed before INTEVIA."
ENDED_SINCE = ("This term has ended since it was entered, so it is not recorded. The {label} is vacant: any trustee "
               "can nominate from the Board's page. Set this entry aside.")
RULE_CHANGED = ("The election rule for this office has changed since this was entered. Ask your Organisation "
                "Coordinator to enter it again.")
CHANGED = "This entry changed while the page was open, so your press did nothing. Check the entry as it is now."
GONE = "The entry you were shown is not here any more, so your press did nothing."
GONE_NEXT = "Open your Board's offices to see who holds this office now."


def _day(day):
    return f"{day.day} {day:%B %Y}"


def sentence(record):
    # The one sentence every page uses for a holder from before INTEVIA.
    return (f"Appointed before INTEVIA by {record.original_body} on {_day(record.original_date)}. "
            f"Term ends {_day(record.term_ends)}.")


def citation(credential, org, code):
    # The one law in force that says who may record a holder of this office, or None.
    rows = election_reads.office_rules(credential=credential, organism_uuid=org, code=code, section="recognitions")
    return rows[0] if len(rows) == 1 else None


def open_record(org, office):
    return models.OfficeHolderRecord.objects.select_related("holder", "living_organism").filter(
        living_organism__organism_id=org, office_uuid=office, recognised_at__isnull=True,
        set_aside_at__isnull=True).first()


def mark(record):
    # Which entry a page showed, and every word of it: the person, who decided, the dates and the evidence.
    said = [record.record_uuid, record.office_uuid, record.code, record.holder_id, record.original_body,
            record.original_date, record.evidence, record.term_started, record.term_ends]
    return hashlib.sha256(json.dumps([str(part) for part in said]).encode()).hexdigest()


class EntryChanged(Exception):
    """The entry is not the one the page showed, or it says something else now. Nothing is done."""


def hold(record, seen):
    # Lock the entry, then judge the press by what its page showed. Called inside the transaction that acts.
    now = models.OfficeHolderRecord.objects.select_for_update(of=("self",)).select_related(
        "holder", "living_organism").get(pk=record.pk)
    if now.recognised_at is not None or now.set_aside_at is not None or mark(now) != seen:
        raise EntryChanged()
    return now


def recorded(org, offices, today):
    # The newest holder recorded from before INTEVIA for this office whose term still runs, or None.
    return models.OfficeHolderRecord.objects.select_related("holder").filter(
        living_organism__organism_id=org, office_uuid__in=[office for office in offices if office],
        recognised_at__isnull=False, term_ends__gt=today).order_by("-recognised_at", "-pk").first()


def shown(org, offices, holder_name, today):
    # The sentence for an office's present holder. It is said only while the office is shown as held by the
    # person who was recorded: a later holder, elected in INTEVIA, never carries it.
    record = recorded(org, offices, today)
    if record is None or not holder_name or record.holder.display_name != holder_name:
        return ""
    return sentence(record)


def recognise(request, org, record, label, key, seen):
    # Main's own recognition, in the very words the holder confirmed. One transaction with the note of it.
    with transaction.atomic():
        record = hold(record, seen)
        if record.confirmed_at is None:
            raise EntryChanged()
        if record.term_ends <= database_now().date():
            raise cq.CQRefused("ELECT_RECOGNITION_EXPIRED")
        act = elections.recognise_incumbent(claim=record.claim, consent_uuid=record.consent_uuid,
                                            credential=request.user, organism_uuid=org,
                                            request_uuid=uuid5(key, "holder-recognise"))
        record.recognised_uuid, record.recognised_at = act["act"], database_now()
        record.save(update_fields=["recognised_uuid", "recognised_at"])


def set_aside(record, seen):
    with transaction.atomic():
        record = hold(record, seen)
        record.set_aside_at = database_now()
        record.save(update_fields=["set_aside_at"])


def claim(record, cited, label, assignment):
    # The exact record main is given, with every part it asks for. The holder and the Coordinator send the same one.
    return {"type": "OFFICE", "place": record.code, "person": str(record.holder.identity_id),
            "binding": str(cited["binding_uuid"]), "version": cited["version_id"], "provision": cited["provision"],
            "original_body": record.original_body, "original_date": record.original_date.isoformat(),
            "decision": f"Appointed {label}", "evidence": record.evidence,
            "term_start": record.term_started.isoformat() + "T00:00:00+00:00",
            "term_end": record.term_ends.isoformat() + "T00:00:00+00:00", "assignment": str(assignment)}


class HolderForm(django_forms.Form):
    person = django_forms.ChoiceField(label="Which trustee holds this office?")
    original_body = django_forms.CharField(max_length=120, label="Who decided?",
                                           help_text="Such as: the trustees, or the annual general meeting.")
    original_date = django_forms.DateField(label="When did they decide?",
                                           widget=django_forms.DateInput(attrs={"type": "date"}))
    evidence = django_forms.CharField(max_length=200, label="Where is it written down?",
                                      help_text="Such as: the minutes of the trustees' meeting of 4 March 2024.")
    term_started = django_forms.DateField(label="When did the term start?",
                                          widget=django_forms.DateInput(attrs={"type": "date"}))
    term_ends = django_forms.DateField(label="When does the term end?",
                                       widget=django_forms.DateInput(attrs={"type": "date"}),
                                       help_text="Every holder recorded here has an end date.")
    key = django_forms.UUIDField(widget=django_forms.HiddenInput)

    def __init__(self, *args, people=(), today=None, label="office", **kwargs):
        super().__init__(*args, **kwargs)
        self.today, self.office_label = today, label
        self.fields["person"].choices = [(str(row["person"]), row["name"]) for row in people]

    def clean(self):
        data = super().clean()
        for name in ("original_date", "term_started"):
            if data.get(name) and data[name] > self.today:
                self.add_error(name, NOT_YET)
        started, ends = data.get("term_started"), data.get("term_ends")
        if ends and ends <= self.today:
            self.add_error("term_ends", ENDED.format(label=self.office_label))
        elif started and ends and ends <= started:
            self.add_error("term_ends", ENDS_FIRST)
        return data


def _read(request, org, office):
    # The office, the Board, the reader, and whether main shows the office as vacant.
    # Main's office record takes its own durable transaction (src/intevia/services/office_record.py), so this is
    # never called inside one (direction 166).
    from src.intevia.services.office_record import office_record

    directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
    board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
    row = next((row for row in election_rule.offices(org) if str(row["role_uuid"]) == str(office)), None)
    if board is None or row is None:
        raise discussion.DiscussionUnavailable()
    page = office_record(credential=request.user, organism_uuid=org, office_definition_uuid=office)
    reader = models.Identity.objects.filter(credential=request.user).first()
    if reader is None:
        raise discussion.DiscussionUnavailable()
    facts = election_rule.office_facts(row)
    return directory, board, facts, reader, any(term["state"] == "vacant" for term in page["tenure"])


def _base(directory, board, org, office, facts):
    return {"organisation": directory["organisation"], "home": reverse("organisation_home", args=(org,)),
            "offices_url": reverse("board_offices", args=(org,)), "office": facts,
            "board_url": reverse("circle_page", args=(org, board["circle_uuid"])),
            "action": reverse("office_holder", args=(org, office))}


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def entry(request, org, office):
    """The Coordinator's page for one office: enter who holds it from before INTEVIA, set that entry aside, or
    record it once the holder has confirmed.

    Somebody who may not add such an entry gets the page for what is unavailable. A press to record or set aside
    counts only for the entry that the page showed. A press that did what it asked, or that repeats a recording
    already made, ends in a redirect (303). A press that did not gets the page again, with 400 for a form to
    correct and 409 otherwise. A holder can be entered only while an election rule for the office is in force
    and the office is shown as vacant."""
    posting = request.method == "POST"
    try:
        directory, board, facts, reader, vacant = _read(request, org, office)
        with transaction.atomic():
            if not board_offices.may_add(request.user, org):
                raise discussion.DiscussionUnavailable()
            cited = citation(request.user, org, facts["code"])
            needs = None if cited else board_offices.step(
                request.user, org, facts, first_laws.proposed(org), reverse("election_rule", args=(org,))
                + "?office=" + facts["code"])
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return forms._unavailable(request, org, refused_submission=posting)
    context = _base(directory, board, org, office, facts)
    waiting = open_record(org, office)
    do = request.POST.get("do") if posting else None
    if do in ("record", "aside"):
        # The press is judged by the entry its page showed, never by the one that is open now.
        seen = request.POST.get("shown", "")
        if waiting is None:
            if do == "record" and any(mark(row) == seen for row in models.OfficeHolderRecord.objects.filter(
                    living_organism__organism_id=org, office_uuid=office, recognised_at__isnull=False)):
                # The same press again, or a colleague's: this very entry is on the record, and the page says so.
                response = HttpResponseRedirect(context["action"] + "?recorded=1")
                response.status_code = 303
                return response
            context["problem"] = GONE
        elif mark(waiting) != seen:
            context["problem"], do = CHANGED, None
    if waiting is not None:
        context.update(waiting=waiting, sentence=sentence(waiting), holder_name=person_names.shown(waiting.holder, board=waiting.living_organism_id),
                       shown=mark(waiting), can_record=waiting.confirmed_at is not None,
                       key=request.POST.get("key") or uuid4())
        if do == "record" and waiting.confirmed_at is not None:
            try:
                try:
                    recognise(request, org, waiting, facts["label"], UUID(request.POST.get("key", "")), seen)
                except IntegrityError as error:
                    cq.translate_refusal(error)
            except EntryChanged:
                return _changed(request, org, office, context)
            except cq.CQRefused as refused:
                ended = getattr(refused, "code", "") == "ELECT_RECOGNITION_EXPIRED" or waiting.term_ends <= database_now().date()
                context["problem"] = ENDED_SINCE.format(label=facts["label"]) if ended else (str(refused) or NOT_RECORDED)
            except (discussion.DiscussionRefused, discussion.DiscussionUnavailable, ValueError, DatabaseError) as error:
                log.warning("Office holder not recorded. %s", type(error).__name__)
                context["problem"] = NOT_RECORDED
            if "problem" in context:
                return render(request, "core/office_holder.html", context, status=409)
            response = HttpResponseRedirect(context["action"] + "?recorded=1")
            response.status_code = 303
            return response
        if do == "aside":
            try:
                set_aside(waiting, seen)
            except EntryChanged:
                return _changed(request, org, office, context)
            response = HttpResponseRedirect(context["action"])
            response.status_code = 303
            return response
        return render(request, "core/office_holder.html", context, status=409 if posting else 200)
    if cited is None or not vacant:
        just = models.OfficeHolderRecord.objects.select_related("holder").filter(
            living_organism__organism_id=org, office_uuid=office, recognised_at__isnull=False).order_by(
            "-recognised_at", "-pk").first() if cited and not vacant else None
        if just is not None and request.GET.get("recorded"):
            context.update(recorded=RECORDED.format(name=person_names.shown(just.holder, board=just.living_organism_id),
                                                     label=facts["label"]),
                           sentence=sentence(just))
        from core import outside_meeting
        said = " " + outside_meeting.MEETING_ONLY if outside_meeting.meeting_only(org) else ""
        context.update(blocked=HELD if cited else NEEDS_RULE.format(label=facts["label"]) + said,
                       next=needs if cited is None else None)
        return render(request, "core/office_holder.html", context, status=409 if posting else 200)
    people = election_nominate.trustees(board["circle_uuid"])
    today = database_now().date()
    entering = posting and "problem" not in context
    form = HolderForm(request.POST if entering else None, people=people, today=today, label=facts["label"],
                      initial=None if entering else {"key": uuid4()})
    context["form"] = form
    if "problem" in context:
        return render(request, "core/office_holder.html", context, status=409)
    if posting and form.is_valid():
        data = form.cleaned_data
        try:
            holder = models.Identity.objects.get(identity_id=UUID(data["person"]))
            organisation = models.LivingOrganism.objects.get(organism_id=org)
            with transaction.atomic():
                models.OfficeHolderRecord.objects.create(
                    record_uuid=uuid5(data["key"], "office-holder"), living_organism=organisation, office_uuid=office,
                    code=facts["code"], holder=holder, original_body=data["original_body"],
                    original_date=data["original_date"], evidence=data["evidence"], term_started=data["term_started"],
                    term_ends=data["term_ends"], entered_by=reader)
        except (models.Identity.DoesNotExist, models.LivingOrganism.DoesNotExist, IntegrityError, DatabaseError) as error:
            log.warning("Office holder entry not kept. %s", type(error).__name__)
            context["problem"] = NOT_KEPT
            return render(request, "core/office_holder.html", context, status=409)
        response = HttpResponseRedirect(context["action"])
        response.status_code = 303
        return response
    return render(request, "core/office_holder.html", context, status=400 if posting else 200)


def _changed(request, org, office, context):
    # The entry changed between the reading of it and its lock. The page comes back with the entry as it is now.
    waiting = open_record(org, office)
    for name in ("waiting", "sentence", "holder_name", "shown", "can_record"):
        context.pop(name, None)
    if waiting is None:
        context.update(problem=GONE, blocked=GONE_NEXT)
    else:
        context.update(problem=CHANGED, waiting=waiting, sentence=sentence(waiting), shown=mark(waiting),
                       holder_name=person_names.shown(waiting.holder, board=waiting.living_organism_id), can_record=waiting.confirmed_at is not None, key=uuid4())
    return render(request, "core/office_holder.html", context, status=409)


def _confirm(request, org, record, facts, seen):
    """Main's proposal of the holder for the office, by the holder, and then main's confirmation with the note of it.

    Main's proposal is a command that takes its own top-level transaction (command_intake), so it goes first and
    alone, as it does for a nomination (core/election_pages.py). Its key comes from the record and not from the
    form, so a second press finds the proposal the first one made and goes on from it. It is not sent again: main
    refuses the same key with another time. The confirmation and the note then end together. Nothing is shown as
    confirmed until both are in. The entry is compared with what the holder was shown before the proposal, and
    again under its own lock before anything is kept as confirmed (direction 209).
    """
    from core import election_pages as pages

    with transaction.atomic():
        record = hold(record, seen)
    cited = citation(request.user, org, record.code)
    if cited is None:
        raise discussion.DiscussionRefused(code="form")
    membership = models.OrganismMembership.objects.filter(
        living_organism=record.living_organism, identity=record.holder).order_by("-pk").first()
    if membership is None:
        raise discussion.DiscussionUnavailable()
    key = uuid5(record.record_uuid, "holder-confirm")
    roles, _, authority, clock = pages._office_services()
    stamp = pages._stamp(request, key, "HOLDER-PROPOSE", clock)
    made = models.ContextualRoleAssignmentStateEvent.objects.filter(
        assignment__membership=membership, action="PROPOSE", idempotency_key=stamp["idempotency_key"]).select_related(
        "assignment").first()
    proposed = made.assignment.assignment_uuid if made else roles.OrganismRoleService(
        authority=authority, clock=clock).propose_assignment(roles.ProposeAssignmentCommand(
            **stamp, membership_uuid=membership.membership_uuid, role_definition_uuid=record.office_uuid,
            effective_until_state="NOT_ESTABLISHED", effective_until=None)).assignment_uuid
    with transaction.atomic():
        record = hold(record, seen)
        said = claim(record, cited, facts["label"], proposed)
        consent = elections.confirm_recognition(claim=said, credential=request.user, organism_uuid=org,
                                                request_uuid=uuid5(key, "holder-consent"))
        record.claim, record.consent_uuid, record.confirmed_at = said, consent["act"], database_now()
        record.save(update_fields=["claim", "consent_uuid", "confirmed_at"])


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def confirm(request, org, office):
    """The page on which the person entered as holder confirms it. Anybody else, or an office with no open
    entry, gets the page for what is unavailable. The press counts only for the entry that the page showed. An
    entry already confirmed is drawn again and not confirmed twice. Any other failure to confirm is said on the
    page with 409. Main's proposal of the person for the office may then stand already (see ``_confirm``)."""
    posting = request.method == "POST"
    try:
        directory, board, facts, reader, _ = _read(request, org, office)
        record = open_record(org, office)
        if record is None or record.holder_id != reader.pk:
            raise discussion.DiscussionUnavailable()
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return forms._unavailable(request, org, refused_submission=posting)
    context = _base(directory, board, org, office, facts) | {
        "record": record, "sentence": sentence(record), "entered_by": person_names.shown(record.entered_by, board=record.living_organism_id),
        "action": reverse("office_holder_confirm", args=(org, office)), "shown": mark(record),
        "done": record.confirmed_at is not None}
    if posting and request.POST.get("shown", "") != context["shown"]:
        context["problem"] = CHANGED
        return render(request, "core/office_holder_confirm.html", context, status=409)
    if not posting or context["done"]:
        return render(request, "core/office_holder_confirm.html", context)
    try:
        try:
            _confirm(request, org, record, facts, request.POST["shown"])
        except IntegrityError as error:
            cq.translate_refusal(error)
    except EntryChanged:
        # It was replaced between the reading and the lock. The holder is shown the entry as it is now.
        latest = open_record(org, office)
        if latest is None or latest.holder_id != reader.pk:
            return forms._unavailable(request, org, refused_submission=True)
        context.update(record=latest, sentence=sentence(latest), entered_by=person_names.shown(latest.entered_by, board=latest.living_organism_id),
                       shown=mark(latest), done=latest.confirmed_at is not None, problem=CHANGED)
    except discussion.DiscussionRefused as refused:
        context["problem"] = (str(refused) if isinstance(refused, cq.CQRefused) else "") or RULE_CHANGED
    except (discussion.DiscussionUnavailable, ValueError, DatabaseError, Exception) as error:
        log.warning("Office holder confirmation not recorded. %s", type(error).__name__)
        context["problem"] = NOT_CONFIRMED
    if "problem" in context:
        return render(request, "core/office_holder_confirm.html", context, status=409)
    response = HttpResponseRedirect(context["action"])
    response.status_code = 303
    return response


def for_offices(credential, org, known, can_add, vacant=()):
    """Add a "holder" entry to the rows in ``known`` that have something to say, and give back nothing. The
    words go to everybody who is shown the rows. The link to confirm is for that person alone, and the other
    links are given only where ``can_add`` is true. A row with nothing to say is left as it was."""
    # For "Your Board's offices": beside each office, what its holder's record is waiting for, and the way there.
    reader = models.Identity.objects.filter(credential=credential).first()
    waiting = {record.office_uuid: record for record in models.OfficeHolderRecord.objects.select_related("holder").filter(
        living_organism__organism_id=org, recognised_at__isnull=True, set_aside_at__isnull=True)}
    for row in known:
        record = waiting.get(row["role"])
        if record is None:
            # With the rule in force, the office vacant and nobody entered, the Coordinator may say who holds it today.
            if can_add and row.get("step") is None and row["role"] in vacant:
                row["holder"] = {"label": "Who holds this office today?",
                                 "url": reverse("office_holder", args=(org, row["role"]))}
            continue
        name = person_names.shown(record.holder, board=record.living_organism_id)
        if record.confirmed_at is None and reader is not None and record.holder_id == reader.pk:
            row["holder"] = {"words": "You are entered as holding this office.", "label": "Confirm your office",
                             "url": reverse("office_holder_confirm", args=(org, row["role"]))}
        elif record.confirmed_at is None:
            row["holder"] = {"words": f"{name} is entered as holding this office, and has not confirmed it yet."} | (
                {"label": "See what was entered", "url": reverse("office_holder", args=(org, row["role"]))}
                if can_add else {})
        else:
            row["holder"] = {"words": f"{name} has confirmed holding this office. It is not recorded yet."} | (
                {"label": "Record it", "url": reverse("office_holder", args=(org, row["role"]))} if can_add else {})
