"""A claim, a governed Event receipt and a current presence are different facts."""
from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings

from core import board_meetings as meetings, models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import event_attendance_service as attendance
from tests import test_cq_clarity as clarity
from tests.test_board_meeting_called import called


def gather(m, people):
    return [meetings.say_here(m, p) for p in people]


def together(m, people):
    arrivals = gather(m, people)
    meetings.confirm(m, people[0], arrivals[1].pk)
    for idx, row in enumerate(arrivals):
        if idx != 1:
            meetings.confirm(m, people[1], row.pk)
    advance_to(m.starts_at)
    return arrivals


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class Presence(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands

    def test_return(self):
        """A voluntary return needs a new witness, keeps one Event receipt and rejects stale departure presses."""
        m, (a, b, c) = called()
        x, y, z = gather(m, (a, b, c))
        self.assertEqual(meetings.snapshot(m, b)["present"], [])
        with self.assertRaises(meetings.Refused):
            meetings.confirm(m, b, y.pk)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.BoardMeetingHere.objects.filter(pk=y.pk).update(confirmed_by=b)
        meetings.confirm(m, a, y.pk)
        with self.assertRaises(meetings.Refused):
            meetings.confirm(m, a, z.pk)
        first = meetings.confirm(m, b, x.pk)
        meetings.leave(m, a, x.pk)
        with self.assertRaises(meetings.Refused):
            meetings.say_here(m, a)
        new = meetings.say_here(m, a, after=x.pk)
        self.assertEqual(meetings.snapshot(m, a)["present"], [b.pk])
        with self.assertRaises(meetings.Refused):
            meetings.leave(m, a, x.pk)
        with self.assertRaises(meetings.Refused):
            meetings.confirm(m, b, x.pk)
        again = meetings.confirm(m, b, new.pk)
        self.assertEqual(first.attendance_id, again.attendance_id)
        self.assertEqual(meetings.snapshot(m, a)["present"], sorted([a.pk, b.pk]))

    def test_partial(self):
        """A forced failure on the second interval rolls back that Event write alone and reports each displayed arrival."""
        m, (a, b, c) = called()
        x, y, z = gather(m, (a, b, c))
        meetings.confirm(m, a, y.pk)
        with connection.cursor() as cur:
            cur.execute(f"""ALTER TABLE public.core_boardmeetinghere ADD CONSTRAINT fail_second_arrival
                CHECK (id <> {z.pk} OR confirmed_at IS NULL)""")
        try:
            results = meetings.confirm_selected(m, b, [x.pk, z.pk])
            self.assertEqual([(r["arrival"], r["saved"]) for r in results], [(x.pk, True), (z.pk, False)])
            self.assertTrue(all(r["name"] for r in results))
            self.assertFalse(models.EventAttendance.objects.filter(event=m.event, subject=c).exists())
            self.assertTrue(models.EventAttendance.objects.filter(event=m.event, subject=a).exists())
        finally:
            with connection.cursor() as cur:
                cur.execute("ALTER TABLE public.core_boardmeetinghere DROP CONSTRAINT fail_second_arrival")
        self.assertTrue(meetings.confirm(m, b, z.pk).confirmed_at)

    def test_close_first(self):
        """Closing before a concurrent confirmation or late departure freezes the original list and prevents a split receipt."""
        m, (a, b, c) = called()
        x, y, z = gather(m, (a, b, c))
        meetings.confirm(m, a, y.pk)
        meetings.confirm(m, b, x.pk)
        advance_to(m.starts_at)
        view = meetings.snapshot(m, a)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.BoardMeetingClose.objects.create(meeting=m, closed_by=a)
        end, other = self.race(lambda: meetings.close(m, b, view["mark"]), lambda: meetings.confirm(m, b, z.pk))
        with self.assertRaises(meetings.Refused):
            other.result()
        self.assertFalse(models.EventAttendance.objects.filter(event=m.event, subject=c).exists())
        with self.assertRaises(meetings.Refused):
            meetings.leave(m, a, x.pk)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.BoardMeetingHere.objects.filter(pk=x.pk).update(left_by=a)
        self.assertEqual(end.snapshot["present"], sorted([a.pk, b.pk]))
        self.assertEqual(meetings.snapshot(m, a)["present"], end.snapshot["present"])

    def test_leave_first(self):
        """A competing departure changes the closing list and the leader must see it again."""
        m, people = called()
        a, b, c = people
        x, y, z = together(m, people)
        view = meetings.snapshot(m, b)
        _, other = self.race(lambda: meetings.leave(m, c, z.pk), lambda: meetings.close(m, b, view["mark"]))
        with self.assertRaises(meetings.Refused):
            other.result()
        self.assertEqual(meetings.snapshot(m, b)["phase"], "OPEN")

    def test_end(self):
        """The hard end uses the scheduled cut and an Event void removes evidence of presence."""
        m, people = called()
        a, b, c = people
        x, y, z = together(m, people)
        receipt = models.EventAttendance.objects.get(event=m.event, subject=c)

        class Correct:
            def authorise(self, **kwargs):
                return "meeting-test:correction"

        writer = attendance.EventAttendanceService(authority=attendance.EventAttendanceAuthority(Correct()))
        writer.void_attendance(identity=b.credential, attendance_id=receipt.attendance_id, rationale="Wrong name",
            evidence=[attendance.AttendanceEvidence("correction", "correction", "meeting")], idempotency_key=str(uuid4()))
        self.assertNotIn(c.pk, meetings.snapshot(m, a)["present"])
        advance_to(m.starts_at + timedelta(hours=13))
        end = meetings.snapshot(m, a)
        self.assertEqual((end["phase"], end["at"]), ("CLOSED", m.starts_at + timedelta(hours=12)))
        with self.assertRaises(meetings.Refused):
            meetings.leave(m, b, y.pk)
