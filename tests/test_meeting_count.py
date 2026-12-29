"""Only the owning ballot can end the motion."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from core import board_meetings as meet, meeting_count as count, meeting_rules as rules
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import cq, cq_reads, discussion
from tests import test_meeting_open as opening

NO = "NOT_QUALIFIED"
CAST = ("Decisions of the trustees at and outside a meeting are made by a majority of the votes cast. "
        "In the case of an equality of votes, the person who chairs the meeting has a second or casting vote.")


def words(sentence):
    source = {"clauses": [dict(id=1, number="15", heading="Board meetings", section="",
                               omitted="", facts=[], words=sentence)]}
    return patch.object(rules, "sources", return_value=source)


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Count(opening.Ballot, TransactionTestCase):
    def now(self):
        return count.count_now(self.x, self.b, self.ballot, uuid4())

    def outcome(self):
        return count.outcome(self.x, self.a, self.ballot)

    def due(self):
        advance_to(self.m.starts_at + timedelta(hours=14))
        cq.catch_up(credential=self.a.credential)
        return self.outcome()

    def test_two(self):
        """Two For and one Against cannot carry a five-seat Board decision."""
        self.opened(size=5, late=2)
        self.cast(self.a)
        self.cast(self.b)
        self.cast(self.c, NO)
        result = self.outcome()
        c = result["count"]
        self.assertEqual((c["kind"], c["board_total"], c["eligible"]), ("NOT_QUALIFIED_VOTE", 5, 3))
        post = cq_reads.result_post(**self.j, result_uuid=result["result_uuid"], detail=True)
        self.assertEqual(post["tally"]["for"], 2)

    def test_three(self):
        """Three votes carry a five-seat Board decision when the leader calls it."""
        self.opened(size=5)
        for p in self.here[:3]:
            self.cast(p)
        with self.assertRaises(meet.Refused):
            count.count_now(self.x, self.a, self.ballot, uuid4())
        with self.assertRaises(meet.Refused):
            count.count_now(self.x, self.b, uuid4(), uuid4())
        self.assertEqual(self.outcome(), {"phase": "VOTING"})
        key = self.now()
        self.assertEqual(self.outcome()["count"]["kind"], "QUALIFIED")
        self.assertEqual(self.outcome()["result_uuid"], key)
        with self.assertRaises(meet.Refused):
            self.cast(self.here[-1])

    def test_tie(self):
        """An applicable casting right freezes a positive tie without a result post."""
        with words(CAST):
            self.opened(size=4)
            for p in self.here[:2]:
                self.cast(p)
            for p in self.here[2:]:
                self.cast(p, NO)
            self.assertEqual(self.outcome(), {"phase": "AWAITING_CAST"})
            head = self.facts(self.view()["head"])
            self.assertEqual(head["operation"], "MEETING_TIE")
            self.assertNotIn("post_number", head["facts"])
            self.assertNotIn("count", head["facts"])
            self.assertFalse(discussion._rows("SELECT act_uuid FROM public.core_cqact "
                                             "WHERE thread_uuid=%s AND operation='SETTLE'", [self.t]))

    def test_presence(self):
        """Three answers survive one departure but cannot replace the third person at the deadline."""
        with words("The quorum is three trustees."):
            self.opened(size=4)
            for p in self.here[:3]:
                self.cast(p)
            for i in (0, 3):
                meet.leave(self.m, self.people[i], self.arrivals[i].pk)
            with self.assertRaisesRegex(meet.Refused, "Too few eligible"):
                self.now()
            result = self.due()
            c = result["count"]
            self.assertEqual((c["kind"], c["participated"], c["meeting_present"]),
                             ("NO_DECISION_MEETING_PRESENCE", 3, 2))
            self.assertEqual(self.facts(result["result_uuid"])["facts"]["closed_at"], self.facts(self.ballot)["facts"]["deadline"])
            cq.catch_up(credential=self.b.credential)
            self.assertEqual(self.outcome(), result)

    def test_answers(self):
        """Presence without the required answers cannot carry the motion."""
        with words("The quorum is three trustees."):
            self.opened()
            self.cast(self.a)
            self.cast(self.b)
            with self.assertRaisesRegex(meet.Refused, "Too few trustees have answered"):
                self.now()
            self.assertEqual(self.due()["count"]["kind"], "NO_DECISION_MEETING_ANSWERS")

    def test_pending(self):
        """An unconfirmed report has no effect on the count."""
        from core import meeting_departures as dep
        with words("The quorum is three trustees."):
            self.opened()
            self.cast(self.a)
            dep.report(self.m, self.b, self.arrivals[0].pk, "Lost")
            self.cast(self.b)
            self.cast(self.c)
            self.assertEqual(self.outcome()["count"]["kind"], "QUALIFIED")

    def test_no_cast(self):
        """An ordinary equal vote without a casting right has a result."""
        self.opened(size=4)
        for p in self.people[:2]:
            self.cast(p)
        for p in self.people[2:]:
            self.cast(p, NO)
        self.assertEqual(self.outcome()["count"]["kind"], "NOT_QUALIFIED_TIE")

    def test_last_first(self):
        """A committed last answer beats a concurrent leader call with a single result."""
        self.opened()
        self.cast(self.a)
        self.cast(self.b)
        _, other = self.race(lambda: self.cast(self.c), self.now)
        with self.assertRaises(meet.Refused):
            other.result()
        self.assertEqual(self.outcome()["count"]["participated"], 3)
        self.assertEqual(len(discussion._rows("SELECT act_uuid FROM public.core_cqact "
                                              "WHERE operation='SETTLE' AND thread_uuid=%s", [self.t])), 1)

    def test_call_first(self):
        """A committed leader call beats the waiting answer and replays the original receipt."""
        self.opened()
        self.cast(self.a)
        self.cast(self.b)
        key, other = self.race(self.now, lambda: self.cast(self.c))
        with self.assertRaises(meet.Refused):
            other.result()
        self.assertEqual(count.count_now(self.x, self.b, self.ballot, key), key)
        self.assertEqual(self.outcome()["count"]["participated"], 2)

    def test_zero(self):
        """No answers at the deadline do not create a casting right."""
        with words(CAST):
            self.opened()
            result = self.due()
            self.assertEqual(result["phase"], "RESULT")
            self.assertEqual(result["count"]["participated"], 0)

    def test_uncertain(self):
        """A doubtful casting clause lets the vote open but cannot decide an equality."""
        with words("If the ayes and noes are equal, the Chair decides."):
            self.opened(size=4)
            for p in self.people[:2]:
                self.cast(p)
            for p in self.people[2:]:
                self.cast(p, NO)
            self.assertEqual(self.outcome()["count"]["kind"], "NO_DECISION_MEETING_CASTING")

    def test_recusal(self):
        """A recusal removes the previous answer from the continuing pool without erasing the act."""
        from core import meeting_vote as vote
        self.opened(size=4)
        act = self.cast(self.c, NO)
        vote.recuse(self.x, self.c, self.ballot, "Interest", uuid4())
        for p in (self.a, self.b, self.people[-1]):
            self.cast(p)
        tally = self.outcome()["count"]
        self.assertEqual((tally["eligible"], tally["not_qualified"], tally["board_total"]), (3, 0, 4))
        self.assertEqual(self.facts(act)["request"]["choice"], NO)

    def test_seat(self):
        """A loss of the third seat cannot turn the remaining two answers into a Board decision."""
        from tests.test_board_discussion_count import BoardDiscussionCountTests
        self.opened()
        self.cast(self.a)
        self.cast(self.b)
        BoardDiscussionCountTests.leave_seat(self, self.lo, self.c)
        cq.catch_up(credential=self.b.credential)
        self.assertEqual(self.outcome()["count"]["kind"], "NO_DECISION_BOARD_BELOW_SMALLEST")

    def test_cast_base(self):
        """An express votes-cast rule can carry two For and one Against out of five seats."""
        with words("Decisions of the trustees at and outside a meeting are made by a majority of the votes cast."):
            self.opened(size=5, late=2)
            self.cast(self.a)
            self.cast(self.b)
            self.cast(self.c, NO)
            tally = self.outcome()["count"]
            self.assertEqual((tally["qualification_denominator"], tally["kind"]), (3, "QUALIFIED"))
