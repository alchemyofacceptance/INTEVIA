"""Disclosure boundaries for office citations on the Policy chooser."""

from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from core import policy_suggestions as page
from src.intevia.services import care_assistance, care_discussion, discussion, discussion_posts
from src.intevia.services import member_navigation, office_record


class ChoiceEvidenceTests(SimpleTestCase):
    def setUp(self):
        self.reader = object()
        self.org, self.circle, self.thread, self.pin = (uuid4() for _ in range(4))
        self.law = dict(binding=uuid4(), version_number=2, act=uuid4(), library_reference="duties",
                        content="[#approval] Ask the Board.\n[#term] One year.\n[#payment-result] Private result")
        self.row = dict(binding=self.law["binding"], version=2, adoption_record=self.law["act"],
                        adopting_body=self.org, library_reference="duties", version_link=True,
                        status="in_force_now", locator="approval", clause="Ask the Board.")
        office = dict(office_definition_uuid=self.pin, label="Treasurer")
        self.directory = self.enterContext(patch.object(member_navigation, "member_navigation",
                                                       return_value=dict(board_offices=[office], linked_office=office)))
        self.access = self.enterContext(patch.object(care_assistance, "read_assistance", return_value={"enabled": False}))
        self.read = self.enterContext(patch.object(office_record, "_provisions"))

    def evidence(self, *rows):
        self.read.return_value = (rows, [])
        return page._choice_evidence(self.reader, self.org, self.circle, None, None, [self.law])

    def test_exact_current_adoption_only(self):
        """Matching words cannot substitute for the listed binding, version, adoption and current status."""
        self.assertEqual(self.evidence(self.row), {self.law["binding"]: ("Ask the Board.", None)},
                         "The single current citation should establish the control case with assistance off.")
        for field, other in (("version", 1), ("binding", uuid4()), ("adoption_record", uuid4()),
                             ("adopting_body", uuid4()), ("library_reference", "elsewhere"),
                             ("status", "cited_at_definition"), ("clause", "Earlier words.")):
            with self.subTest(field=field):
                self.assertEqual(self.evidence(self.row | {field: other}), {},
                                 f"A different {field} must leave the row without evidence.")

    def test_withheld_destinations_confer_no_evidence(self):
        """A listed Policy cannot expose a withheld law destination or a refused office."""
        self.assertEqual(self.evidence(self.row | {"version_link": False}), {},
                         "An unavailable version must supply neither text nor a marker.")
        self.read.reset_mock()
        self.access.side_effect = care_assistance.SettingRefused("CARE_SETTING_UNAVAILABLE")
        self.assertEqual(self.evidence(self.row), {}, "A refused office must leave no evidence.")
        self.assertFalse(self.read.called, "Office provisions must not be read after refusal.")
        self.directory.side_effect = member_navigation.NavigationUnavailable()
        self.access.reset_mock()
        self.assertEqual(self.evidence(self.row), {}, "Missing office navigation must leave plain links.")
        self.assertFalse(self.access.called, "An absent directory must stop the office lookup.")

    def test_no_result_address_or_ambiguous_clause(self):
        """No protected payment reference or arbitrarily selected clause may reach a row."""
        protected = self.row | {"locator": "payment-result", "clause": "Private result"}
        self.assertEqual(self.evidence(protected), {}, "A payment reference must never become ordinary words.")
        second = self.row | {"locator": "term", "clause": "One year."}
        self.assertEqual(self.evidence(self.row, second), {}, "Two distinct clauses give no unique answer.")
        self.law["content"] += "\n[#approval] Different words."
        self.assertEqual(self.evidence(self.row), {}, "A repeated locator must not release its first occurrence.")

    def test_unpinned_evidence_needs_current_visible_payment(self):
        """An earlier opening, hidden post or unavailable observation cannot identify a payment office."""
        payment = dict(version_uuid=uuid4())
        opening = dict(payment, hidden=False, markdown="Repair the door.")
        detail = dict(topic={"title": "Payment"}, posts=[opening])
        scope = (self.reader, self.org, self.circle, self.thread, payment)
        self.enterContext(patch.object(discussion_posts, "read_thread", return_value=detail))
        receipt = uuid4()
        receipts = self.enterContext(patch.object(discussion, "_rows", return_value=[{"receipt": receipt}]))
        live = dict(enabled=True, still_current=True, definition_uuid=self.pin)
        card = self.enterContext(patch.object(care_discussion, "payment_card", return_value=live))
        self.assertEqual(page._payment_office(*scope), self.pin,
                         "The current admitted observation must identify its office.")
        self.assertEqual(receipts.call_args.args[1], [self.thread, payment["version_uuid"]],
                         "Only this Topic and the exact reviewed opening may supply a receipt.")
        for withheld in ({}, live | {"enabled": False}, live | {"still_current": False}):
            card.return_value = withheld
            self.assertIsNone(page._payment_office(*scope), "Withheld or obsolete guidance must not identify an office.")
        detail["topic"]["office_definition_uuid"] = self.pin
        card.reset_mock()
        self.assertEqual(page._payment_office(*scope), self.pin, "An admitted pin must work with assistance off.")
        self.assertFalse(card.called, "A direct pin needs no observation.")
        opening["hidden"] = True
        self.assertIsNone(page._payment_office(*scope), "A hidden opening must not identify the office.")
        opening.update(hidden=False, version_uuid=uuid4())
        self.assertIsNone(page._payment_office(*scope), "A different opening cannot supply this payment's office.")
