"""Direction 539. A report alone cannot change who is here."""
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.test import TransactionTestCase, override_settings

from core import board_meetings as meet, meeting_departures as dep
from intevia.test_postgresql_backend.clock import advance_to
from tests import test_cq_clarity as clarity
from tests.test_board_meeting import together
from tests.test_board_meeting_called import called


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Departures(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands

    def test_minute_and_return(self):
        """Only the asked trustee can end the interval at one minute and only the subject can restore it."""
        m, (a, b, c) = called()
        x, y, z = together(m, (a, b, c))
        old = meet.snapshot(m, b)
        r = dep.report(m, b, x.pk, "Connection lost")
        self.assertEqual(r.asked_id, z.pk)
        for who in (a, b, c):
            view = meet.snapshot(m, who)
            self.assertNotEqual(view["mark"], old["mark"])
            self.assertEqual(view["present"], old["present"])
            self.assertEqual(view["departures"]["pending"][0]["asked"], c.pk)
        advance_to(r.recorded+timedelta(seconds=59))
        with self.assertRaises(DatabaseError), transaction.atomic():
            dep.Step.objects.create(arrival=x, previous=r, actor=c, action="YES")
        advance_to(r.recorded+timedelta(minutes=1))
        for who in (a, b):
            with self.assertRaises(DatabaseError), transaction.atomic():
                dep.Step.objects.create(arrival=x, previous=r, actor=who, action="YES")
        yes = dep.answer(m, c, r.pk, True)
        view = meet.snapshot(m, a)
        self.assertNotIn(a.pk, view["present"])
        self.assertEqual(view["departures"]["back"], yes.pk)
        with self.assertRaises(meet.Refused):
            dep.back(m, c, yes.pk)
        dep.back(m, a, yes.pk)
        again = meet.snapshot(m, a)
        self.assertIn(a.pk, again["present"])
        x.refresh_from_db()
        self.assertEqual((x.gone_at, x.left_by_id), (yes.recorded, c.pk))
        self.assertEqual(again["mine"].attendance_id, x.attendance_id)
        with self.assertRaises(meet.Refused):
            dep.back(m, a, yes.pk)

    def test_no_and_here(self):
        """An immediate No, still here, or another act ends the invitation permanently."""
        m, (a, b, c) = called()
        x, y, z = together(m, (a, b, c))
        r = dep.report(m, b, x.pk, "Lost")
        no = dep.answer(m, c, r.pk, False)
        with self.assertRaises(DatabaseError), transaction.atomic():
            dep.Step.objects.filter(pk=no.pk).update(action="YES")
        self.assertEqual(no.action, "NO")
        r = dep.report(m, b, x.pk, "Lost again")
        dep.still_here(m, a, r.pk)
        with self.assertRaises(meet.Refused):
            dep.answer(m, c, r.pk, False)
        r = dep.report(m, b, x.pk, "No sound")
        meet.say_here(m, a)
        self.assertEqual(dep.Step.objects.get(previous=r).action, "HERE")
        self.assertIn(a.pk, meet.snapshot(m, a)["present"])

    def test_leader(self):
        """A lost leader can be reported by a peer and resumes on return."""
        m, (a, b, c) = called(vice=(2,))
        x, y, z = together(m, (a, b, c))
        r = dep.report(m, a, y.pk, "Disconnected")
        advance_to(r.recorded+timedelta(minutes=1))
        yes = dep.answer(m, c, r.pk, True)
        self.assertEqual(meet.snapshot(m, a)["leader"]["person"], c.pk)
        dep.back(m, b, yes.pk)
        self.assertEqual(meet.snapshot(m, a)["leader"]["person"], b.pk)

    def test_wrong_report(self):
        """Direct reports require the proper pair, a single line and an independent witness."""
        m, (a, b, c) = called()
        x, y, z = together(m, (a, b, c))
        for actor, subject, reason in ((a, z, "lost"), (b, y, "lost"), (b, x, "  "), (b, x, "a\nb")):
            with self.assertRaises(DatabaseError), transaction.atomic():
                dep.Step.objects.create(arrival=subject, actor=actor, action="REPORT", reason=reason)
        meet.leave(m, c, z.pk)
        with self.assertRaisesRegex(meet.Refused, "Nobody here"):
            dep.report(m, b, x.pk, "lost")
        self.assertFalse(dep.Step.objects.exists())

    def test_witnesses(self):
        """Office priority, silence and departure move the invitation once and revoke stale replies."""
        m, people = called(6, vice=(3,), offices=(("SECRETARY", 4), ("TREASURER", 5)))
        a, b, c, d, e, f = people
        rows = together(m, people)
        r = dep.report(m, b, rows[2].pk, "Lost")
        self.assertEqual(r.asked.identity_id, e.pk)
        advance_to(r.recorded+timedelta(seconds=119))
        with self.assertRaises(meet.Refused):
            dep.ask_next(m, b, r.pk)
        advance_to(r.recorded+timedelta(minutes=2))
        n = dep.ask_next(m, b, r.pk)
        self.assertEqual(n.asked.identity_id, d.pk)
        with self.assertRaises(meet.Refused):
            dep.answer(m, e, r.pk, True)
        meet.leave(m, d, rows[3].pk)
        n = dep.ask_next(m, b, n.pk)
        self.assertEqual(n.asked.identity_id, f.pk)
        meet.leave(m, f, rows[5].pk)
        self.assertEqual(dep.ask_next(m, b, n.pk).asked.identity_id, a.pk)

    def test_race(self):
        """A committed still-here beats a concurrent Yes on a separate backend."""
        m, (a, b, c) = called()
        x, y, z = together(m, (a, b, c))
        r = dep.report(m, b, x.pk, "Lost")
        advance_to(r.recorded+timedelta(minutes=1))
        _, other = self.race(lambda: dep.still_here(m, a, r.pk), lambda: dep.answer(m, c, r.pk, True))
        with self.assertRaises(meet.Refused):
            other.result()
        self.assertIn(a.pk, meet.snapshot(m, a)["present"])

    def test_close(self):
        """Closing settles a waiting report without subtracting anyone from the frozen list."""
        m, (a, b, c) = called()
        x, y, z = together(m, (a, b, c))
        r = dep.report(m, b, x.pk, "Lost")
        end = meet.close(m, b, meet.snapshot(m, b)["mark"])
        self.assertIn(a.pk, end.snapshot["present"])
        self.assertEqual(dep.Step.objects.get(previous=r).action, "CLOSED")

    def test_another_action(self):
        """Choosing to report the missing leader cancels the initiator’s own pending report."""
        m, (a, b, c) = called()
        x, y, z = together(m, (a, b, c))
        first = dep.report(m, b, x.pk, "Screen frozen")
        second = dep.report(m, a, y.pk, "Disconnected")
        self.assertEqual(dep.Step.objects.get(previous=first).action, "HERE")
        view = meet.snapshot(m, c)["departures"]
        self.assertEqual([p["invitation"] for p in view["pending"]], [second.pk])
        meet.leave(m, b, y.pk)
        self.assertEqual(dep.Step.objects.get(previous=second).action, "LEFT")

    def test_service_order(self):
        """Absent officers are skipped and continuous service orders the other trustees."""
        m, people = called(5, vice=(4,))
        rows = together(m, people)
        meet.leave(m, people[4], rows[4].pk)
        first = dep.report(m, people[1], rows[3].pk, "Lost")
        self.assertEqual(first.asked_id, rows[0].pk)
        meet.leave(m, people[0], rows[0].pk)
        second = dep.ask_next(m, people[1], first.pk)
        self.assertEqual(second.asked_id, rows[2].pk)
        meet.leave(m, people[2], rows[2].pk)
        with self.assertRaisesRegex(meet.Refused, "Nobody here"):
            dep.ask_next(m, people[1], second.pk)
        self.assertIn(people[3].pk, meet.snapshot(m, people[1])["present"])

    def test_answer_stands(self):
        """Leaving after a leadership answer preserves it and only a fresh presence allows another choice."""
        from core import meeting_leader as leaders
        from tests.test_who_leads_the_meeting import nominate
        m, people = called(4, chairs=())
        a, b, c, d = people
        rows = together(m, people)
        proposal = nominate(m, a, b)
        vote = leaders.answer(m, c, proposal.pk, True)
        leaders.answer(m, a, proposal.pk, True)
        leaders.answer(m, b, proposal.pk, True)
        r = dep.report(m, b, rows[2].pk, "Gone")
        advance_to(r.recorded+timedelta(minutes=1))
        yes = dep.answer(m, r.asked.identity, r.pk, True)
        vote.refresh_from_db()
        self.assertTrue(vote.yes)
        new = nominate(m, a, b)
        with self.assertRaises(DatabaseError), transaction.atomic():
            type(vote).objects.create(nomination=new, trustee=c, yes=True)
        dep.back(m, c, yes.pk)
        current = nominate(m, a, b)
        self.assertTrue(leaders.answer(m, c, current.pk, True).yes)
