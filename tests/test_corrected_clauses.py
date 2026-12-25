"""A page that follows a corrected clause says so, and links to the right words. No database."""
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core import corrected_clauses, voting_rules, voting_rules_page as page

BOARD = str(uuid4())
CORRECTED = {"15": {"line": "The Board corrected this clause on 21 December 2026", "url": "/law/#clause-15", "clause": "15",
                    "counted": corrected_clauses.STILL_COUNTED}}


class CorrectedClauseTests(SimpleTestCase):
    def test_a_clause_is_found_however_a_page_cites_it(self):
        """Clause 15 is the same clause when a page cites "15", "15.3" or "15 · CHAIR"; clause 16 is not."""
        for cited in ("15", "15.3", "15 · CHAIR"):
            self.assertEqual(corrected_clauses.note(CORRECTED, cited)["url"], "/law/#clause-15")
        self.assertIsNone(corrected_clauses.note(CORRECTED, "16"))
        self.assertIsNone(corrected_clauses.note({}, "15"))

    def test_how_your_organisation_votes_says_the_clause_was_corrected_and_changes_nothing(self):
        """The Board's quorum still reads "At least 4 people", and beside it the page says the Board corrected clause 15."""
        settings = dict(voting_rules.USUAL_VALUES, enabled=True, provisions=[{
            "binding": "b", "version": 1, "provision": "15.3", "body": BOARD, "decision": "ALL_DECISIONS", "stage": "VOTE",
            "denominator": "x", "setting": "CQPT", "value": {"quorum_form": "ABSOLUTE", "quorum_value": 4, "waive_minimum": False}}])
        first, second = page.body_lines(settings, (BOARD,), {}, CORRECTED)[:2]
        self.assertEqual((first["words"], first["corrected"]["line"]),
                         ("At least 4 people", "The Board corrected this clause on 21 December 2026"))
        self.assertIsNone(second["corrected"])
        shown = render_to_string("core/election_counting.html", {"voting_lines": [first, second], "form": {"differing": []}})
        # Direction 150: in amber, beside the rule, with the way to the right words.
        self.assertIn('<aside class="notice warning" role="status">', shown)
        self.assertIn("The Board corrected this clause. Votes are still counted by the earlier words.", shown)
        self.assertIn('href="/law/#clause-15"', shown)
