from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from core import board_meetings as meet, meeting_casting as casting, meeting_count, meeting_rules as rules
from intevia.test_postgresql_backend.clock import advance_to
from tests import test_meeting_count as counts

YES, NO = "QUALIFIED", counts.NO


def checked(meaning):
    clause = "The Chair has a casting vote but not a second vote."
    fact = dict(key="casting_vote", found=rules.reader.casting_vote(clause)[0],
                quote=clause, confirmed=True, meaning=meaning)
    return patch.object(rules, "sources", return_value={"clauses": [
        dict(id=i, number=str(i), heading="Board meetings", section="", omitted="", words=s, facts=f)
        for i, s, f in [(1, counts.CAST.split(". ")[0]+".", []), (2, clause, [fact]), (3, "Trustees may abstain.", [])]]})


class Equal(counts.opening.Ballot):
    def equal(self, meaning=None, prior=YES):
        self.enterContext(checked(meaning) if meaning else counts.words(counts.CAST))
        self.opened(size=4 if prior == YES else 5)
        for person, direction in zip(self.here, [YES, prior, YES if prior != YES else NO, NO, NO]):
            if direction:
                self.cast(person, direction)
        if not prior:
            meeting_count.count_now(self.x, self.b, self.ballot, uuid4())
        self.tie = self.view()["head"]

    def offer(self, who=None):
        return casting.offer(self.x, who or self.b, self.ballot)

    def press(self, choice=YES, key=None, who=None):
        return casting.decide(self.x, who or self.b, self.ballot, self.tie, choice, key or uuid4())

    def unused(self):
        return casting.finish_unused(self.x, self.a, self.ballot, self.tie)


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Casting(Equal, TransactionTestCase):
    def test_second(self):
        """A separate second vote can differ without rewriting the original figures."""
        self.equal()
        self.assertEqual(self.offer()["choices"], [YES, NO])
        self.assertFalse(self.offer(self.a)["choices"])
        with self.assertRaises(meet.Refused):
            self.press(who=self.a)
        with self.assertRaises(meet.Refused):
            self.unused()
        key = self.press(NO)
        self.assertEqual(self.press(NO, key), key)
        result = self.facts(key)["facts"]
        record = result["casting_record"]
        self.assertTrue(record["clauses"] and record["at"])
        self.assertEqual((record["holder"], record["direction"]), (self.b.pk, NO))
        self.assertEqual(result["count"], dict(self.facts(self.tie)["facts"]["frozen"], kind="NOT_QUALIFIED_VOTE"))

    def test_direction(self):
        """One vote decides only in the direction already given."""
        self.equal("ONE_VOTE_DECIDES")
        self.assertEqual(self.offer()["choices"], [YES])
        with self.assertRaises(meet.Refused):
            self.press(NO)
        self.assertEqual(self.facts(self.press())["facts"]["count"]["kind"], YES)

    def test_barred(self):
        """An earlier answer bars the unanswered-only right."""
        self.equal("ONLY_IF_NOT_ANSWERED")
        self.assertEqual(self.view()["phase"], "RESULT")
        with self.assertRaises(meet.Refused):
            self.press()

    def test_abstain(self):
        """Abstention fixes no direction under one vote decides."""
        self.equal("ONE_VOTE_DECIDES", "ABSTAIN")
        self.assertEqual(self.offer()["choices"], [YES, NO])

    def test_silent(self):
        """An unanswered Chair retains both directions after meeting closure."""
        self.equal("ONLY_IF_NOT_ANSWERED", None)
        meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"])
        self.assertEqual(self.offer()["choices"], [YES, NO])
        self.press()

    def test_race(self):
        """Only one of two concurrent presses can publish."""
        self.equal()
        key, other = self.race(self.press, lambda: self.press(NO))
        with self.assertRaises(meet.Refused):
            other.result()
        self.assertEqual(self.view()["head"], key)

    def test_expired(self):
        """A late press cannot prevent a dated non-use record."""
        self.equal()
        advance_to(self.m.starts_at + timedelta(hours=26))
        with self.assertRaises(meet.Refused):
            self.press()
        r = self.facts(self.unused())["facts"]["casting_record"]
        self.assertEqual((r["reason"], r["at"]), ("EXPIRED", r["due"]))

    def test_lost(self):
        """Losing the seat ends entitlement without a substitute."""
        from tests.test_board_discussion_count import BoardDiscussionCountTests
        self.equal()
        BoardDiscussionCountTests.leave_seat(self, self.lo, self.b)
        self.assertEqual(self.facts(self.unused())["facts"]["casting_record"]["reason"], "LOST_AUTHORITY")

    def test_no_second(self):
        """A bare casting right cannot silently give a second vote."""
        with counts.words(counts.CAST.split(". ")[0]+". The Chair has a casting vote."):
            self.opened(size=4)
            for p, choice in zip(self.here, [YES, YES, NO, NO]):
                self.cast(p, choice)
            self.assertEqual(self.facts(self.view()["head"])["facts"]["count"]["kind"],
                             "NO_DECISION_MEETING_CASTING")

    def test_publish(self):
        """The published decision explains why two votes each carried the motion."""
        from src.intevia.services import cq_reads
        self.equal()
        with self.assertRaises(meet.Refused):
            casting.decide(self.x, self.b, uuid4(), self.tie, YES, uuid4())
        post = cq_reads.result_post(**self.j, result_uuid=self.press(), detail=True)
        self.assertEqual(post["tally"]["for"], 2)
        self.assertIn("casting decision", post["markdown"])
