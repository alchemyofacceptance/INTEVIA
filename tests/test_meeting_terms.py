"""Accountable decisions about a Board's meeting rules."""
from unittest.mock import patch

from django.db import DatabaseError, transaction
from django.test import TransactionTestCase, override_settings

from core import meeting_rules as rules, models
from src.intevia.services.clock import database_now
from tests import test_board_discussion_count as counts, test_cq_clarity as clarity


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class Terms(TransactionTestCase):
    board = counts.BoardDiscussionCountTests.board
    race = clarity.CQClarityTests.contended_commands

    def test_two_people(self):
        """Only the Coordinator can record the rule and only another trustee can agree once."""
        lo, _, (a, b, c), board = self.board(size=3)
        line = "quorum"
        rule = rules.overview(lo, a)[line]
        self.assertTrue(rule["usual"] and rule["blocked"])
        with self.assertRaises(rules.Refused):
            rules.confirm(lo, b, line, rule["mark"])
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.MeetingRule.objects.create(board=board, coordinator=b, line=line, evidence=rule["evidence"])
        row = rules.confirm(lo, a, line, rule["mark"])
        mark = rules.overview(lo, b)[line]["mark"]
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.MeetingAgreement.objects.create(rule=row, trustee=a)
        with self.assertRaises(rules.Refused):
            rules.agree(lo, a, line, mark)
        first, second = self.race(lambda: rules.agree(lo, b, line, mark), lambda: rules.agree(lo, c, line, mark))
        with self.assertRaises(rules.Refused):
            second.result()
        self.assertEqual(first.trustee, b)
        self.assertFalse(rules.overview(lo, a)[line]["blocked"])
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.MeetingRule.objects.filter(pk=row.pk).update(minute="Edited")

    def test_effective_copy(self):
        """An effective correction to the approved words expires both names and defeats stale presses."""
        lo, _, (a, b, _), board = counts.board_with_clause([("majority", counts.MAJORITY)], seats=3)
        line = "majority"
        prior = rules.overview(lo, a)[line]
        self.assertFalse(prior["usual"] or prior["unclear"])
        self.assertTrue(prior["evidence"]["source"]["law"])
        with self.assertRaises(rules.Refused):
            rules.confirm(lo, a, line, prior["mark"], minute="Not needed", minute_on=database_now().date())
        row = rules.confirm(lo, a, line, prior["mark"])
        mark = rules.overview(lo, b)[line]["mark"]
        rules.agree(lo, b, line, mark)
        clause = prior["citations"][0]["clause"]
        marks = {clause: [{"entered": "all the trustees", "right": "the votes cast"}]}
        with patch.object(rules.voting, "review_marks", return_value=(None, marks)):
            now = rules.overview(lo, a)[line]
            self.assertIsNone(now["confirmation"])
            self.assertIsNone(now["agreement"])
            self.assertEqual(now["previous"], row)
            self.assertEqual(now["value"]["threshold_base"], "VOTES_CAST")
            with self.assertRaises(rules.Refused):
                rules.confirm(lo, a, line, prior["mark"])

    def test_minute(self):
        """A dated minute records uncertainty without allowing an unreadable quorum or blocking on a tie."""
        lo, _, (a, b, _), board = self.board(size=3)
        source = {"clauses": [dict(id=1, heading="Board meetings", section="", omitted="", facts=[],
                                   words="The quorum varies. If the ayes and noes are equal, the Chair decides.")]}
        with patch.object(rules, "sources", return_value=source):
            for line in ("quorum", "casting"):
                mark = rules.overview(lo, a)[line]["mark"]
                with self.assertRaises(rules.Refused):
                    rules.confirm(lo, a, line, mark)
                rules.confirm(lo, a, line, mark, minute="Board minute 4", minute_on=database_now().date())
                rules.agree(lo, b, line, rules.overview(lo, b)[line]["mark"])
                self.assertEqual(rules.overview(lo, b)[line]["blocked"], line == "quorum")
