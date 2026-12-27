"""Direction 358: what a withdrawal does: it leaves no split, voids the count, warns first and can come too late."""
from datetime import timedelta
from unittest.mock import patch

from django.db import DatabaseError
from django.test import override_settings
from django.urls import reverse

from core import election_pages as pages
from intevia.test_postgresql_backend import clock
from src.intevia.services import cq, cq_reads, discussion, elections
from src.intevia.services import election_pages as reads
from src.intevia.services.organism_office_consent_service import OfficeAppointmentConsentService
from tests import election_support as fx, test_election_proposal as proposal, test_election_second as second
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class WithdrawalTests(proposal.helpers()):
    def test_a_stopped_withdrawal_leaves_no_split(self):
        """85. A stopped withdrawal leaves the recorded acts and slate unchanged; repeating the same form withdraws the nominee."""
        self.nominated()
        self.answer("accept")
        standing = self.answering()
        before = self.recorded()
        with patch.object(elections, "withdraw", side_effect=DatabaseError("controlled stop")) as stopped:
            self.answer("withdraw", standing)
        stopped.assert_called_once()
        self.assertEqual(self.recorded(), before)
        self.assertEqual(len(elections.slate(**self.scope)), 1)
        self.answer("withdraw", standing)
        self.assertTrue(self.row()["withdrawn"])
        self.assertEqual(self.recorded()[1], ["WITHDRAW"])
        self.assertEqual(elections.slate(**self.scope), [])

    def test_a_cancelled_ballot_has_no_member_totals(self):
        """86. After one of three votes, the cancelled result hides the tested member totals while the permanent act retains participation."""
        self.nominated()
        self.voting()
        self.answer("withdraw")
        view = self.scope | {"credential": self.third.credential}
        result = cq_reads.vote_status(**view)["result"]
        post = cq_reads.result_post(**view, result_uuid=result["post_uuid"], detail=True)
        for output in (result, post):
            self.assertEqual(output["count"]["kind"], "NO_DECISION_SLATE_CHANGED")
            self.assertFalse(output["count"].get("totals"))
            self.assertNotIn("participated", output["count"])
            self.assertNotIn("1 of 3", output["markdown"])
        url = reverse("discussion_result", args=(self.lo.organism_id, self.board.circle_uuid,
                                                view["thread_uuid"], result["post_uuid"]))
        for address in (url, self.place):
            html = self.other.get(address).content
            self.assertTrue(b"A candidate withdrew" in html)
            self.assertFalse(b"1 of 3" in html or b": 1 vote" in html)
        self.assertEqual(discussion._rows("""SELECT facts->'count'->>'participated' AS n FROM public.core_cqact
                         WHERE thread_uuid=%s AND operation='SETTLE'""", [view["thread_uuid"]]), [{"n": "1"}])

    def test_withdrawal_warns_before_the_button(self):
        """358. Before voting, the nomination page places the warning about withdrawal during voting before the withdrawal button."""
        self.nominated()
        self.answer("accept")
        html = self.mine.get(self.place).content
        self.assertTrue(0 <= html.find(b"If you withdraw during voting, the vote ends") < html.index(b"Withdraw my name"))

    def test_a_late_withdrawal_is_refused_before_the_office_write(self):
        """84. When the final vote arrives during withdrawal, the office write is not attempted and the withdrawal is refused."""
        self.nominated()
        self.answer("accept")
        form = self.answering()
        ballot = fx.end_preparation_by_rule(self.scope)
        for who in self.trustees[:2]:
            fx.cast(self.scope, ballot, who, "NOT_QUALIFIED")
        send = pages._office_answer

        def final_vote(*args, **kwargs):
            fx.cast(self.scope, ballot, self.third, "NOT_QUALIFIED")
            return send(*args, **kwargs)

        # A rollback after attempting the office write would also leave an empty ledger.
        with patch.object(pages, "_office_answer", final_vote), patch.object(
                OfficeAppointmentConsentService, "_execute", autospec=True,
                side_effect=OfficeAppointmentConsentService._execute) as office:
            reply = self.answer("withdraw", form)
        office.assert_not_called()
        self.assertEqual(cq.phase(**self.scope)["phase"], "RESULT")
        self.assertTrue(cq.MESSAGES["ELECT_SLATE_LOCKED"] in reply.content.decode())
        self.assertEqual(self.recorded()[1], [])

    def test_withdraw_is_not_offered_once_the_voting_deadline_has_passed(self):
        """403. Once the voting deadline has passed, no withdrawal button is offered and the old form changes no recorded acts."""
        self.nominated()
        self.voting()
        form = self.answering()
        self.assertIn("withdraw_url", form)
        clock.advance_to(reads.nominations(**self.scope)["deadline"] + timedelta(minutes=1))
        self.mine = signed_in(self.nominee)
        self.assertEqual(reads.nominations(**self.scope)["phase"], "VOTING")
        self.assertNotIn("withdraw_url", list(self.answering()))
        before = self.recorded()
        self.answer("withdraw", form)
        self.assertEqual(self.recorded(), before)

    def test_only_a_name_on_the_ballot_can_be_withdrawn_during_voting(self):
        """403. During voting, an accepted but unseconded nominee has no withdrawal button; a seconded candidate does."""
        owner = fx.owner

        def second_required(**kwargs):
            kwargs["rules"]["Chair"]["second"] = True
            return owner(**kwargs)

        with patch.object(fx, "owner", second_required):
            self.nominated()
        self.answer("accept")
        self.assertIn("withdraw_url", list(self.answering()))
        self.assertEqual(self.other.post(self.url, self.form(self.other.get(self.url), self.third)).status_code, 303)
        name = reads.nominations(**self.scope)["rows"][-1]["nomination"]
        second.ElectionSecondTests.second(self, self.scope, self.proposer, name)
        self.assertTrue(fx.end_preparation_by_rule(self.scope))
        self.assertEqual(reads.nominations(**self.scope)["phase"], "VOTING")
        self.assertNotIn("withdraw_url", list(self.answering()))
        other = next(r for r in self.other.get(self.place).context["election"]["rows"] if r["own"])
        self.assertIn("withdraw_url", list(other))
