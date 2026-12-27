"""The link to Support's form carries the place a person came from and, for a refused voting rule, that very refusal's reference. No database."""
from django.test import SimpleTestCase

from core import board_seats
from core.templatetags.support_ui import ask_support


class SupportLinkTests(SimpleTestCase):
    def test_the_link_carries_the_reference_of_the_refusal_the_person_met(self):
        """Direction 188: with a reference, the request joins that occurrence; with none, the link is the plain one."""
        with_reference = ask_support("Ask INTEVIA Support if you would like a reply.", board_seats._support_place(["41:Zx-signed", True]))
        self.assertIn("from=voting&amp;about=41%3AZx-signed", with_reference)
        for told in ([True], [False], []):
            plain = ask_support("Ask INTEVIA Support.", board_seats._support_place(told))
            self.assertIn('from=voting"', plain)
            self.assertNotIn("about=", plain)
