"""Opening checks use the terms read at the meeting."""
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from core import board_meetings as meet, meeting_vote as vote, meeting_rules as rules
from tests import test_meeting_clarity as clarity
from tests.test_board_meeting import together
from tests.test_board_meeting_called import called


class Ballot(clarity.Room):
    def room(self, size=3, late=0, agree=True):
        self.m, self.people = called(size=size)
        self.a, self.b, self.c = self.people[:3]
        self.lo = self.m.board.parent_organism
        if agree:
            for line in rules.USUAL:
                rule = rules.overview(self.lo, self.a)[line]
                minute = dict(minute="Board minute 6", minute_on=meet.database_now().date()) if rule["unclear"] else {}
                rules.confirm(self.lo, self.a, line, rule["mark"], **minute)
                rules.agree(self.lo, self.b, line, rules.overview(self.lo, self.b)[line]["mark"])
        self.here = self.people[:size-late]
        self.arrivals = together(self.m, self.here)
        self.scope = dict(credential=self.a.credential, organism_uuid=self.lo.organism_id,
                          circle_uuid=self.m.board.circle_uuid)
        self.j, self.category, post = self.topic(self.scope)
        self.post = post["post"]
        self.t, self.v, self.k = self.j["thread_uuid"], post["version"], uuid4()
        self.x = self.take()

    def prepare(self):
        self.review = vote.preview(self.x, self.b)
        self.round = vote.prepare(self.x, self.b, self.review, uuid4())

    def clear(self, p):
        return self.say(p, round_id=self.round)

    def opened(self, **options):
        self.room(**options)
        self.prepare()
        for p in self.here:
            self.clear(p)
        state = self.view()
        self.assertEqual(state["phase"], "VOTING")
        self.ballot = state["head"]

    def cast(self, p, choice="QUALIFIED"):
        return vote.answer(self.x, p, self.ballot, choice, uuid4())


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Open(Ballot, TransactionTestCase):
    def test_ballot(self):
        """The final clear opens once and each original voter can send only one permitted answer."""
        self.opened()
        self.assertEqual(len(self.facts(self.ballot)["facts"]["roster"]), 3)
        with self.assertRaises(meet.Refused):
            self.cast(self.c, "ABSTAIN")
        self.cast(self.c)
        with self.assertRaises(meet.Refused):
            self.cast(self.c, "NOT_QUALIFIED")
        self.cast(self.b, "NOT_QUALIFIED")
        with self.assertRaises(meet.Refused):
            meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"])

    def test_late(self):
        """A confirmed late arrival cannot join the fixed electorate."""
        self.opened(size=4, late=1)
        p = self.people[-1]
        h = meet.say_here(self.m, p)
        meet.confirm(self.m, self.b, h.pk)
        with self.assertRaises(meet.Refused):
            self.cast(p)
        self.assertEqual(len(self.facts(self.ballot)["facts"]["roster"]), 3)

    def test_missing(self):
        """One unchecked rule set stops the review before opening."""
        self.room(agree=False)
        with self.assertRaisesRegex(meet.Refused, "rule"):
            vote.preview(self.x, self.b)

    def test_departure(self):
        """A confirmed loss prevents a new answer until return but leaves the sent answer intact."""
        from core import meeting_departures as dep
        from datetime import timedelta
        from intevia.test_postgresql_backend.clock import advance_to
        self.opened()
        key = self.cast(self.a)
        for p, witness, h in ((self.a, self.c, self.arrivals[0]), (self.c, self.a, self.arrivals[2])):
            report = dep.report(self.m, self.b, h.pk, "Disconnected")
            advance_to(report.recorded + timedelta(minutes=1))
            yes = dep.answer(self.m, witness, report.pk, True)
            with self.assertRaises(meet.Refused):
                self.cast(p)
            dep.back(self.m, p, yes.pk)
        self.cast(self.c)
        self.assertEqual(self.facts(key)["request"]["choice"], "QUALIFIED")

    def test_change(self):
        """A change of attendance stops the last clear and a new review requires fresh answers."""
        self.room(size=4, late=1)
        self.prepare()
        self.clear(self.a)
        self.clear(self.b)
        p = self.people[-1]
        h = meet.say_here(self.m, p)
        meet.confirm(self.m, self.b, h.pk)
        with self.assertRaisesRegex(meet.Refused, "Attendance"):
            self.clear(self.c)
        self.prepare()
        self.clear(self.c)
        self.assertEqual(len(self.view()["confirmed"]), 1)
        self.assertEqual(self.view()["phase"], "CLARITY")

    def test_race(self):
        """A second connection waiting on the last clear cannot open a second ballot."""
        from src.intevia.services import discussion
        self.room()
        self.prepare()
        self.clear(self.a)
        self.clear(self.b)
        _, other = self.race(lambda: self.clear(self.c), lambda: self.clear(self.a))
        with self.assertRaises(meet.Refused):
            other.result()
        self.assertEqual(len(discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s "
                                              "AND operation='OPEN_VOTE'", [self.t])), 1)

    def test_leader_and_words(self):
        """A trustee cannot substitute for the leader or reuse a stale preview on changed words."""
        from src.intevia.services import discussion_posts as posts
        self.room()
        seen = vote.preview(self.x, self.b)
        with self.assertRaises(meet.Refused):
            vote.prepare(self.x, self.a, seen, uuid4())
        posts.edit_post(**self.j, category_uuid=self.category, post_uuid=self.post, predecessor=self.v,
                        request_uuid=uuid4(), markdown="Open on Sundays.")
        with self.assertRaisesRegex(meet.Refused, "words"):
            vote.prepare(self.x, self.b, seen, uuid4())

    def test_allowed(self):
        """An expressly agreed abstention can be recorded."""
        from unittest.mock import patch
        source = {"clauses": [dict(id=1, number="15", heading="Board meetings", section="",
                                   omitted="", facts=[], words="The trustees may abstain.")]}
        with patch.object(rules, "sources", return_value=source):
            self.opened()
            self.assertEqual(self.facts(self.cast(self.c, "ABSTAIN"))["request"]["choice"], "ABSTAIN")

    def test_rules_changed(self):
        """A changed source of the rules stops the final press before a ballot exists."""
        from unittest.mock import patch
        self.room()
        self.prepare()
        self.clear(self.a)
        self.clear(self.b)
        source = dict(rules.sources(self.lo), project=987)
        with patch.object(rules, "sources", return_value=source):
            with self.assertRaisesRegex(meet.Refused, "rule"):
                self.clear(self.c)
        self.assertEqual(self.view()["phase"], "CLARITY")

    def test_owner_and_end(self):
        """Neither another ballot's key nor a press at the hard end can accept an answer."""
        from datetime import timedelta
        from intevia.test_postgresql_backend.clock import advance_to
        self.opened()
        with self.assertRaises(meet.Refused):
            vote.answer(self.x, self.a, uuid4(), "QUALIFIED", uuid4())
        advance_to(self.m.starts_at + timedelta(hours=12))
        with self.assertRaises(meet.Refused):
            self.cast(self.b)

    def test_status(self):
        """Participation is visible without exposing another person's answer."""
        self.opened()
        self.cast(self.b)
        mine = vote.ballot_status(self.x, self.b)
        other = vote.ballot_status(self.x, self.a)
        self.assertEqual((mine["mine"], mine["can_answer"]), ("QUALIFIED", False))
        self.assertEqual((other["mine"], other["answered"], other["can_answer"]), (None, 1, True))
        self.assertNotIn("QUALIFIED", str(other))
