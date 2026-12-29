"""Direction 488, line 1: what main's own count gives when no candidate has a vote, and what the page then says.

PostgreSQL witnesses. They read main's count function and nothing else, so they change no record.
"""
import json
from uuid import uuid4

from django.test import TransactionTestCase

from core import election_pages
from src.intevia.services import cq_reads, discussion as disc

RULES = {"quorum_form": "MAJORITY", "threshold": "MAJORITY", "threshold_base": "VOTES_CAST"}


def _count(slate, totals, eligible, rules=RULES):
    return disc._rows("SELECT public.elect_tally(%s::jsonb,%s::jsonb,%s::jsonb,%s) AS tally",
                      [json.dumps(rules), json.dumps(slate), json.dumps(totals), eligible])[0]["tally"]


def _shared_post(count):
    """The Topic's Vote result reply uses the shared result projection."""
    from django.template.loader import render_to_string
    post = cq_reads._present(dict(count=count, ballot=str(uuid4()), event_kind="ELECTION",
                                  invalid_provisions=None))
    return render_to_string("core/components/vote_result.html", {"result": post})


class NoCandidateHasAVoteTests(TransactionTestCase):
    def test_every_voter_abstained(self):
        """Enough took part, and all of them abstained. Main records a tie at nothing. The page does not call it one."""
        a, b = str(uuid4()), str(uuid4())
        for slate, totals in (([{"person": a}, {"person": b}], {"ABSTAIN": 4}),
                              ([{"person": a}, {"person": b}], {a: 0, b: 0, "ABSTAIN": 4}),
                              ([{"person": a}], {"ABSTAIN": 4})):
            with self.subTest(slate=len(slate), totals=totals):
                count = _count(slate, totals, 7)
                self.assertEqual(count["participated"], 4, "An abstention counts as taking part.")
                self.assertEqual(count["kind"], "NOT_QUALIFIED_TIE", "This is the state the sentence is for.")
                words = election_pages.result_words(count, {}, "Chair")
                self.assertEqual(words["lead"], "Nobody is elected.")
                self.assertIn("No candidate received a vote.", words["outcome"])
                self.assertNotIn("tied", words["outcome"])
                post = _shared_post(count)
                self.assertIn("No candidate received a vote.", post)
                self.assertNotIn("tied", post)
                self.assertIn("4 of 7 who could vote took part.", words["took_part"])

    def test_nobody_voted(self):
        """Nobody took part. Whatever main records for it, no page says that the vote was tied."""
        a, b = str(uuid4()), str(uuid4())
        for slate in ([{"person": a}, {"person": b}], [{"person": a}]):
            with self.subTest(slate=len(slate)):
                count = _count(slate, {}, 7)
                self.assertEqual(count["participated"], 0)
                words = election_pages.result_words(count, {}, "Chair")
                self.assertFalse(words["valid"])
                self.assertNotIn("tied", words["outcome"])
                self.assertNotIn("is elected Chair", words["outcome"])

    def test_a_real_tie_is_still_a_tie(self):
        a, b = str(uuid4()), str(uuid4())
        count = _count([{"person": a}, {"person": b}], {a: 2, b: 2}, 7)
        self.assertEqual(count["kind"], "NOT_QUALIFIED_TIE")
        self.assertIn("The vote was tied.", _shared_post(count))
        self.assertIn("The vote was tied.", election_pages.result_words(count, {}, "Chair")["outcome"])
