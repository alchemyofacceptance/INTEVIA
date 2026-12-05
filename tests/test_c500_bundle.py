"""Use an actual human payment opening and a separately signed Policy. CARE is optional."""
from uuid import uuid4

from django.test import TransactionTestCase

from src.intevia.services import bundled_ballots as bundles, cq, discussion, policy_proposals
from tests.test_c500_signature import reviewed
from tests import test_cq_clarity as clarity


def payment(case, *, prepared_board=None):
    signature = reviewed(case, prepared_board=prepared_board)
    scope = {key: signature[key] for key in ("credential", "organism_uuid", "circle_uuid")}
    journey, _, topic = clarity.CQClarityTests.topic(case, scope, markdown="Approve the £84 door repair.")
    signature.update(origin_kind="LIVE_PAYMENT", origin_thread=journey["thread_uuid"])
    return signature, journey, topic["version"]


class FormationTests(TransactionTestCase):
    def test_human_formation_and_old_form(self):
        signature, journey, opening = payment(self)
        thread = bundles.form(payment_opening=opening, **signature)
        self.assertEqual(bundles.form(payment_opening=opening, **signature), thread)
        parts = discussion._rows("SELECT purpose,version_id FROM public.c500_initial_parts WHERE thread_uuid=%s ORDER BY position", [thread])
        self.assertEqual([p["purpose"] for p in parts], ["POLICY", "PAYMENT"])
        self.assertEqual(parts[1]["version_id"], opening)
        with self.assertRaises(cq.CQRefused):
            cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening)

    def test_stale_opening_and_spent_offer(self):
        signature, journey, opening = payment(self)
        with self.assertRaisesMessage(policy_proposals.ProposalRefused, "changed"):
            bundles.form(payment_opening=uuid4(), **signature)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening)
        with self.assertRaisesMessage(policy_proposals.ProposalRefused, "already gone forward"):
            bundles.form(payment_opening=opening, **signature)
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500bundle WHERE thread_uuid=%s", [journey["thread_uuid"]]))

    def test_formation_and_plain_initiation_both_lock_orders(self):
        """The old signed put-forward and human formation cannot both win on a live payment."""
        from functools import partial

        for formation_wins in (True,False):
            signed,scope,opening=payment(self)
            form=partial(bundles.form,payment_opening=opening,**signed)
            plain=partial(cq.put_forward,**scope,request_uuid=uuid4(),version_uuid=opening)
            first,second=(form,plain) if formation_wins else (plain,form)
            _,loser=clarity.CQClarityTests.contended_commands(self,first,second)
            with self.assertRaises(cq.CQRefused if formation_wins else policy_proposals.ProposalRefused):
                loser.result()
            result,=discussion._rows("""SELECT
               EXISTS(SELECT FROM public.core_c500bundle WHERE thread_uuid=%s) AS formed,
               EXISTS(SELECT FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE') AS started,
               EXISTS(SELECT FROM public.core_heldpolicyproposal WHERE request_uuid=%s) AS signed""",
               [scope["thread_uuid"],scope["thread_uuid"],signed["request_uuid"]])
            self.assertEqual((result["formed"],result["started"],result["signed"]),
                             (formation_wins,not formation_wins,formation_wins))

    test_formation_and_plain_initiation_both_lock_orders.ISOLATION_FULL_CAPTURE=True
