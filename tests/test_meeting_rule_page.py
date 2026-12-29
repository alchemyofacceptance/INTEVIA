from unittest.mock import patch

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import meeting_rules as rules, models
from src.intevia.services.clock import database_now
from tests import test_board_discussion_count as counts
from tests.s015_0021_support import register_test_learner
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class MeetingRulePageTests(TransactionTestCase):
    board = counts.BoardDiscussionCountTests.board

    def setUp(self):
        self.lo, _, (self.a, self.b, self.c), self.board_record = self.board(size=3)
        self.url = reverse("board_meeting_rules", args=[self.lo.organism_id])
        self.coordinator = signed_in(self.a)
        self.trustee = signed_in(self.b)

    def row(self, response, line):
        return next(row for row in response.context["rows"] if row["line"] == line)

    def press(self, client, action, row, **values):
        return client.post(self.url, dict(action=action, line=row["line"], mark=row["mark"], **values))

    def source(self, words):
        return {"clauses": [dict(id=1, number="15", heading="Board meetings", section="",
                                 omitted="", facts=[], words=words)]}

    def test_two_people_check(self):
        """A Coordinator's confirmation and another trustee's agreement appear on the page and its path."""
        page = self.coordinator.get(self.url)
        self.assertEqual(len(page.context["rows"]), 8)
        row = self.row(page, "quorum")
        self.assertEqual(row["action"], "confirm")
        self.assertRedirects(self.press(self.coordinator, "confirm", row), self.url)
        row = self.row(self.trustee.get(self.url), "quorum")
        self.assertEqual(row["action"], "agree")
        self.assertRedirects(self.press(self.trustee, "agree", row), self.url)
        page = self.coordinator.get(self.url)
        self.assertTrue(self.row(page, "quorum")["settled"])
        self.assertContains(page, "Confirmed by")
        self.assertContains(page, "Agreed by")
        self.assertContains(page, "The path here")
        self.assertEqual(len(page.context["history"]), 2)

    def test_same_person(self):
        """The Coordinator cannot both confirm and agree to a rule."""
        row = self.row(self.coordinator.get(self.url), "majority")
        self.press(self.coordinator, "confirm", row)
        page = self.coordinator.get(self.url)
        row = self.row(page, "majority")
        self.assertEqual(row["action"], "")
        self.assertContains(page, "A different trustee must agree.")
        self.assertEqual(self.press(self.coordinator, "agree", row).status_code, 409)
        self.assertFalse(models.MeetingAgreement.objects.filter(rule__board=self.board_record).exists())

    def test_member_and_stranger(self):
        """An ordinary member and a person outside the organisation cannot read this page."""
        for person in (add_member(self.lo), register_test_learner(username="meeting-rule-page-stranger")):
            self.assertEqual(signed_in(person).get(self.url).status_code, 404)

    def test_unclear_quorum(self):
        """An unclear quorum asks for an existing dated minute without treating it as a settled quorum."""
        words = "The quorum varies."
        with patch.object(rules, "sources", return_value=self.source(words)):
            page = self.coordinator.get(self.url)
            row = self.row(page, "quorum")
            self.assertContains(page, "Clause 15")
            self.assertContains(page, words)
            self.assertContains(page, "The Board needs to check this clause before a vote can start.")
            self.assertContains(page, "Give the reference and date of an existing minute.")
            self.assertEqual(self.press(self.coordinator, "confirm", row).status_code, 409)
            self.assertRedirects(self.press(self.coordinator, "confirm", row, minute="Minute 4",
                                          minute_on=database_now().date().isoformat()), self.url)
            row = self.row(self.trustee.get(self.url), "quorum")
            self.assertRedirects(self.press(self.trustee, "agree", row), self.url)
            self.assertFalse(self.row(self.coordinator.get(self.url), "quorum")["settled"])

    def test_changed_words(self):
        """Changed words refuse the old press while showing the current clause and retaining the typed minute."""
        with patch.object(rules, "sources", return_value=self.source("The quorum varies.")):
            row = self.row(self.coordinator.get(self.url), "quorum")
        with patch.object(rules, "sources", return_value=self.source("The quorum depends on the business.")):
            page = self.press(self.coordinator, "confirm", row, minute="Minute 7",
                              minute_on=database_now().date().isoformat())
            self.assertContains(page, "Nothing was changed.", status_code=409)
            self.assertContains(page, "The quorum depends on the business.", status_code=409)
            self.assertContains(page, "Minute 7", status_code=409)
            self.assertFalse(models.MeetingRule.objects.filter(board=self.board_record).exists())

    def test_rounding(self):
        """A greater-of share is previewed without writing and its rounding is recorded with the displayed mark."""
        words = "The quorum is three trustees or one third of the total number of trustees, whichever is greater."
        with patch.object(rules, "sources", return_value=self.source(words)):
            row = self.row(self.coordinator.get(self.url), "quorum")
            self.assertEqual(row["action"], "preview")
            page = self.press(self.coordinator, "preview", row, rounding="UP")
            row = self.row(page, "quorum")
            self.assertEqual(row["action"], "confirm")
            self.assertFalse(models.MeetingRule.objects.filter(board=self.board_record).exists())
            self.assertRedirects(self.press(self.coordinator, "confirm", row, rounding="UP"), self.url)
            saved = models.MeetingRule.objects.get(board=self.board_record, line="quorum")
            self.assertEqual(saved.evidence["rounding"], "UP")

    @override_settings(INTEVIA_BOARD_MEETINGS=False)
    def test_switch_off(self):
        """The route is unavailable while the feature switch is off."""
        self.assertEqual(self.coordinator.get(self.url).status_code, 404)
        self.assertEqual(self.coordinator.post(self.url, {}).status_code, 404)
