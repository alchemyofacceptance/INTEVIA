from datetime import datetime, timezone
from functools import wraps
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, transaction
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods

from core import (board_meetings as meetings, meeting_agenda, meeting_departures, meeting_leader,
                  meeting_page_records, meeting_rules, meeting_vote, meeting_vote_pages, models, service_work_pages)
from core.cache import personal_response
from src.intevia.services import cq, discussion
from src.intevia.services.clock import database_now


class CallForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput)
    title = forms.CharField(max_length=200)
    day = forms.DateField(label="Date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    zone = forms.CharField(label="Time zone", max_length=80,
                           help_text="For example, Europe/London or UTC.")
    place = forms.CharField(label="Place or joining details", max_length=500, required=False,
                            widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        data = super().clean()
        if not all(k in data for k in ("day", "time", "zone")):
            return data
        try:
            zone = ZoneInfo(data["zone"])
        except (ZoneInfoNotFoundError, ValueError):
            self.add_error("zone", "Choose a time zone such as Europe/London or UTC.")
            return data
        local = datetime.combine(data["day"], data["time"])
        candidates = {local.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
                      for fold in (0, 1)}
        valid = [t for t in candidates if t.astimezone(zone).replace(tzinfo=None) == local]
        if len(valid) != 1:
            self.add_error("time", "Choose a time that occurs once in this time zone.")
        else:
            data["starts_at"] = valid[0]
        return data


def meeting_page(view):
    @personal_response
    @wraps(view)
    def enabled(request, *args, **kwargs):
        if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
            raise Http404
        return login_required(view, login_url="login")(request, *args, **kwargs)
    return enabled


def _access(request, org):
    organisation = get_object_or_404(models.LivingOrganism, organism_id=org)
    person = get_object_or_404(models.Identity, credential=request.user)
    try:
        board, rights = meeting_rules.board_for(organisation, person)
    except (meetings.Refused, models.Circle.DoesNotExist):
        raise Http404 from None
    return organisation, person, board, rights["trustee"], meetings._caller(board, person)


def link(request, org):
    if getattr(request, "demonstration_key", None) == org:
        return ""
    # The Board's page leads here where meetings are open, for a trustee and for whoever may call one.
    if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
        return ""
    try:
        _, _, _, trustee, may_call = _access(request, org)
    except Http404:
        return ""
    return reverse("board_meetings", args=[org]) if trustee or may_call else ""


def _unchecked(organisation, board):
    current = meeting_rules._current(board, meeting_rules.sources(organisation))
    return sum(1 for rule in current.values() if rule["blocked"])


def _context(organisation):
    org = organisation.organism_id
    return dict(organisation=organisation, library_org=org,
                back=reverse("board_meetings", args=[org]))


def _redirect(org):
    response = HttpResponseRedirect(reverse("board_meetings", args=[org]))
    response.status_code = 303
    return response


def _when(meeting):
    return meeting.starts_at.astimezone(ZoneInfo(meeting.zone)).strftime("%d %B %Y, %H:%M") + " " + meeting.zone


def _cancel_url(org, meeting):
    return reverse("board_meeting_cancel", args=[org, meeting.meeting_uuid])


@meeting_page
@require_http_methods(["GET", "HEAD"])
def index(request, org):
    organisation, person, board, trustee, may_call = _access(request, org)
    if not trustee and not may_call:
        raise Http404
    upcoming, history, own, prepare_own = [], [], [], []
    now = database_now()
    if trustee:
        try:
            records = meetings.meetings_for(organisation, person)
        except meetings.Refused:
            raise Http404 from None
        for meeting in records:
            phase = meetings._phase(meeting, now)
            if phase == "CLOSED":
                history.append(dict(at=meeting.starts_at, strong=meeting.title,
                                    note="Meeting ended or cancelled",
                                    link=dict(url=_meeting_url(org, meeting), words="Read meeting")))
            else:
                upcoming.append(dict(title=meeting.title, when=_when(meeting),
                                     place=meeting.place, url=_meeting_url(org, meeting),
                                     cancel=_cancel_url(org, meeting) if may_call and phase == "WAITING" else ""))
        upcoming.reverse()
    elif may_call:
        # A Coordinator without a seat may call, but may not read the Board's private records.
        for meeting in models.BoardMeeting.objects.filter(board=board, called_by=person).order_by("starts_at"):
            phase = meetings._phase(meeting, now)
            if phase == "WAITING":
                own.append(_cancel_url(org, meeting))
            if phase in ("WAITING", "GATHERING") and models.MeetingAgenda.objects.filter(meeting=meeting).exists():
                prepare_own.append(reverse("board_meeting_agenda", args=[org, meeting.meeting_uuid]))
    return render(request, "core/board_meetings.html", _context(organisation) | dict(
        trustee=trustee, upcoming=upcoming, history=history, own=own, prepare_own=prepare_own, may_call=may_call,
        unchecked=_unchecked(organisation, board), rules_url=reverse("board_meeting_rules", args=[org]),
        call_url=reverse("board_meeting_call", args=[org])))


@meeting_page
@require_http_methods(["GET", "HEAD", "POST"])
def call(request, org):
    organisation, person, _, _, may_call = _access(request, org)
    if not may_call:
        raise Http404
    form = CallForm(request.POST if request.method == "POST" else None,
                    initial={"key": uuid4(), "zone": "UTC"})
    problem = ""
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            meetings.call(organisation, person, data["key"], data["title"], data["starts_at"],
                          zone=data["zone"], place=data["place"])
        except meetings.Refused as exc:
            problem = str(exc)
        except DatabaseError:
            problem = "The meeting was not called. Check the details and try again."
        else:
            return _redirect(org)
    return render(request, "core/board_meeting_call.html", _context(organisation) | dict(
        form=form, problem=problem), status=400 if request.method == "POST" else 200)


@meeting_page
@require_http_methods(["GET", "HEAD", "POST"])
def cancel(request, org, meeting):
    organisation, person, board, trustee, may_call = _access(request, org)
    if not may_call:
        raise Http404
    row = get_object_or_404(models.BoardMeeting, board=board, meeting_uuid=meeting)
    if meetings._phase(row, database_now()) != "WAITING":
        raise Http404
    problem = ""
    if request.method == "POST":
        if request.POST.getlist("confirm") != ["yes"]:
            problem = "Confirm that you want to cancel this meeting."
        else:
            try:
                meetings.cancel(row, person)
            except meetings.Refused as exc:
                problem = str(exc)
            except DatabaseError:
                problem = "The meeting was not cancelled. Check the meeting again."
            else:
                return _redirect(org)
    return render(request, "core/board_meeting_cancel.html", _context(organisation) | dict(
        title=row.title if trustee else "", when=_when(row) if trustee else "", problem=problem),
        status=409 if problem else 200)


def _meeting_url(org, meeting):
    return reverse("board_meeting", args=[org, meeting.meeting_uuid])


def _meeting_access(request, org, meeting):
    organisation, person, board, trustee, _ = _access(request, org)
    if not trustee:
        raise Http404
    row = get_object_or_404(models.BoardMeeting, board=board, meeting_uuid=meeting)
    return organisation, person, row


def meeting_return(request, org, circle, value):
    if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
        raise Http404
    try:
        meeting = UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise Http404 from None
    _, person, row = _meeting_access(request, org, meeting)
    if row.board.circle_uuid != circle:
        raise Http404
    at = database_now()
    if (meetings._phase(row, at) in ("WAITING", "GATHERING")
            and models.MeetingAgenda.objects.filter(meeting=row).exists()
            and meeting_agenda.may_prepare(row, person, at)):
        return str(row.meeting_uuid), reverse("board_meeting_agenda", args=[org, meeting]) + "?kind=DECISION#change-item"
    return str(row.meeting_uuid), _meeting_url(org, row) + "?tab=business"


def _name(view, person):
    return view["names"].get(person) or "Trustee"


def _own_state(view, person):
    mine = view["mine"]
    if person.pk in view["present"]:
        return "PRESENT"
    if mine is not None and mine.gone_at is None:
        return "WAITING" if not mine.confirmed_at else "UNCONFIRMED"
    return "ABSENT"


def _may_close(view, person):
    return view["phase"] == "OPEN" and (view["leader"] or {}).get("person") == person.pk


def _token(meeting, person, purpose, data):
    return signing.dumps([str(meeting.meeting_uuid), person.pk, purpose, data], salt="board-meeting-page")


def _read_token(meeting, person, purpose, token):
    try:
        uid, actor, kind, data = signing.loads(token, salt="board-meeting-page")
    except (signing.BadSignature, ValueError, TypeError):
        raise meetings.Refused(meetings.CHANGED) from None
    if (uid, actor, kind) != (str(meeting.meeting_uuid), person.pk, purpose):
        raise meetings.Refused(meetings.CHANGED)
    return data


def _one_field(data, name):
    values = data.getlist(name)
    if len(values) != 1:
        raise meetings.Refused(meetings.CHANGED)
    return values[0]


def _number(value):
    try:
        return forms.IntegerField(min_value=1, max_value=2**63-1).clean(value)
    except forms.ValidationError:
        raise meetings.Refused(meetings.CHANGED) from None


@transaction.atomic
def _confirm_one(meeting, person, key):
    try:
        actor = discussion._actor(person.credential)
    except discussion.DiscussionUnavailable:
        return dict(arrival=key, saved=False)
    return meetings.confirm_selected(meeting, actor, [key])[0]


def _confirm_names(meeting, person, data):
    shown = _read_token(meeting, person, "confirm", _one_field(data, "shown"))
    keys = list(dict.fromkeys(_number(key) for key in data.getlist("arrival")))
    names = shown["names"]
    if not keys or (len(keys) > 1 and not shown["multiple"]) or any(str(k) not in names for k in keys):
        raise meetings.Refused("Choose only the names offered for confirmation.")
    results = [_confirm_one(meeting, person, key) for key in keys]
    return [dict(name=names[str(r["arrival"])], saved=r["saved"]) for r in results]


@transaction.atomic
def _report(meeting, person, data):
    shown = _read_token(meeting, person, "report", _one_field(data, "shown"))
    arrival = _number(_one_field(data, "arrival"))
    view = meetings.snapshot(meeting, person)
    if view["mark"] != shown["mark"] or arrival not in shown["arrivals"]:
        raise meetings.Refused(meetings.CHANGED)
    meeting_departures.report(meeting, person, arrival, _one_field(data, "reason"))


@transaction.atomic
def _close(meeting, person, mark):
    actor = discussion._actor(person.credential)
    locked = meetings._locked(meeting, actor)
    if meetings._one("""EXISTS(SELECT FROM public.meeting_current x JOIN public.cq_phases h USING(thread_uuid)
                        WHERE x.meeting_id=%s AND h.phase IN ('VOTING','AWAITING_CAST'))""", locked.pk):
        raise meetings.Refused("Finish the current vote before closing the meeting.")
    meetings.close(locked, actor, mark)


def _press(meeting, person, data):
    action = _one_field(data, "action")
    if action == "here":
        previous = _one_field(data, "after")
        meetings.say_here(meeting, person, after=_number(previous) if previous else None)
    elif action == "leave":
        meetings.leave(meeting, person, _number(_one_field(data, "arrival")))
    elif action == "confirm":
        return _confirm_names(meeting, person, data)
    elif action == "propose":
        nominee = models.Identity.objects.filter(pk=_number(_one_field(data, "nominee"))).first()
        if nominee is None:
            raise meetings.Refused(meetings.CHANGED)
        meeting_leader.propose(meeting, person, nominee, _one_field(data, "mark"))
    elif action == "answer":
        answer = _one_field(data, "answer")
        if answer not in ("yes", "no"):
            raise meetings.Refused("Choose Yes or No.")
        meeting_leader.answer(meeting, person, _number(_one_field(data, "choice")), answer == "yes")
    elif action == "report":
        if data.getlist("refresh") == ["yes"]:
            return []
        _report(meeting, person, data)
    elif action in ("departure_yes", "departure_no", "departure_here", "departure_next", "back"):
        step = _number(_one_field(data, "invitation"))
        if action in ("departure_yes", "departure_no"):
            meeting_departures.answer(meeting, person, step, action == "departure_yes")
        else:
            {"departure_here": meeting_departures.still_here,
             "departure_next": meeting_departures.ask_next,
             "back": meeting_departures.back}[action](meeting, person, step)
    elif action == "take_motion":
        thread, version, key = _read_token(meeting, person, "motion", _one_field(data, "shown"))
        if models.MeetingAgenda.objects.filter(meeting=meeting).exists():
            meeting_agenda.take_motion(meeting, person, UUID(thread), UUID(version), UUID(key))
        else:
            meeting_vote.take(meeting, person, UUID(thread), UUID(version), UUID(key))
    elif action in ("agenda_serve", "agenda_finish", "agenda_carry"):
        revision = _number(_one_field(data, "revision")) - 1
        meeting_agenda.serve(meeting, person, revision, action.removeprefix("agenda_"),
                             _number(_one_field(data, "item")), data.get("account", ""))
    elif action in meeting_vote_pages.ACTIONS:
        if action in ("check_vote", "check_count", "check_cast"):
            return []
        data = _read_token(meeting, person, action, _one_field(data, "shown"))
        meeting_vote_pages.write(meeting, person, action, data)
    elif action == "close":
        mark = _read_token(meeting, person, "close", _one_field(data, "shown"))
        _close(meeting, person, mark)
    else:
        raise meetings.Refused(meetings.CHANGED)
    return []


def _rule_words(organisation, person, selection):
    line = {"UNCLEAR": "lead", "QUORUM_UNCLEAR": "quorum"}.get(selection["state"])
    if not line:
        return None
    rule = meeting_rules.overview(organisation, person)[line]
    ids = {row["clause"] for row in rule["citations"]} | set(rule["unread"])
    clauses = [c for c in rule["evidence"]["source"]["clauses"] if c["id"] in ids]
    return dict(warning=rule.get("warning", ""), clauses=clauses)


@transaction.atomic
def _read(organisation, meeting, person, motion=None):
    try:
        # Discussion readers lock the signed-in actor before the organisation.
        person = discussion._actor(person.credential)
        view = meetings.snapshot(meeting, person)
        # The organisation lock held by snapshot also protects this conditional reading of the terms.
        rule = _rule_words(organisation, person, view["selection"])
        view["page_records"] = meeting_page_records.read(organisation, view, person)
        view["agenda_data"] = meeting_agenda.read(
            view["meeting"], person, view["at"], view["phase"], leader=_may_close(view, person))
        business = view["agenda_data"]
        if business and view["phase"] == "OPEN":
            current = business["current"]
            eligible = view["page_records"]["candidates"]
            if current:
                eligible = [c for c in eligible if current.kind == "DECISION" and not current.motion_id and c["thread"] == current.suggestion]
            elif any(i.kind == "DECLARATIONS" and i.state != "DONE" for i in business["items"]):
                eligible = []
            else:
                prepared = {i.suggestion for i in business["items"] if i.suggestion}
                eligible = [c for c in eligible if c["thread"] not in prepared]
            view["page_records"]["candidates"] = eligible
            view["page_records"]["waiting_motions"] = eligible
        if motion:
            view["motion_preview"] = meeting_page_records.preview(
                organisation, view["meeting"], person, view["page_records"]["candidates"], motion)
    except (meetings.Refused, discussion.DiscussionUnavailable):
        raise Http404 from None
    return view, rule


def _fingerprint(view, rule, person):
    mine = view["mine"]
    # Do not include the advancing clock or the signed forms' timestamps.
    return meeting_rules.digest([
        view["phase"], view["mark"], view["leader"], view["present"], view["waiting"],
        view["names"], view["can_confirm"], view["selection"], rule,
        _own_state(view, person), mine.pk if mine else None, view.get("page_records"),
        [view["agenda_data"]["agenda"].revision, [(r.pk, r.answered_at) for r in view["agenda_data"]["requests"]]] if view.get("agenda_data") else None,
    ])


def _leader_reason(leader):
    if not leader:
        return ""
    return {
        "CHAIR": "The Chair is present.",
        "VICE_CHAIR": "The Vice Chair leads under the meeting rules when the Chair is not present.",
        "SECRETARY": "The Secretary leads when neither the Chair nor the Vice Chair is present.",
        "TREASURER": "The Treasurer leads when the Chair, the Vice Chair and the Secretary are not present.",
        "CHOSEN": "The trustees present chose this trustee to lead this meeting.",
    }.get(leader["capacity"], "")


def _wait_until(value, meeting):
    if isinstance(value, str):
        value = parse_datetime(value)
    if value:
        return value.astimezone(ZoneInfo(meeting.zone)).strftime("%d %B %Y, %H:%M") + " " + meeting.zone
    return ""



def _agenda_results(agenda_data, settled, live=()):
    if agenda_data:
        by_motion = {m["vote"]["motion"]: m for m in settled}
        current_by_motion = {m["vote"]["motion"]: m for m in live}
        for item in agenda_data["items"]:
            item.display_motion = by_motion.get(item.motion_id)
            item.display_result = item.display_motion["vote"].get("result") if item.display_motion else None
            item.display_live_motion = current_by_motion.get(item.motion_id)

def _meeting_context(organisation, person, view, rule):
    meeting = view["meeting"]
    org = organisation.organism_id
    selection = view["selection"]
    leader = view["leader"]
    present = [{"person": k, "name": _name(view, k)} for k in view["present"]]
    waiting = [{"arrival": key, "name": _name(view, who)} for key, who in view["waiting"]]
    offered = [r for r in waiting if r["arrival"] in view["can_confirm"]]
    multiple = bool(leader and leader["person"] == person.pk)
    mine = view["mine"]
    url = _meeting_url(org, meeting)
    mark = _fingerprint(view, rule, person)
    record_data = dict(view.get("page_records", {}))
    settled = record_data.get("settled_motions", [])
    agenda_data = view.get("agenda_data")
    _agenda_results(agenda_data, settled, record_data.get("current_motions", []))
    bound = {item.motion_id for item in agenda_data["items"] if item.motion_id} if agenda_data else set()
    unbound = [m for m in settled if m["vote"]["motion"] not in bound]
    record_data["withdrawn_motions"] = [m for m in unbound if m["vote"]["phase"] == "WITHDRAWN"]
    record_data["decided_motions"] = [m for m in unbound if m["vote"]["phase"] != "WITHDRAWN"]
    current = agenda_data["current"] if agenda_data else None
    record_data["unbound_live_motions"] = [
        m for m in record_data.get("current_motions", [])
        if view["phase"] != "OPEN" or not current or m["vote"]["motion"] != current.motion_id]
    if agenda_data:
        agenda_data["history_waiting"] = (agenda_data["waiting"][1:]
            if view["phase"] == "OPEN" and not current else agenda_data["waiting"])
    return _context(organisation) | dict(
        meeting=meeting, when=_when(meeting), meeting_url=url, refresh_url=url + "?seen=" + mark,
        status_url=reverse("board_meeting_status", args=[org, meeting.meeting_uuid]), change_mark=mark,
        phase=view["phase"], active=view["phase"] in ("GATHERING", "OPEN"),
        own_state=_own_state(view, person), own_arrival=mine.pk if mine else "",
        after=mine.pk if mine and mine.gone_at else "", present=present, waiting=waiting,
        offered=offered, multiple=multiple,
        confirmation_token=_token(meeting, person, "confirm", dict(
            names={str(r["arrival"]): r["name"] for r in offered}, multiple=multiple)) if offered else "",
        leader_name=_name(view, leader["person"]) if leader else "",
        leader_reason=_leader_reason(leader), selection=selection, selection_rule=rule,
        wait_until=_wait_until(selection.get("until"), meeting),
        nominee_name=_name(view, selection["nominee"]) if selection.get("nominee") else "",
        may_close=_may_close(view, person) and not view.get("page_records", {}).get("ballot_waiting"), close_url=url + "?close=1",
        history=[dict(at=view["at"], strong="Meeting ended")] if view["phase"] == "CLOSED" else [],
        agenda_data=view.get("agenda_data"), agenda_url=reverse("board_meeting_agenda", args=[org, meeting.meeting_uuid]),
    ) | record_data


def _meeting_tab(context, requested, action="", business_link=False):
    if requested in ("attendance", "business", "commitments"):
        return requested
    if action:
        return "business" if action in (*meeting_vote_pages.ACTIONS, "take_motion", "close", "agenda_serve", "agenda_finish", "agenda_carry") else "attendance"
    if business_link:
        return "business"
    if context["phase"] in ("WAITING", "CLOSED"):
        return "business" if any(context.get(k) for k in ("current_motions", "settled_motions", "candidates", "agenda_data")) else "attendance"
    return "business" if context["own_state"] == "PRESENT" else "attendance"


def _tab_context(context, tab):
    root = context["meeting_url"]
    attendance = root + "?tab=attendance"
    business = root + "?tab=business"
    attendance_need = ""
    if any(r.get("can_here") or r.get("can_no") or r.get("can_next") for r in context.get("pending_reports", [])):
        attendance_need = "departure to check"
    elif context.get("offered"):
        attendance_need = "confirm presence"
    elif context["selection"].get("can_answer") or context["selection"].get("can_propose"):
        attendance_need = "choose a leader"
    elif context["active"] and context["own_state"] != "PRESENT":
        attendance_need = "your attendance"
    business_need = ""
    for motion in context.get("current_motions", []):
        vote = motion["vote"]
        commands = vote["commands"]
        if vote["phase"] == "VOTING" and ("check_vote" in commands or "check_count" in commands):
            business_need = "vote open"
        elif "check_cast" in commands or "finish_cast" in commands:
            business_need = "casting vote"
        elif "clear_motion" in commands or "question_motion" in commands:
            business_need = "clarity"
        elif "prepare_motion" in commands:
            business_need = "review motion"
    commitments = root + "?tab=commitments"
    url = {"attendance": attendance, "commitments": commitments}.get(tab, business)
    context.update(tab=tab, attendance_url=attendance, business_url=business, commitments_url=commitments,
                   meeting_url=url, refresh_url=url + "&seen=" + context["change_mark"],
                   close_url=business + "&close=1", attendance_need=attendance_need, business_need=business_need)


@meeting_page
@require_http_methods(["GET", "HEAD", "POST"])
def detail(request, org, meeting):
    organisation, person, row = _meeting_access(request, org, meeting)
    problem, results = "", []
    if request.method == "POST":
        # Each confirmation in a batch needs its own transaction.
        try:
            results = _press(row, person, request.POST)
        except meetings.Refused as exc:
            problem = str(exc)
        except discussion.DiscussionUnavailable:
            problem = "Check that you can still act at this meeting."
        except DatabaseError:
            problem = "The meeting could not be updated. Check the meeting again."
    # Explicit page refresh records work due under the existing service; the
    # change-check address does not establish a separate catch-up loop.
    if models.MeetingMotion.objects.filter(meeting=row).exists():
        try:
            cq.catch_up(credential=person.credential)
        except discussion.DiscussionUnavailable:
            raise Http404 from None
        except (discussion.DiscussionRefused, DatabaseError):
            if not problem:
                # The human press may already have committed: don't call this a failed press.
                catch_up_warning = "Due work could not be checked. Check the meeting again."
            else:
                catch_up_warning = ""
        else:
            catch_up_warning = ""
    else:
        catch_up_warning = ""
    motion = request.GET.get("motion") if request.method != "POST" and request.GET.get("tab") != "attendance" else None
    view, rule = _read(organisation, row, person, motion)
    context = _meeting_context(organisation, person, view, rule)
    context["catch_up_warning"] = catch_up_warning
    if problem and request.method == "POST" and request.POST.get("account"):
        current = (context.get("agenda_data") or {}).get("current")
        if current and str(current.pk) == request.POST.get("item") and context["phase"] == "OPEN":
            context["agenda_account"] = request.POST["account"]
        else:
            context["agenda_unsaved_account"] = request.POST["account"]
    vote_action = request.POST.get("action") if request.method == "POST" else ""
    tab = _meeting_tab(context, request.GET.get("tab"), vote_action,
                       bool(motion or request.GET.get("close") == "1"))
    _tab_context(context, tab)
    if tab == "commitments":
        context.update(service_work_pages.commitments(request, org, row.board, context.get("settled_motions", [])))
    if vote_action == "send_vote" and not problem:
        context["vote_sent"] = True
    checked = None
    checked_count = None
    checked_cast = None
    if vote_action == "check_vote" and request.POST.getlist("refresh_vote") == ["yes"]:
        context["draft_vote"] = meeting_vote_pages.CHOICES.get(request.POST.get("vote_choice"))
    elif vote_action == "check_vote":
        try:
            data = _read_token(row, person, "check_vote", _one_field(request.POST, "shown"))
            choice = _one_field(request.POST, "vote_choice")
            for motion_card in context.get("current_motions", []):
                vote = motion_card["vote"]
                if ([vote["motion"], *vote["commands"].get("check_vote", [])] == data[:-1]
                        and choice in dict(vote.get("choices", []))):
                    checked = (vote["motion"], dict(label=meeting_vote_pages.CHOICES[choice],
                               token=_token(row, person, "send_vote", [*data[:-1], choice, data[-1]])))
                    break
            if checked is None:
                raise meetings.Refused("Check the current vote before trying again.")
        except meetings.Refused as exc:
            problem = str(exc)
    if vote_action == "check_count":
        try:
            data = _read_token(row, person, "check_count", _one_field(request.POST, "shown"))
            for motion_card in context.get("current_motions", []):
                vote = motion_card["vote"]
                if [vote["motion"], *vote["commands"].get("check_count", [])] == data[:-1]:
                    checked_count = (vote["motion"], _token(row, person, "count_now", data))
                    break
            if checked_count is None:
                raise meetings.Refused("Check who can still answer before calling the count.")
        except meetings.Refused as exc:
            problem = str(exc)
    if vote_action == "check_cast":
        if request.POST.getlist("refresh_cast") == ["yes"]:
            context["draft_cast"] = meeting_vote_pages.CHOICES.get(request.POST.get("cast_choice"))
        else:
            try:
                data = _read_token(row, person, "check_cast", _one_field(request.POST, "shown"))
                choice = _one_field(request.POST, "cast_choice")
                for motion_card in context.get("current_motions", []):
                    vote = motion_card["vote"]
                    if ([vote["motion"], *vote["commands"].get("check_cast", [])] == data[:-1]
                            and choice in dict(vote.get("cast_choices", []))):
                        checked_cast = (vote["motion"], dict(label=meeting_vote_pages.CHOICES[choice],
                                        token=_token(row, person, "send_cast", [*data[:-1], choice, data[-1]])))
                        break
                if checked_cast is None:
                    raise meetings.Refused("Check the current casting vote before trying again.")
            except meetings.Refused as exc:
                problem = str(exc)
    for motion_card in context.get("current_motions", []):
        vote = motion_card["vote"]
        vote["tokens"] = {action: _token(row, person, action, [vote["motion"], *args, str(uuid4())])
                          for action, args in vote["commands"].items()}
        if checked and checked[0] == vote["motion"]:
            vote["checked"] = checked[1]
        if checked_cast and checked_cast[0] == vote["motion"]:
            vote["cast_checked"] = checked_cast[1]
        if checked_count and checked_count[0] == vote["motion"]:
            vote["count_checked"] = checked_count[1]
    if (vote_action in meeting_vote_pages.ACTIONS or vote_action == "close") and problem:
        problem = "Nothing changed by that press. " + problem
        if vote_action == "check_vote":
            context["draft_vote"] = meeting_vote_pages.CHOICES.get(request.POST.get("vote_choice"))
        elif vote_action == "check_cast":
            context["draft_cast"] = meeting_vote_pages.CHOICES.get(request.POST.get("cast_choice"))
        elif vote_action == "send_cast":
            try:
                data = _read_token(row, person, "send_cast", _one_field(request.POST, "shown"))
                context["draft_cast"] = meeting_vote_pages.CHOICES.get(data[-2])
            except meetings.Refused:
                pass
        elif vote_action == "send_vote":
            try:
                data = _read_token(row, person, "send_vote", _one_field(request.POST, "shown"))
                context["draft_vote"] = meeting_vote_pages.CHOICES.get(data[-2])
            except meetings.Refused:
                pass
    preview = tab == "business" and request.method != "POST" and request.GET.get("close") == "1" and context["may_close"]
    motion_preview = view.get("motion_preview")
    if motion and not motion_preview:
        problem = "This Suggestion is not available to take at this meeting."
    if motion_preview:
        motion_preview["token"] = _token(row, person, "motion", [
            str(motion_preview["thread"]), str(motion_preview["version"]), str(uuid4())])
    if request.method == "POST" and request.POST.get("action") in (
            "report", "departure_yes", "departure_no", "departure_here", "departure_next", "back", "take_motion"):
        if problem:
            problem = "Nothing changed. " + problem
        if request.POST.get("action") == "report" and (problem or request.POST.get("refresh") == "yes"):
            context.update(draft_reason=request.POST.get("reason", ""),
                           draft_arrival=request.POST.get("arrival", ""))
    seen = request.GET.get("seen")
    if request.method == "POST" and request.POST.get("refresh") == "yes":
        seen = request.POST.get("seen")
    context["motion_preview"] = motion_preview
    if context.get("report_options"):
        context["report_token"] = _token(row, person, "report", dict(
            mark=view["mark"], arrivals=[r["arrival"] for r in context["report_options"]]))
    if vote_action and not problem and not results and not any(request.POST.get(k) == "yes" for k in
            ("refresh", "refresh_vote", "refresh_cast")):
        context["press_message"] = {
            "here": "Your arrival was recorded.", "leave": "Your departure was recorded.",
            "back": "Your return was recorded.", "report": "Your report was recorded.",
            "departure_here": "Your answer was recorded.", "departure_yes": "Your answer was recorded.",
            "departure_no": "Your answer was recorded.", "departure_next": "The next trustee was asked.",
            "propose": "The name was put forward.", "answer": "Your answer was recorded.",
            "take_motion": "The motion was taken to this meeting.",
            "agenda_serve": "The item is on the table.",
            "agenda_finish": "The item was dealt with.",
            "agenda_carry": "The item was left for the next meeting.", "prepare_motion": "The motion was reviewed.",
            "clear_motion": "Your answer was recorded.", "question_motion": "Your question was recorded.",
            "withdraw_motion": "The motion was withdrawn.", "count_now": "The count was called.",
            "send_cast": "The casting vote was recorded.", "finish_cast": "The casting vote ended unused.",
            "close": "The meeting was closed.",
        }.get(vote_action, "")
        if vote_action == "take_motion" and context.get("agenda_data"):
            context["press_message"] = "The Suggestion was taken to this meeting."
        if vote_action == "agenda_finish" and any(
                str(item.pk) == request.POST.get("item")
                for item in (context.get("agenda_data") or {}).get("withdrawn_items", [])):
            context["press_message"] = "The withdrawn item was finished without a decision."
    context.update(problem=problem, results=results,
                   changed=bool(seen and seen != context["change_mark"]),
                   close_preview=preview,
                   close_token=_token(row, person, "close", view["mark"]) if preview else "")
    return render(request, "core/board_meeting.html", context,
                  status=409 if problem or any(not r["saved"] for r in results) else 200)


@meeting_page
@require_http_methods(["GET", "HEAD"])
def status(request, org, meeting):
    organisation, person, row = _meeting_access(request, org, meeting)
    view, rule = _read(organisation, row, person)
    return JsonResponse({"mark": _fingerprint(view, rule, person)})


class AgendaWordsForm(forms.Form):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    item = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput)
    title = forms.CharField(max_length=200)
    words = forms.CharField(label="A few words", required=False, max_length=2000,
                            widget=forms.Textarea(attrs={"rows": 3}))
    kind = forms.ChoiceField(choices=[("DISCUSSION", "Discussion"), ("NOTE", "Note"), ("DECISION", "Decision")])
    suggestion = forms.UUIDField(required=False, widget=forms.Select)

    def __init__(self, *args, choices, selected_kind=None, **kwargs):
        super().__init__(*args, label_suffix="", **kwargs)
        if selected_kind:
            self.fields["kind"].widget = forms.HiddenInput()
            if selected_kind != "DECISION":
                self.fields["suggestion"].widget = forms.HiddenInput()
        self.fields["suggestion"].widget.choices = [("", "Choose a Suggestion")] + [
            (str(row["thread"]), row["title"]) for row in choices]


@meeting_page
@require_http_methods(["GET", "HEAD", "POST"])
def agenda(request, org, meeting):
    from core import meeting_agenda as business
    organisation, person, board, trustee, _ = _access(request, org)
    row = get_object_or_404(models.BoardMeeting, board=board, meeting_uuid=meeting)
    at = database_now()
    phase = meetings._phase(row, at)
    try:
        data = business.read(row, person, at, phase)
    except meetings.Refused:
        raise Http404 from None
    if data is None:
        raise Http404
    problem = ""
    form = None
    pending = {}
    url = reverse("board_meeting_agenda", args=[org, meeting])
    if request.method == "POST":
        posted = request.POST
        try:
            action = _one_field(posted, "action")
            if action in ("add", "edit", "remove", "up", "down", "import", "import_request", "answer") and not data["preparing"]:
                raise meetings.Refused("The meeting has opened. Your words were not saved." if at >= row.starts_at
                                       else "The preparation of this meeting has ended.")
            if action in ("add", "edit"):
                form = AgendaWordsForm(posted, choices=data["choices"], selected_kind=posted.get("kind") if action == "add" else None)
                if not form.is_valid():
                    raise meetings.Refused("Check the words and kind of business.")
                f = form.cleaned_data
                business.prepare(row, person, f["revision"], action, item_id=f["item"],
                                 title=f["title"], words=f["words"], kind=f["kind"], suggestion=f["suggestion"])
            elif action in ("remove", "up", "down"):
                business.prepare(row, person, int(_one_field(posted, "revision")), action,
                                 item_id=_number(_one_field(posted, "item")))
            elif action == "import":
                business.import_item(row, person, int(_one_field(posted, "revision")), _number(_one_field(posted, "item")))
            elif action == "import_request":
                business.import_request(row, person, int(_one_field(posted, "revision")), _number(_one_field(posted, "item")))
            elif action == "ask":
                business.ask(row, person, UUID(_one_field(posted, "key")), _one_field(posted, "title"), _one_field(posted, "words"))
            elif action == "answer":
                choice = _one_field(posted, "answer_choice")
                if choice not in ("yes", "no"):
                    raise meetings.Refused("Choose whether to add this item.")
                business.answer(row, person, _number(_one_field(posted, "request")), choice == "yes", _one_field(posted, "answer"))
            elif action == "acknowledge":
                business.acknowledge(row, person, _number(_one_field(posted, "request")))
            else:
                raise meetings.Refused(business.CHANGED)
        except (meetings.Refused, discussion.DiscussionUnavailable, DatabaseError, ValueError) as exc:
            problem = str(exc) if isinstance(exc, meetings.Refused) else "Nothing changed. Check the business again."
            pending = dict(title=posted.get("title", ""), words=posted.get("words", ""), answer=posted.get("answer", ""),
                           request=posted.get("request"), key=posted.get("key", ""))
        else:
            response = HttpResponseRedirect(url)
            response.status_code = 303
            return response
        at = database_now()
        phase = meetings._phase(row, at)
        try:
            data = business.read(row, person, at, phase)
        except meetings.Refused:
            raise Http404 from None
    edit = next((i for i in data["items"] if str(i.pk) == request.GET.get("edit") and i.kind != "DECLARATIONS"), None)
    selected_kind = request.GET.get("kind")
    if selected_kind not in ("DISCUSSION", "NOTE", "DECISION"):
        selected_kind = None
    if form is None:
        initial = dict(revision=data["agenda"].revision, kind=selected_kind or "DISCUSSION")
        if edit:
            initial.update(item=edit.pk, title=edit.title, words=edit.words, kind=edit.kind, suggestion=edit.suggestion)
        form = AgendaWordsForm(initial=initial, choices=data["choices"], selected_kind=selected_kind if not edit else None)
    elif problem:
        # Keep the submitted words, but require a deliberate fresh press against the latest list.
        values = form.data.copy()
        values["revision"] = data["agenda"].revision
        form = AgendaWordsForm(values, choices=data["choices"], selected_kind=values.get("kind") if values.get("action") == "add" else None)
    suggestion_start_url = ""
    if trustee and data["preparer"] and form["kind"].value() == "DECISION":
        suggestion_start_url = meeting_page_records._suggestion_start(organisation, row, person)
    if trustee and not data["preparing"]:
        full_view, _ = _read(organisation, row, person)
        _agenda_results(data, full_view["page_records"].get("settled_motions", []))
    return render(request, "core/board_meeting_agenda.html", _context(organisation) | dict(
        business=data, phase=phase, meeting=row, when=_when(row), agenda_url=url,
        meeting_url=_meeting_url(org, row) + "?tab=business" if trustee else "",
        form=form, edit=edit or (form["item"].value() and data["preparer"]), show_add_form=bool(selected_kind or request.method == "POST" and form.is_bound),
        problem=problem, pending=pending, reader_id=person.pk, suggestion_start_url=suggestion_start_url,
        ask_key=pending.get("key") or uuid4()), status=409 if problem else 200)
