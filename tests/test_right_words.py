"""The right words the Board confirmed are shown after the clause as recorded (direction 144, box 2; ruling WF1)."""

from django.template.loader import render_to_string
from django.test import SimpleTestCase

RIGHT = {"on": "31 December 2026", "url": "/the-vote/", "count": 2,
         "by_clause": [("9", [{"label": "clause 9.3", "entered": "one half of the trustees", "right": "one third of the trustees"}])],
         "left_out": [{"after": "9", "number": "9A", "heading": "Minutes", "words": "Minutes must be kept of every meeting.",
                       "note": "Looked like a footnote.", "reason": "It is a rule."}]}
PARTS = [("8", "Membership\nAnyone may join."), ("9", "Meetings\nThe quorum is one half of the trustees."),
         ("10", "General meetings\nOnce a year.")]


class RightWordsTests(SimpleTestCase):
    def draw(self, right):
        return render_to_string("core/components/law_text.html", {"parts": PARTS, "right": right, "linkable_clauses": True})

    def test_a_corrected_clause_shows_what_was_recorded_and_then_the_right_words_linked_to_the_vote(self):
        """TAR-1: WF1. The recorded clause is still there, unaltered; after it come the right words, the date, and the way to the vote."""
        drawn = self.draw(RIGHT)
        recorded, right = drawn.index("The quorum is one half of the trustees."), drawn.index("one third of the trustees")
        self.assertLess(recorded, right)
        self.assertLess(right, drawn.index("General meetings"))
        self.assertIn('<a href="/the-vote/">The right words, confirmed by the Board on 31 December 2026</a>', drawn)
        self.assertEqual(drawn.count("The right words, confirmed by the Board"), 2)

    def test_a_clause_wrongly_left_out_is_shown_in_its_place_and_an_unreviewed_law_is_shown_as_before(self):
        """TAR-1: WF1. The left-out clause comes after the article it followed and before the next; with no review the page is as it was."""
        drawn = self.draw(RIGHT)
        self.assertLess(drawn.index("The quorum is one half"), drawn.index("Minutes must be kept of every meeting."))
        self.assertLess(drawn.index("Minutes must be kept of every meeting."), drawn.index("General meetings"))
        self.assertIn("The note: Looked like a footnote.", drawn)
        self.assertNotIn("right words", self.draw(None))
