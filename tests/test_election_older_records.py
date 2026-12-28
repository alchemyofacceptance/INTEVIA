"""Directions 358 and 396: what older records and removed people still show, and what a person can still do."""
from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.test import override_settings
from django.urls import reverse

from core import models, support
from intevia.test_postgresql_backend import clock
from src.intevia.services import election_pages as reads
from src.intevia.services.organism_office_consent_service import OfficeAppointmentConsentService
from tests import election_support as fx, test_election_proposal as proposal
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class OlderRecordTests(proposal.helpers()):
    def leave_and_stand_again(self):
        """The nominee's one button ends the old nomination. Then they are named again, with an office record of their own."""
        old = self.row() if self.row()["person"] == self.nominee.identity_id else reads.nominations(**self.scope)["rows"][-1]
        self.assertNotIn(self.nominee.identity_id, {p["person"] for p in self.clients[0].get(self.url).context["people"]})
        mine = next(r for r in self.answering_all() if r.get("withdraw_url"))
        self.answer("withdraw", mine)
        self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), self.nominee)).status_code, 303)
        self.answer("accept", next(r for r in self.answering_all() if r.get("accept_url")))
        new = reads.nominations(**self.scope)["rows"][-1]
        self.assertEqual((new["accepted"], new["shared"], new["assignment"] == old["assignment"]), (True, False, False))

    def answering_all(self):
        return [r for r in self.mine.get(self.place).context["election"]["rows"] if r["own"]]

    def test_a_withdrawal_that_only_the_office_recorded_can_be_finished(self):
        """91. An unfinished withdrawal is named on two pages; the nominee can finish it, stand again and accept a new office record."""
        self.nominated()
        self.answer("accept")
        assignment = models.ContextualRoleAssignment.objects.get(assignment_uuid=self.row()["assignment"])
        OfficeAppointmentConsentService(authority=fx.board.authority(), clock=fx.support.database_now).record_office_consent(
            fx.office.SROfficeActionTests()._consent_command(assignment.membership, assignment, "WITHDRAW"))
        self.assertContains(self.mine.get(self.place), "Your withdrawal is not finished.")
        self.assertContains(self.mine.get(self.url), "Withdrawal unfinished")
        self.leave_and_stand_again()
        self.assertEqual(self.recorded()[1], ["WITHDRAW"])

    def only_the_office_recorded(self):
        """Accept, keep the Withdraw form that the page then draws, and withdraw at the office alone."""
        self.nominated()
        self.answer("accept")
        form = self.answering()
        assignment = models.ContextualRoleAssignment.objects.get(assignment_uuid=self.row()["assignment"])
        OfficeAppointmentConsentService(authority=fx.board.authority(), clock=fx.support.database_now).record_office_consent(
            fx.office.SROfficeActionTests()._consent_command(assignment.membership, assignment, "WITHDRAW"))
        self.assertTrue(self.row()["half_left"])
        return form

    def test_a_withdraw_button_drawn_before_the_office_act_finishes_the_withdrawal(self):
        """400. Pressing the previously drawn withdrawal button twice finishes the election withdrawal once and leaves one office withdrawal."""
        form = self.only_the_office_recorded()
        for _ in range(2):
            self.answer("withdraw", form)
            self.assertFalse(self.row()["half_left"])
            self.assertEqual(self.recorded()[0].count("ELECT_WITHDRAW"), 1)
            self.assertEqual(self.recorded()[1], ["WITHDRAW"])

    def test_an_unfinished_withdrawal_can_be_finished_after_nominations_close(self):
        """401. After nominations close, the page still reports an unfinished withdrawal and the nominee can finish it."""
        self.only_the_office_recorded()
        clock.advance_to(reads.nominations(**self.scope)["deadline"] + timedelta(minutes=1))
        self.mine = signed_in(self.nominee)
        self.assertFalse(reads.nominations(**self.scope)["open"])
        self.assertContains(self.mine.get(self.place), "Your withdrawal is not finished.")
        self.answer("withdraw")
        self.assertFalse(self.row()["half_left"])
        self.assertEqual(self.recorded()[1], ["WITHDRAW"])

    def test_a_nominee_whose_office_record_is_shared_can_leave_and_stand_again(self):
        """91. Withdrawing a shared later nomination and standing again leaves the earlier nomination and office record unchanged."""
        self.nominated()
        self.answer("accept")
        old = self.row()
        old_thread = self.scope["thread_uuid"]
        ballot = fx.end_preparation_by_rule(self.scope)
        for trustee in self.trustees:
            fx.cast(self.scope, ballot, trustee, "NOT_QUALIFIED")
        self.other.post(self.url, self.form(self.other.get(self.url), self.third))
        self.scope["thread_uuid"] = self.slate()[0]
        self.place = reverse("discussion_topic", args=(self.lo.organism_id, self.board.circle_uuid, self.scope["thread_uuid"]))
        with connection.cursor() as cursor:  # As it could be written before migration 0320.
            cursor.execute("ALTER TABLE public.core_cqact DISABLE TRIGGER elect_proposal_once")
            try:
                fx.nominate(self.scope, self.nominee, assignment=old["assignment"])
            finally:
                cursor.execute("ALTER TABLE public.core_cqact ENABLE TRIGGER elect_proposal_once")
        first_scope = self.scope | {"thread_uuid": old_thread}
        first_before = reads.nominations(**first_scope)["rows"][0]
        self.assertEqual(first_before["nomination"], old["nomination"])
        self.assertTrue(first_before["accepted"])
        self.assertFalse(first_before["withdrawn"])
        self.assertEqual(first_before["assignment"], old["assignment"])
        assignment = models.ContextualRoleAssignment.objects.get(assignment_uuid=old["assignment"])
        before_state = assignment.state
        before_events = list(models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=assignment).order_by("pk").values_list("event_uuid", "action"))
        before_consents = list(models.OfficeAppointmentConsent.objects.filter(assignment=assignment).order_by("pk")
                               .values_list("consent_uuid", "action"))
        self.leave_and_stand_again()
        self.assertEqual(self.recorded()[1], [])
        self.assertEqual(reads.nominations(**first_scope)["rows"][0], first_before)
        assignment.refresh_from_db()
        self.assertEqual(assignment.state, before_state)
        self.assertEqual(list(models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=assignment).order_by("pk").values_list("event_uuid", "action")), before_events)
        self.assertEqual(list(models.OfficeAppointmentConsent.objects.filter(assignment=assignment).order_by("pk")
                              .values_list("consent_uuid", "action")), before_consents)

    def test_the_result_names_an_elected_past_trustee_as_the_nominations_beside_it_do(self):
        """Direction 396 and ruling WX1: after a name is cut and kept for the Board, the result post and nomination data show that kept name."""
        self.nominated()
        self.answer("accept")
        ballot = fx.end_preparation_by_rule(self.scope)
        for trustee in self.trustees:
            fx.cast(self.scope, ballot, trustee)
        request = support.ask_removal(self.nominee, key=uuid4())
        with connection.cursor() as cursor:  # The press's own steps for a name: it is cut, and kept for the Board.
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [self.nominee.pk])
        models.Identity.objects.filter(pk=self.nominee.pk).update(display_name="")
        models.KeptName.objects.create(identity=self.nominee, living_organism=self.lo, name="Perpetua Oddfellow",
                                       request=request, at=support._now())
        page = self.clients[0].get(self.place)
        self.assertContains(page, "Elected member: Perpetua Oddfellow.")
        self.assertEqual([row["name"] for row in page.context["election"]["rows"]], ["Perpetua Oddfellow"])
        self.assertNotContains(page, "Former member")
