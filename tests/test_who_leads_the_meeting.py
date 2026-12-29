"""A choice gives no office and cannot be recovered after its electorate changes."""
from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.test import TransactionTestCase, override_settings, SimpleTestCase

from core import board_meetings as meetings, meeting_leader as leaders, meeting_rules as rules, models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services.clock import database_now
from tests import test_cq_clarity as clarity, test_board_without_a_chair as election
from tests.test_board_meeting import gather, together
from tests.test_board_meeting_called import called
from tests.test_meeting_rules import lines

LATE = "if the Chair is not present within fifteen minutes after the time appointed for the meeting"
VICE = "the Vice Chair shall chair the meeting"
CHOOSE = "the trustees present may choose one of their number to chair the meeting"


def record(m, a, b, words):
    lo, now = m.board.parent_organism, database_now()
    kept = models.ConstitutionFile.objects.create(living_organism=lo, sha256="0"*64, name="rules.pdf", kind="pdf",
                                                  size=1, content=b"%", added_at=now, added_by=a)
    copy = models.ConstitutionImport.objects.create(living_organism=lo, file=kept, jurisdiction="ENGLAND_AND_WALES",
                                                   title="Constitution", read_at=now, approved_at=now, approved_by=a)
    models.ConstitutionClause.objects.create(reading=copy, position=1, number="12", heading="Board meetings",
                                             words=words, checked=True)
    for line in ("lead", "quorum", "casting"):
        seen = rules.overview(lo, a)[line]
        minute = {"minute_on": now.date(), "minute": "Board minute 6"} if seen["unclear"] else {}
        rules.confirm(lo, a, line, seen["mark"], **minute)
        rules.agree(lo, b, line, rules.overview(lo, b)[line]["mark"])


def nominate(m, p, nominee):
    return leaders.propose(m, p, nominee, leaders.status(m, p)["mark"])


class Words(SimpleTestCase):
    def test_both_orders(self):
        """The same fifteen-minute wait applies to succession or nomination on either side of the verb."""
        for clause, route in ((VICE, "VICE"), (CHOOSE, "CHOICE")):
            for text in (f"{LATE}, {clause}.", f"{clause} {LATE}."):
                self.assertEqual(lines(text)["lead"]["value"], dict(order=route, minutes=15), text)

    def test_uncertain(self):
        """A named substitute, a different trigger or two competing successors never means silence."""
        for text in ("Only the Treasurer may chair proceedings.", "The Secretary shall take charge of each meeting.",
                     "The Chair is absent for a while, then the Vice Chair shall chair the meeting.",
                     "If the Chair is absent, " + VICE + ". If the Chair is absent, " + CHOOSE + "."):
            self.assertTrue(lines(text)["lead"]["unclear"], text)


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class Succession(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands

    def test_terminal(self):
        """A returning nominee cannot revive the old choice or answer two simultaneous nominations."""
        m, people = called(4, chairs=())
        a, b, c, d = people
        arrivals = together(m, people)
        mark = leaders.status(m, a)["mark"]
        first, competitor = self.race(lambda: leaders.propose(m, a, d, mark), lambda: leaders.propose(m, b, c, mark))
        with self.assertRaises(rules.Refused):
            competitor.result()
        leaders.answer(m, a, first.pk, True)
        meetings.leave(m, d, arrivals[3].pk)
        second = nominate(m, b, c)
        back = meetings.say_here(m, d, after=arrivals[3].pk)
        meetings.confirm(m, a, back.pk)
        for choice in (first, second):
            with self.assertRaises(rules.Refused):
                leaders.answer(m, b, choice.pk, True)
            with self.assertRaises(DatabaseError), transaction.atomic():
                models.MeetingAnswer.objects.create(nomination=choice, trustee=b, yes=True)
        third = nominate(m, d, a)
        leaders.answer(m, a, third.pk, False)
        leaders.answer(m, b, third.pk, False)
        self.assertEqual(leaders.status(m, c)["state"], "NOT_CHOSEN")
        with self.assertRaises(rules.Refused):
            leaders.answer(m, c, third.pk, True)
        fourth = nominate(m, c, a)
        for p in (a, b):
            leaders.answer(m, p, fourth.pk, True)
        self.assertIsNone(meetings.snapshot(m, a)["leader"])
        leaders.answer(m, c, fourth.pk, True)
        self.assertEqual(meetings.snapshot(m, a)["leader"]["person"], a.pk)

    def test_chair_returns(self):
        """The confirmed Vice Chair supersedes a chosen leader, then the confirmed Chair supersedes the Vice Chair."""
        m, (a, b, c, d, e) = called(5, vice=(2,))
        together(m, (a, d, e))
        self.assertEqual(models.MeetingOrder.objects.filter(meeting=m).count(), 1)
        row = nominate(m, a, d)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.MeetingAnswer.objects.create(nomination=row, trustee=c, yes=True)
        leaders.answer(m, d, row.pk, True)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.MeetingAnswer.objects.create(nomination=row, trustee=d, yes=True)
        leaders.answer(m, e, row.pk, True)
        self.assertEqual(leaders.status(m, a)["leader"]["capacity"], "CHOSEN")
        vice = meetings.say_here(m, c)
        meetings.confirm(m, a, vice.pk)
        self.assertEqual(meetings.snapshot(m, a)["leader"]["capacity"], "VICE_CHAIR")
        chair = meetings.say_here(m, b)
        meetings.confirm(m, e, chair.pk)
        self.assertEqual(leaders.status(m, a)["leader"]["capacity"], "CHAIR")
        meetings.leave(m, b, chair.pk)
        meetings.leave(m, c, vice.pk)
        self.assertEqual(leaders.status(m, a)["state"], "AVAILABLE")

    def test_wait(self):
        """A delay at the end of the sentence withholds the Vice Chair until the stated boundary."""
        m, (a, b, c) = called(chairs=(), vice=(1,))
        record(m, a, b, VICE + " " + LATE + ".")
        together(m, (a, b, c))
        advance_to(m.starts_at+timedelta(minutes=14))
        self.assertEqual(leaders.status(m, b)["state"], "WAIT")
        self.assertIsNone(meetings.snapshot(m, b)["leader"])
        advance_to(m.starts_at+timedelta(minutes=15))
        self.assertEqual(meetings.snapshot(m, b)["leader"]["person"], b.pk)

    def test_delay_and_quorum(self):
        """A choice needs both the wait and the verified quorum even when three trustees are present."""
        m, (a, b, c, d) = called(4, chairs=())
        record(m, a, b, LATE + ", " + CHOOSE + ". The quorum is four trustees.")
        together(m, (a, b, c))
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.MeetingNomination.objects.create(meeting=m, proposer=a, nominee=c, basis={})
        advance_to(m.starts_at+timedelta(minutes=15))
        self.assertEqual(leaders.status(m, a)["state"], "TOO_FEW")
        meetings.confirm(m, c, meetings.say_here(m, d).pk)
        row = nominate(m, b, d)
        self.assertEqual(len(row.basis["people"]), 4)

    def test_unclear(self):
        """Even two signatures and a minute cannot turn a Treasurer-only clause into a default."""
        m, people = called()
        a, b, c = people
        record(m, a, b, "Only the Treasurer may chair proceedings.")
        together(m, people)
        self.assertEqual(leaders.status(m, c)["state"], "UNCLEAR")
        self.assertIsNone(meetings.snapshot(m, b)["leader"])
        with self.assertRaises(rules.Refused):
            nominate(m, a, c)

    def test_conflict(self):
        """Two effective Vice Chairs prevent a default appointment or a trustee choice."""
        m, people = called(chairs=(), vice=(1, 2))
        together(m, people)
        self.assertEqual(leaders.status(m, people[0])["state"], "CONFLICT")

    def test_capacity(self):
        """A chosen trustee becoming Chair changes the capacity and casting right even with the same person present."""
        case = election.BoardWithoutAChairTests()
        case.begin(seated=False)
        b, a, c = case.trustees
        m = meetings.call(case.lo, case.founder, uuid4(), "Quarterly", database_now()+timedelta(minutes=10))
        with self.assertRaises(rules.Refused):
            meetings.say_here(m, case.founder)
        record(m, case.founder, b, "The Chair has a casting vote.")
        together(m, case.trustees)
        vote = nominate(m, c, b)
        leaders.answer(m, a, vote.pk, True)
        leaders.answer(m, c, vote.pk, True)
        prior = meetings.snapshot(m, a)
        self.assertIsNone(prior["leader"]["casting"])
        case.elect_a_chair(b)
        now = meetings.snapshot(m, a)
        self.assertEqual(prior["leader"]["person"], now["leader"]["person"])
        self.assertNotEqual(prior["mark"], now["mark"])
        self.assertEqual(now["leader"]["capacity"], "CHAIR")
        self.assertEqual(now["leader"]["casting"], {"holder": "CHAIR"})

    def test_already_gathered(self):
        """An already gathered meeting without an order gets exactly one before two trustees race to decide."""
        from unittest.mock import patch

        m, people = called(chairs=())
        a, b, c = people
        # Simulate the arrival data of Part 2, without moving a migration backwards.
        with patch.object(leaders, "ensure_order", return_value=None):
            together(m, people)
        self.assertFalse(models.MeetingOrder.objects.filter(meeting=m).exists())
        view = meetings.snapshot(m, a)
        self.assertEqual(view["selection"]["present"], view["present"])
        self.assertTrue(view["selection"]["can_propose"])
        row = leaders.propose(m, a, b, view["selection"]["mark"])
        self.assertEqual(models.MeetingOrder.objects.filter(meeting=m).count(), 1)
        leaders.answer(m, a, row.pk, True)
        _, other = self.race(lambda: leaders.answer(m, b, row.pk, True), lambda: leaders.answer(m, c, row.pk, False))
        with self.assertRaises(rules.Refused):
            other.result()
        self.assertEqual(models.MeetingAnswer.objects.filter(nomination=row).count(), 2)
        now = meetings.snapshot(m, b)
        self.assertEqual(now["leader"]["person"], b.pk)
        meetings.close(m, b, now["mark"])
        self.assertEqual(leaders.status(m, a)["state"], "CLOSED")

    def test_gathering(self):
        """Three confirmed people may not choose early and an absent trustee cannot propose after the start."""
        m, (a, b, c, d) = called(4, chairs=())
        x, y, z = gather(m, (a, b, c))
        for p, row in ((a, y), (b, x), (a, z)):
            meetings.confirm(m, p, row.pk)
        self.assertFalse(leaders.status(m, a)["can_propose"])
        with self.assertRaisesRegex(DatabaseError, "not open"), transaction.atomic():
            models.MeetingNomination.objects.create(meeting=m, proposer=a, nominee=c, basis={})
        advance_to(m.starts_at)
        before = leaders.status(m, d)
        self.assertFalse(before["can_propose"])
        with self.assertRaises(rules.Refused):
            leaders.propose(m, d, c, before["mark"])
        basis = meetings._one("public.meeting_basis(%s,public.intevia_clock_instant())", m.pk)
        with self.assertRaisesRegex(DatabaseError, "present trustee"), transaction.atomic():
            models.MeetingNomination.objects.create(meeting=m, proposer=d, nominee=c, basis=basis)
