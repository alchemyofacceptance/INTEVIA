"""Election rules for your Board's offices: one page, one Bylaw and one vote for every office ticked."""
# The second test replaces direction 134's refusal of two offices from one clause, which direction 139 removed.
from types import SimpleNamespace

from django.test import SimpleTestCase

from core import election_rule, election_rules
from src.intevia.services import constitution_reader as reader
from tests import test_election_rule_form as rule_form


def office(code, label, cited):
    return {"code": code, "label": label, "body": "GOVERNANCE", "who": "The Board",
            "nomination": election_rule.NOMINATION["C"], "cited": cited}


CHAIR, TREASURER, SECRETARY = office("CHAIR", "Chair", "14"), office("TREASURER", "Treasurer", "15"), office(
    "SECRETARY", "Secretary", "15")
ANSWERS = {name: value for name, value in rule_form.ANSWERS.items() if name not in ("clause", "office")}


def filled(waiting, ticked):
    return election_rules.ElectionRulesForm(ANSWERS | {"offices": ticked}, waiting=waiting)


class OneBylawForSeveralOfficesTests(SimpleTestCase):
    def test_two_offices_are_filed_in_one_bylaw_each_under_the_clause_it_cites(self):
        """Ruling WC10: one Bylaw holds the Chair under clause 14 and the Treasurer under clause 15, in every section."""
        form = filled([CHAIR, TREASURER], ["CHAIR", "TREASURER"])
        self.assertTrue(form.is_valid(), form.errors.as_text())
        wording = election_rules.bylaw(form.cleaned_data)
        self.assertEqual(wording["title"], "Election of the Board's officers")
        self.assertEqual({section: {name: entry["place"] for name, entry in wording[section].items()}
                          for section in ("elections", "recognitions", "vacancies")},
                         dict.fromkeys(("elections", "recognitions", "vacancies"), {"14": "CHAIR", "15": "TREASURER"}))
        self.assertIn("The Board elects each of these offices: Chair and Treasurer.", election_rules.words(form.cleaned_data))

    def test_offices_one_clause_creates_share_the_bylaw_each_under_the_clause_and_the_office(self):
        """Direction 139 box 1: the Treasurer and Secretary of clause 15 go in one Bylaw; the Chair keeps its plain clause."""
        form = filled([CHAIR, TREASURER, SECRETARY], ["CHAIR", "TREASURER", "SECRETARY"])
        self.assertTrue(form.is_valid(), form.errors.as_text())
        wording = election_rules.bylaw(form.cleaned_data)
        names = {"14": "CHAIR", "15 · TREASURER": "TREASURER", "15 · SECRETARY": "SECRETARY"}
        self.assertEqual({section: {name: entry["place"] for name, entry in wording[section].items()}
                          for section in ("elections", "recognitions", "vacancies")},
                         dict.fromkeys(("elections", "recognitions", "vacancies"), names))
        self.assertEqual(wording["clause"], "14, 15")

    def test_one_office_alone_gives_the_same_bylaw_as_its_own_page(self):
        """Direction 134 box 2: with one office ticked the Bylaw is word for word the single form's."""
        form = filled([CHAIR, TREASURER], ["TREASURER"])
        self.assertTrue(form.is_valid(), form.errors.as_text())
        alone = rule_form.cleaned(clause="15")
        self.assertEqual(election_rules.bylaw(form.cleaned_data), election_rule.bylaw(alone, TREASURER))

    def test_a_term_every_office_shares_is_offered_with_its_clause(self):
        """Direction 134 box 2: one year for both offices is filled in and marked as read from clause 14.3."""
        read = reader.offices([SimpleNamespace(number="14", heading="Officers", kind="", page=None, words=(
            "14.2 The trustees shall elect from among their number a Chair and a Treasurer.\n"
            "14.3 The officers hold office for a term of one year."))])
        initial, sources = election_rules.start([CHAIR, TREASURER], None, read, {})
        self.assertEqual((initial["term_length"], initial["term_unit"], sources["term_length"]), (1, "years", "14.3"))


class WaitingOfficePressTests(SimpleTestCase):
    def test_a_checked_office_that_is_no_longer_waiting_sends_nothing(self):
        """An admitted Coordinator's earlier check is overtaken by the current list; the press saves nothing."""
        from contextlib import nullcontext
        from unittest.mock import patch
        from uuid import uuid4
        from django.http import HttpResponse
        from django.test import RequestFactory
        from core import corrected_clauses, policy_add, voting_rules_page

        org, circle, category, thread = (uuid4() for _ in range(4))
        request = RequestFactory().post("/", ANSWERS | {
            "offices": ["CHAIR"], "do": "vote", "key": str(uuid4()), "shown": "checked"})
        request.user = SimpleNamespace(is_authenticated=True)
        old, new = ([CHAIR], None, {}), ([], None, {})
        with (
            patch.object(election_rules.member_navigation, "member_navigation", return_value={
                "circles": [{"kind": "GOVERNANCE", "circle_uuid": circle}], "organisation": {}}),
            patch.object(policy_add, "asking_place", return_value=(circle, category)),
            patch.object(policy_add, "standing", return_value={"board": True, "open": True}),
            patch("core.outside_meeting.meeting_only", return_value=False),
            patch.object(election_rules.transaction, "atomic", side_effect=nullcontext),
            patch.object(election_rules, "waiting_offices", side_effect=[old, new]) as waiting,
            patch.object(corrected_clauses, "read", return_value={}),
            patch.object(corrected_clauses, "note", return_value=None),
            patch.object(voting_rules_page, "for_election", return_value=([], None)),
            patch.object(voting_rules_page, "election_counts", return_value={}),
            patch.object(election_rule, "beside", return_value=([], [])),
            patch.object(election_rule, "shown_mark", return_value="checked"),
            patch.object(election_rules.discussion, "_actor"),
            patch.object(election_rules.discussion, "_lock_registered_organism"),
            patch.object(election_rules.first_laws, "proposed", return_value=[]),
            patch.object(election_rules.first_laws, "send", return_value=thread) as send,
            patch.object(election_rules, "render", side_effect=lambda req, template, context, status=200:
                         HttpResponse(context.get("problem", ""), status=status)),
        ):
            result = election_rules.rules(request, org)
        self.assertEqual(result.status_code, 409)
        self.assertContains(result, election_rule.CHANGED_SINCE, status_code=409)
        self.assertEqual(waiting.call_count, 2)
        send.assert_not_called()
