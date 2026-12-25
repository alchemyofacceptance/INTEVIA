"""How the constitution was agreed: the resolution the founder names is kept and shown beside who and when."""
from datetime import date, datetime, timezone

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from src.intevia.services import library_policy


class HowItWasAgreedTests(SimpleTestCase):
    def test_the_page_says_who_when_which_resolution_and_who_entered_it(self):
        """Direction 143, WF5: the four lines a reader sees, with the organisation's own name in the first."""
        row = {"agreed_by": "MEMBERS", "agreed_on": date(2024, 3, 5), "name": "Amara Cole",
               "agreed_resolution": "Special resolution 2, annual general meeting",
               "at": datetime(2026, 12, 20, 16, 2, tzinfo=timezone.utc)}
        self.assertEqual(library_policy.how_agreed(row, "Willow Lane"), [
            ("Agreed by", "The members of Willow Lane, at a meeting"), ("On", "5 March 2024"),
            ("Resolution", "Special resolution 2, annual general meeting"),
            ("Entered in INTEVIA", "20 December 2026, by Amara Cole")])

    def test_an_unknown_resolution_and_date_are_said_plainly(self):
        """A founder who does not know sees "Not given" and "We do not know", never an empty line."""
        row = {"agreed_by": "UNKNOWN", "agreed_on": None, "name": "", "agreed_resolution": None,
               "at": datetime(2026, 12, 20, 16, 2, tzinfo=timezone.utc)}
        self.assertEqual(library_policy.how_agreed(row), [
            ("Agreed by", "We do not know"), ("On", "We do not know the date"), ("Resolution", "Not given"),
            ("Entered in INTEVIA", "20 December 2026, by a former member")])

    def test_the_lineage_entry_says_the_lines_are_a_declaration_and_not_the_entrys_own_time(self):
        """Direction 148: on an ILC entry the lines sit under "How it was agreed", marked as declared and unchecked."""
        row = {"agreed_by": "MEMBERS", "agreed_on": date(2024, 3, 5), "name": "Amara Cole", "agreed_resolution": "Resolution 2",
               "at": datetime(2026, 12, 20, 16, 2, tzinfo=timezone.utc)}
        shown = render_to_string("core/components/how_agreed.html", {"how": library_policy.how_agreed(row)})
        for words in ("How it was agreed", "<dt>Resolution</dt><dd>Resolution 2</dd>",
                      "This is what the person who entered it declared. INTEVIA does not check it.",
                      "The times above are when INTEVIA recorded the adoption."):
            self.assertIn(words, shown)
