"""Call authority, privacy and the immutable schedule."""
from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch

from django.db import DatabaseError, transaction
from django.test import TransactionTestCase, override_settings

from core import board_meetings as meetings, models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import circle_commands, cq
from src.intevia.services.clock import database_now
from tests import cq_authority_support as seats, test_cq_clarity as clarity, test_law_acts as law
from tests.cq_settings_support import record_outside_answer


def board(size=3, chairs=(), vice=(), offices=(), *, clarity_on=True):
    lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=size)
    circle = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
    people = [founder] + [seats.seat_trustee(lo, founder, circle, n) for n in range(1, size)]
    seats.appoint_board_chairs(lo, founder, *(people[i] for i in chairs))
    if vice:
        seats.appoint_board_chairs(lo, founder, *(people[i] for i in vice), code="VICE_CHAIR")
    for code, index in offices:
        seats.appoint_board_chairs(lo, founder, people[index], code=code)
    scope = dict(credential=founder.credential, organism_uuid=lo.organism_id)
    record_outside_answer(lo.organism_id)
    cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True, "clarity_stage": clarity_on})
    circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
    return lo, people


def legacy_call(*args, **kwargs):
    # A pre-609 meeting has no prepared list. Preserve that fixture without rewinding migrations.
    with patch("core.meeting_agenda.initialise"):
        return meetings.call(*args, **kwargs)


def called(size=3, chairs=(1,), vice=(), offices=(), *, clarity_on=True, prepared=False):
    lo, people = board(size, chairs, vice, offices, clarity_on=clarity_on)
    call = meetings.call if prepared else legacy_call
    m = call(lo, people[chairs[0] if chairs else 0], uuid4(), "Budget", database_now()+timedelta(minutes=10))
    return m, people


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class Call(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands

    def test_duplicate(self):
        """Two connections calling at once create one neutral active Event and changed details cannot replay it."""
        lo, (a, b, c) = board()
        start, key = database_now()+timedelta(hours=1), uuid4()

        def press():
            return meetings.call(lo, a, key, "Saturday opening", start, zone="Europe/London", place="Room 4")

        row, other = self.race(press, press)
        self.assertEqual(row.pk, other.result().pk)
        self.assertEqual((row.event.title, row.event.description, row.event.state), ("Board meeting", "", "active"))
        self.assertEqual(models.Event.objects.filter(event_id__startswith="board-meeting:").count(), 1)
        with self.assertRaises(meetings.Refused):
            meetings.call(lo, a, key, "Another title", start)
        with self.assertRaises(meetings.Refused):
            meetings.call(lo, b, uuid4(), "Another", start)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.BoardMeeting.objects.filter(pk=row.pk).update(starts_at=start+timedelta(hours=1))
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.Event.objects.filter(pk=row.event_id).update(description="Room 4")
        self.assertEqual(meetings.snapshot(row, b)["phase"], "WAITING")
        with self.assertRaises(meetings.Refused):
            meetings.say_here(row, a)
        meetings.cancel(row, a)
        self.assertEqual(meetings.snapshot(row, a)["phase"], "CLOSED")

    def test_chair(self):
        """A Chair displaces the Coordinator and gathering confers no right to close before the scheduled start."""
        m, (a, b, c) = called()
        lo = m.board.parent_organism
        with self.assertRaises(meetings.Refused):
            meetings.call(lo, a, uuid4(), "Another", m.starts_at)
        with self.assertRaisesRegex(DatabaseError, "caller"), transaction.atomic():
            models.BoardMeeting.objects.create(meeting_uuid=uuid4(), event=m.event, board=m.board, called_by=a,
                                               title="Another", starts_at=m.starts_at, zone="UTC")
        self.assertEqual(meetings.snapshot(m, b)["phase"], "GATHERING")
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.BoardMeetingClose.objects.create(meeting=m, closed_by=b)
        advance_to(m.starts_at)
        self.assertEqual(meetings.snapshot(m, b)["phase"], "OPEN")

    def test_other_board(self):
        """A trustee on another Board cannot see private arrangements or check in, even by direct insert."""
        m, people = called()
        _, (outsider, _, _) = board()
        self.assertEqual(meetings.meetings_for(m.board.parent_organism, people[2]), [m])
        with self.assertRaises(meetings.Refused):
            meetings.meetings_for(m.board.parent_organism, outsider)
        with self.assertRaises(meetings.Refused):
            meetings.snapshot(m, outsider)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.BoardMeetingHere.objects.create(meeting=m, identity=outsider)
