"""Each accepted edit advances one part and requires a fresh personal Policy declaration."""
from uuid import uuid4

from django.test import TransactionTestCase

from src.intevia.services import bundled_ballots as bundles, discussion, policy_proposals
from tests.test_c500_bundle import payment


class EditionTests(TransactionTestCase):
    def test_stale_pair_and_personal_declaration(self):
        signed, scope, opening = payment(self)
        thread = bundles.form(payment_opening=opening, **signed)
        before = signed["request_uuid"]
        args = dict(**scope,purpose="POLICY",predecessor=before,request_uuid=uuid4(),
                    wording="[#approval] Confirm repairs at a Board meeting.",affirm=False)
        with self.assertRaisesMessage(policy_proposals.ProposalRefused,"Confirm your declaration"):
            bundles.edit(**args)
        args["affirm"] = True
        updated = bundles.edit(**args)
        self.assertEqual(bundles.edit(**args),updated)
        with self.assertRaisesMessage(policy_proposals.ProposalRefused,"pair has changed"):
            bundles.edit(**(args | {"request_uuid":uuid4()}))
        self.assertEqual(bundles.edit(**(args | {"predecessor":updated,"request_uuid":uuid4()})),updated)
        row, = discussion._rows("SELECT * FROM public.c500_version_words WHERE pair=%s",[updated])
        self.assertEqual(row["payment_version"],opening)
        self.assertEqual(row["policy_version"],updated)
        self.assertEqual(row["policy_words"],args["wording"])
        final = bundles.edit(**(args | dict(predecessor=updated,request_uuid=uuid4(),purpose="PAYMENT",
                                            wording="Pay £84 for the repaired door.",affirm=False)))
        last, = discussion._rows("SELECT * FROM public.c500_version_words WHERE pair=%s",[final])
        self.assertEqual(last["policy_version"],updated)
        self.assertEqual(last["payment_version"],final)
        count, = discussion._rows("SELECT count(*) AS n FROM public.c500_pairs WHERE thread_uuid=%s",[thread])
        self.assertEqual(count["n"],3)
