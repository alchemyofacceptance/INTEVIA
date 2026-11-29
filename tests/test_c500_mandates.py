"""Only the current, addressed typed mandate may initiate its Topic."""
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from src.intevia.services import bundled_ballots as bundles, cq, discussion, policy_proposals
from tests.test_c500_bundle import payment


@transaction.atomic
def read_mandate(scope):
    _,board=policy_proposals._admit(scope["credential"],scope["organism_uuid"],scope["circle_uuid"],scope["thread_uuid"],None)
    return bundles.mandate(board,scope["thread_uuid"])


class MandateTests(TransactionTestCase):
    def test_pair_cannot_go_forward_ordinary_or_with_a_substituted_version(self):
        signed, scope, opening = payment(self)
        bundles.form(payment_opening=opening, **signed)
        mandate = read_mandate(scope)
        with self.assertRaises(cq.CQRefused):
            cq.put_forward(**scope,request_uuid=uuid4(),version_uuid=opening)
        with self.assertRaises(cq.CQRefused):
            cq.put_forward(**scope,request_uuid=uuid4(),version_uuid=opening,attachment=mandate | {"pair":str(uuid4())})
        key=cq.put_forward(**scope,request_uuid=uuid4(),version_uuid=opening,attachment=mandate)
        row,=discussion._rows("SELECT facts->'mandate'->>'kind' AS kind FROM public.core_cqact WHERE act_uuid=%s",[key])
        self.assertEqual(row["kind"],"BUNDLED_BALLOT")

    def test_policy_only_binds_its_signature_and_untyped_topic_refuses_it(self):
        signed, ordinary, opening=payment(self)
        signed.update(origin_kind="POLICY",origin_thread=None)
        thread=policy_proposals.start_revision(title="Consider a revision",**signed)
        scope=ordinary | dict(thread_uuid=thread)
        row,=discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",[thread])
        att=read_mandate(scope)
        with self.assertRaises(cq.CQRefused):
            cq.put_forward(**ordinary,request_uuid=uuid4(),version_uuid=opening,attachment=att)
        key=cq.put_forward(**scope,request_uuid=uuid4(),version_uuid=row["version_uuid"],attachment=att)
        fact,=discussion._rows("SELECT facts->'mandate'->>'policy' AS proposal FROM public.core_cqact WHERE act_uuid=%s",[key])
        self.assertEqual(fact["proposal"],str(signed["request_uuid"]))
