"""Direction 358: one nomination has one office proposal. The other two modules borrow this one's helpers."""
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import election_pages as pages, models
from src.intevia.services import cq, elections
from src.intevia.services import election_pages as reads
from tests import election_support as fx, test_election_answers as answers
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class OneProposalTests(TransactionTestCase):
    for name in ("begin", "leave", "on_board", "topic", "start", "form", "slate", "nominated",
                 "row", "answering", "press", "voting", "recorded"):
        locals()[name] = getattr(answers.TheButtonsOwnWordTests, name)

    def answer(self, verb, form=None):
        row = form or self.answering()
        return self.press(row[verb + "_url"], row)

    def proposals(self):
        return models.ContextualRoleAssignment.objects.filter(
            membership__identity=self.nominee, role_definition=self.chair_office).count()

    def test_a_second_election_gets_its_own_proposal(self):
        """84. After a first election ends without a qualified nominee, a second nomination for the same office is accepted with a different office record."""
        self.nominated()
        self.answer("accept")
        old = self.row()
        ballot = fx.end_preparation_by_rule(self.scope)
        for trustee in self.trustees:
            fx.cast(self.scope, ballot, trustee, "NOT_QUALIFIED")
        self.assertEqual(cq.phase(**self.scope)["phase"], "RESULT")
        asks = self.clients[0]
        self.assertEqual(asks.post(self.url, self.form(asks.get(self.url), self.nominee)).status_code, 303)
        self.scope["thread_uuid"] = self.slate()[0]
        self.place = reverse("discussion_topic", args=(self.lo.organism_id, self.board.circle_uuid, self.scope["thread_uuid"]))
        self.answer("accept")
        current = self.row()
        self.assertTrue(current["accepted"])
        self.assertNotEqual(current["nomination"], old["nomination"])
        self.assertIsNotNone(old["assignment"])
        self.assertIsNotNone(current["assignment"])
        self.assertNotEqual(current["assignment"], old["assignment"])

    def test_decline_after_an_interrupted_accept_leaves_no_spare_proposal(self):
        """88. A stopped acceptance followed by a decline leaves the nomination withdrawn and adds no office proposal."""
        self.nominated()
        first, second = self.answering(), self.answering()
        before = self.proposals()
        with patch.object(elections, "consent", side_effect=DatabaseError("controlled stop")) as stopped:
            self.answer("accept", first)
        stopped.assert_called_once()
        self.assertEqual(self.proposals(), before)
        self.assertFalse(self.row()["accepted"])
        self.answer("decline", second)
        self.assertTrue(self.row()["withdrawn"])
        self.assertEqual(self.proposals(), before)

    def test_an_old_office_consent_can_be_withdrawn_without_accepting(self):
        """89. A previously consented office proposal is shown on both pages and can be withdrawn without an election acceptance."""
        self.begin(seated=True, leaves=False)
        self.third = self.trustees[2]
        self.other = signed_in(self.third)
        self.scope = fx.call(self, self.on_board(self.founder), self.citation, provision="Chair", place="CHAIR")
        self.place = reverse("discussion_topic", args=(self.lo.organism_id, self.board.circle_uuid, self.scope["thread_uuid"]))
        made = fx.office_proposal(self.lo, self.founder, self.third, self.chair_office, self_proposed=False)
        fx.nominate(self.scope, self.third, by=self.founder, assignment=made.assignment_uuid)
        office = reverse("office_page", args=(self.lo.organism_id, self.chair_office.role_uuid))
        for client in (self.other, signed_in(self.founder), signed_in(self.trustees[0])):
            self.assertTrue(b"Agreed to hold the office of Chair" in client.get(office).content)
            self.assertTrue(b"Agreed to hold the office of Chair" in client.get(self.place).content)
        row = next(r for r in self.other.get(self.place).context["election"]["rows"] if r["own"])
        self.assertNotIn("decline_url", row)
        self.other.post(row["withdraw_url"], {"command": row["command"]}, follow=True)
        last = reads.nominations(**self.scope)["rows"][-1]
        self.assertTrue(last["withdrawn"])
        self.assertFalse(last["accepted"])
        self.assertEqual(list(models.OfficeAppointmentConsent.objects.filter(assignment=made).order_by("pk")
                              .values_list("action", flat=True)), ["CONSENT", "WITHDRAW"])

    def test_the_writer_refuses_a_second_claim_on_the_assignment(self):
        """84. After withdrawal, a self-nomination cannot reuse the previous nomination's office record."""
        self.nominated()
        self.answer("accept")
        old = self.row()
        mine = self.scope | {"credential": self.nominee.credential}
        elections.withdraw(**mine, request_uuid=uuid4(), nomination_uuid=old["nomination"])
        with self.assertRaisesMessage(cq.CQRefused, cq.MESSAGES["ELECT_CANDIDATE"]):
            fx.nominate(self.scope, self.nominee, assignment=old["assignment"])

    def test_a_repeated_nomination_after_a_decline_is_not_said_to_stand(self):
        """402. Repeating a nomination form after a decline makes no new recorded act and says the form is out of date."""
        self.nominated()
        client = self.clients[0]
        panel = client.get(self.place).context["election"]
        data = {"command": panel["command"], "person": str(self.third.identity_id), "statement": ""}
        client.post(panel["nominate_url"], data, follow=True)
        row = next(r for r in self.other.get(self.place).context["election"]["rows"] if r["own"])
        self.other.post(row["decline_url"], {"command": row["command"]}, follow=True)
        before = self.recorded()
        self.assertEqual(before[0].count("ELECT_WITHDRAW"), 1)
        again = client.post(panel["nominate_url"], data, follow=True)
        self.assertEqual(self.recorded(), before)
        self.assertNotContains(again, "is nominated, and is a candidate once they accept.")
        self.assertContains(again, pages.NOT_UP_TO_DATE)


def helpers():
    """The class's helpers without its tests, so that the other two modules read the same flow."""
    held = {name: value for name, value in vars(OneProposalTests).items()
            if not name.startswith(("test_", "__")) and name not in ("_classSetupFailed", "_class_cleanups")}
    return type("OneProposalHelpers", (TransactionTestCase,), held)
