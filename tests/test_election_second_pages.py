"""A second and the nomination days, as a trustee meets them: on the rule form and beside each nomination."""
from types import SimpleNamespace
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse

from core import election_pages as pages
from core import election_rule
from tests import test_election_pages as base
from tests import test_election_rule_form as rule_form

KIT = base.uuid4()


class SecondOnThePagesTests(SimpleTestCase):
    def panel(self, row, *, phase="PREPARATION", on_body=True):
        """TAR-1: fixture. The election's Topic as Tom Okafor reads it, under a rule that asks for a second."""
        request = SimpleNamespace(user=SimpleNamespace(pk=1), session=SimpleNamespace(session_key="session"))
        election = {"plan": {"place": "CHAIR", "nomination": "A", "type": "OFFICE", "second": True}, "reader": base.ME,
                    "phase": phase, "deadline": base.WHEN, "holds_office": False, "rows": [row], "on_body": on_body,
                    "people": [base.person(base.ME, "Tom Okafor"), base.person(base.PRIYA, "Priya Nair")]}
        with patch.object(pages.election_pages, "nominations", return_value=election), \
             patch.object(pages.election_pages, "ballot", return_value=None):
            panel = pages.nominations_panel(request, base.ORG, base.CIRCLE, base.THREAD)
        return panel, render_to_string("core/components/election_nominations.html", {"election": panel})

    def test_the_rule_form_reads_a_second_and_the_days_back_in_words(self):
        """TAR-1: direction 125 box 2. Yes and ten days are read back as sentences, and filed in the rule."""
        answers = rule_form.cleaned(second="yes", nomination_days="10")
        lines = election_rule.words(answers, rule_form.TREASURER)
        self.assertIn("A nomination needs a second trustee to support it before it goes to the vote.", lines)
        self.assertIn("Nominations stay open 10 days, unless they are closed sooner.", lines)
        filed = election_rule.bylaw(answers, rule_form.TREASURER)["elections"]["Treasurer"]
        self.assertEqual((filed["second"], filed["nomination_days"]), (True, 10))

    def test_a_form_left_as_it_opens_files_no_second_and_no_days(self):
        """TAR-1: direction 125 box 2. No, and seven days, record a rule that says nothing about either."""
        filed = election_rule.bylaw(rule_form.cleaned(second="no", nomination_days="7"),
                                    rule_form.TREASURER)["elections"]["Treasurer"]
        self.assertNotIn("second", filed)
        self.assertNotIn("nomination_days", filed)

    def test_a_trustee_who_may_second_is_offered_the_button_and_the_nominator_is_not(self):
        """TAR-1: VU2. Another trustee sees Needs a second and the button; the person who nominated sees no button."""
        row = base.nominated(base.PRIYA, "Priya Nair", by="Kit Vale", accepted=True) | {"nominator": KIT, "seconded_by": None}
        panel, page = self.panel(row)
        self.assertEqual(panel["rows"][0]["second_url"], reverse("election_second", args=(base.ORG, base.CIRCLE, base.THREAD)))
        self.assertIn("Needs a second", page)
        self.assertIn(">Second this nomination</button>", page)
        _, own = self.panel(row | {"nominator": base.ME})
        self.assertIn("Needs a second", own)
        self.assertNotIn("Second this nomination", own)

    def test_a_seconded_nomination_names_who_seconded_it(self):
        """TAR-1: VU2. Once seconded, the nomination says by whom and offers no button."""
        row = base.nominated(base.PRIYA, "Priya Nair", accepted=True) | {"nominator": KIT, "seconded_by": "Kit Vale"}
        _, page = self.panel(row)
        self.assertIn("Seconded by Kit Vale", page)
        self.assertNotIn("Second this nomination", page)

    def test_after_nominations_close_an_unseconded_name_is_said_not_to_have_gone_to_the_vote(self):
        """TAR-1: direction 125 box 2. A name without a second is shown as Not seconded, and the page says why it is absent."""
        row = base.nominated(base.PRIYA, "Priya Nair", accepted=True) | {"nominator": KIT, "seconded_by": None}
        _, page = self.panel(row, phase="VOTING")
        self.assertIn("Not seconded", page)
        self.assertIn("A name that was not seconded did not go to the vote.", page)
