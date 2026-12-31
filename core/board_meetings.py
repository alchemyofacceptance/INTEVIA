"""One neutral Event and one private Board record per call. No vote route."""
import json
from datetime import timedelta
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils.timezone import is_naive

from core import meeting_rules as rules, models
from core.meeting_rules import Refused
from src.intevia.services import contribution_authority, event_attendance_service as attendance, event_service
from src.intevia.services.clock import database_now
from src.intevia.services.discussion import _rows
from src.intevia.services.person_names import board_names
from src.intevia.services.organism_command_support import _lock_registered_organism

REFERENCE = "board-meeting:v1"
CHANGED = "The meeting has changed. Check the names again."


def _one(sql, *args):
    return _rows("SELECT " + sql + " AS answer", list(args))[0]["answer"]


def _caller(board, person):
    return _one("public.meeting_caller(%s,%s,public.intevia_clock_instant())", board.pk, person.pk)


class _Calling(contribution_authority.ContributionAuthority):
    def __init__(self, board, person, name):
        self.board, self.person, self.name = board, person, name

    def evaluate(self, *, identity, action, target, timestamp):
        named = target if isinstance(target, str) else getattr(target, "event_id", None)
        if (identity.pk != self.person.credential_id or named != self.name
                or action not in ("create_event", "publish_event", "activate_event")
                or not _caller(self.board, self.person)):
            raise contribution_authority.NotAuthorised("Only the caller can create this meeting.")
        return self.person, f"{REFERENCE}:called:{self.name}"


@transaction.atomic
def call(lo, person, key, title, starts_at, *, zone="UTC", place=""):
    """A request UUID binds the caller, Board, time and private arrangements."""
    _lock_registered_organism("default", lo.organism_id)
    board, _ = rules.board_for(lo, person)
    if not _caller(board, person):
        raise Refused("Only the Chair, or the Organisation Coordinator if the office is vacant, can call a meeting.")
    try:
        ZoneInfo(zone)
        uid = uuid5(lo.organism_id, "board-meeting:" + str(UUID(str(key))))
    except (ZoneInfoNotFoundError, ValueError, TypeError) as error:
        raise Refused("Check the time zone and request.") from error
    data = dict(board=board, called_by=person, title=title.strip(), starts_at=starts_at, place=place.strip(), zone=zone)
    if is_naive(starts_at) or not data["title"] or len(title) > 200 or len(place) > 500 or len(zone) > 80:
        raise Refused("Check the title, time and joining details.")
    kept = models.BoardMeeting.objects.filter(meeting_uuid=uid).first()
    if kept:
        if any(getattr(kept, field) != value for field, value in data.items()):
            raise Refused("These details differ from the first call.")
        return kept
    if starts_at <= database_now():
        raise Refused("Choose a future time.")
    name = "board-meeting:" + str(uid)
    writer = event_service.EventService(authority=_Calling(board, person, name))
    event = writer.create_event(identity=person.credential, event_id=name, title="Board meeting",
                                evidence_reference=f"{REFERENCE}:called:{uid}")
    for action in ("publish_event", "activate_event"):
        writer.transition_event(identity=person.credential, event_id=name, command=action)
    row = models.BoardMeeting.objects.create(meeting_uuid=uid, event=event, **data)
    row.refresh_from_db()
    from core import meeting_agenda
    meeting_agenda.initialise(row, person)
    return row


def _locked(meeting, person=None):
    """Acquire in organisation, meeting, Event order and return fresh instances."""
    lo = models.BoardMeeting.objects.select_related("board__parent_organism").get(pk=meeting.pk).board.parent_organism
    _lock_registered_organism("default", lo.organism_id)
    row = models.BoardMeeting.objects.select_for_update().get(pk=meeting.pk)
    row.event = models.Event.objects.select_for_update().get(pk=row.event_id)
    from core import meeting_leader
    if person is not None and not _one("public.meeting_trustee(%s,%s,public.intevia_clock_instant())",
                                       row.board_id, person.pk):
        raise Refused("Only a current trustee can do that.")
    meeting_leader.ensure_order(row, lo)
    return row


def _phase(m, t):
    return _one("public.meeting_phase(%s,%s)", m.pk, t)


def _roster(m, t):
    return json.loads(_one("public.meeting_roster(%s,%s)::text", m.pk, t))


def _open(m):
    if _phase(m, database_now()) not in ("GATHERING", "OPEN") or m.event.state != "active":
        raise Refused("Attendance opens thirty minutes before the meeting and stops when it ends.")


def _freeze(m):
    row = models.BoardMeetingClose.objects.create(meeting=m)
    row.refresh_from_db()
    return row


@transaction.atomic
def meetings_for(lo, person):
    """Authorise before disclosing even a private title."""
    _lock_registered_organism("default", lo.organism_id)
    board, _ = rules.board_for(lo, person)
    if not _one("public.meeting_trustee(%s,%s,public.intevia_clock_instant())", board.pk, person.pk):
        raise Refused("Only a trustee can see the Board’s meetings.")
    return list(models.BoardMeeting.objects.filter(board=board).order_by("-starts_at", "-pk"))


@transaction.atomic
def snapshot(meeting, person):
    """One clock cut, including the original closing list on any later visit."""
    from core import meeting_leader
    m = _locked(meeting, person)
    t = database_now()
    phase = _phase(m, t)
    if phase == "CLOSED":
        end = models.BoardMeetingClose.objects.filter(meeting=m).first() or _freeze(m)
        selection = dict(state="CLOSED", phase=phase, leader=end.snapshot["leader"],
                         present=end.snapshot["present"], mark=None, can_propose=False, can_answer=False)
        return dict(end.snapshot, phase=phase, at=end.closed_at, waiting=[], mark=None, selection=selection,
                    names=board_names(end.snapshot["seats"], organisation=m.board.parent_organism_id), meeting=m, mine=None, can_confirm=[])
    roster = _roster(m, t)
    waiting = list(models.BoardMeetingHere.objects.filter(meeting=m, gone_at=None, confirmed_at=None)
                   .order_by("pk").values_list("pk", "identity_id"))
    waiting = [(key, who) for key, who in waiting if _one("public.meeting_trustee(%s,%s,%s)", m.board_id, who, t)]
    choices = [key for key, who in waiting if _one("public.meeting_witness(%s,%s,%s,%s)", m.pk, person.pk, who, t)]
    mine = models.BoardMeetingHere.objects.filter(meeting=m, identity=person).order_by("-pk").first()
    from core import meeting_departures
    departures = meeting_departures.at(m, person, t, roster)
    return dict(roster, phase=phase, at=t, waiting=waiting, departures=departures,
                mark=rules.digest([m.pk, phase, roster, waiting, departures["revision"]]),
                names=board_names(roster["seats"], organisation=m.board.parent_organism_id), meeting=m, mine=mine, can_confirm=choices,
                selection=meeting_leader.at(m, person, t, roster["present"]))


@transaction.atomic
def close(meeting, person, mark):
    m = _locked(meeting, person)
    view = snapshot(m, person)
    if models.MeetingMotion.objects.filter(meeting=m).exists() and _one(
            "EXISTS(SELECT FROM public.meeting_current x JOIN public.cq_phases h USING(thread_uuid) "
            "WHERE x.meeting_id=%s AND h.phase='VOTING')", m.pk):
        raise Refused("Finish this vote before closing the meeting.")
    if view["phase"] != "OPEN" or view["mark"] != mark or (view["leader"] or {}).get("person") != person.pk:
        raise Refused(CHANGED)
    row = models.BoardMeetingClose.objects.create(meeting=m, closed_by=person)
    row.refresh_from_db()
    if any(row.snapshot[key] != view[key] for key in row.snapshot):
        raise Refused(CHANGED)
    return row


@transaction.atomic
def cancel(meeting, person):
    m = _locked(meeting)
    if not _caller(m.board, person) or _phase(m, database_now()) != "WAITING":
        raise Refused("Only the caller can cancel before gathering.")
    row = models.BoardMeetingClose.objects.create(meeting=m, closed_by=person)
    row.refresh_from_db()
    return row


@transaction.atomic
def say_here(meeting, person, *, after=None):
    m = _locked(meeting, person)
    _open(m)
    last = models.BoardMeetingHere.objects.filter(meeting=m, identity=person).order_by("-pk").first()
    if last and not last.gone_at:
        _one("public.meeting_activity(%s,%s)", m.pk, person.pk)
        return last
    if (last and last.pk) != after:
        raise Refused(CHANGED)
    row = models.BoardMeetingHere.objects.create(meeting=m, identity=person)
    row.refresh_from_db()
    return row


@transaction.atomic
def leave(meeting, person, arrival):
    m = _locked(meeting, person)
    _open(m)
    if not models.BoardMeetingHere.objects.filter(pk=arrival, meeting=m, identity=person, gone_at=None).update(left_by=person):
        raise Refused(CHANGED)
    return models.BoardMeetingHere.objects.get(pk=arrival)


def _may(m, person, subject):
    return _one("public.meeting_witness(%s,%s,%s,public.intevia_clock_instant())", m.pk, person.pk, subject.pk)


class _Confirming:
    def __init__(self, arrival):
        self.arrival = arrival

    def authorise(self, *, identity, action, target, timestamp):
        m = self.arrival.meeting
        if (action == "record_attendance" and target.event.pk == m.event_id
                and target.origin == models.EventAttendance.Origin.GOVERNED_WALK_IN
                and target.subject.pk == self.arrival.identity_id and _may(m, identity, target.subject)):
            return f"{REFERENCE}:confirmed:{m.meeting_uuid}"
        return None


@transaction.atomic
def confirm(meeting, person, arrival):
    m = _locked(meeting, person)
    _open(m)
    row = models.BoardMeetingHere.objects.filter(meeting=m, pk=arrival, gone_at=None).first()
    if not row or row.confirmed_at or not _may(m, person, row.identity):
        raise Refused(CHANGED)
    receipt = models.EventAttendance.objects.select_for_update().filter(event=m.event, subject=row.identity).first()
    if receipt is None:
        name = uuid5(m.meeting_uuid, "present:" + str(row.identity.identity_id))
        service = attendance.EventAttendanceService(authority=attendance.EventAttendanceAuthority(_Confirming(row)))
        service.record_attendance(
            identity=person.credential, attendance_id="board-meeting:" + str(name), event_id=m.event.event_id,
            subject=row.identity, origin=models.EventAttendance.Origin.GOVERNED_WALK_IN, idempotency_key=str(name),
            evidence=[attendance.AttendanceEvidence(reference=f"{REFERENCE}:here:{row.pk}",
                                                    evidence_type="confirmed_at_the_meeting", provenance=REFERENCE)],
            walk_in_eligibility=attendance.WalkInEligibility(
                basis_reference=f"{REFERENCE}:seated-and-here:{m.meeting_uuid}"))
        receipt = models.EventAttendance.objects.get(event=m.event, subject=row.identity)
    if receipt.status != "present":
        raise Refused("This attendance has been voided.")
    if not models.BoardMeetingHere.objects.filter(pk=row.pk, confirmed_at=None, gone_at=None).update(
            attendance=receipt, confirmed_by=person):
        raise Refused(CHANGED)
    row.refresh_from_db()
    return row


def confirm_selected(meeting, person, arrivals):
    """Each receipt stands on its own. Pass only the primary keys actually displayed."""
    from django.db import DatabaseError
    view = snapshot(meeting, person)
    waiting = dict(view["waiting"])
    results = []
    for key in dict.fromkeys(arrivals):
        who = waiting.get(key)
        name = view["names"].get(who)
        if who is None:
            results.append(dict(arrival=key, name=None, saved=False))
            continue
        try:
            saved = confirm(meeting, person, key)
        except (Refused, DatabaseError, attendance.EventAttendanceError):
            results.append(dict(arrival=key, name=name, saved=False))
        else:
            results.append(dict(arrival=saved.pk, name=name, saved=True))
    return results
