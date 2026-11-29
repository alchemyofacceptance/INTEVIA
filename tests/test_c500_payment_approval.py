"""The child addressed by a joint decision holds the exact human version and stable intent."""
from hashlib import sha256
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from src.intevia.services import bundled_ballots, cq, cq_reads, discussion
from tests.test_c500_pair_clarity import initiated
from tests.test_c500_policy_settlement import ready


def plan(ballot, result, version):
    row, = discussion._rows("SELECT public.c500_payment_plan(%s,%s,%s) AS wanted", [ballot,result,version])
    return row["wanted"]


class ApprovalChildTests(TransactionTestCase):
    def test_original_payment_has_its_author_and_no_child_is_written_at_projection(self):
        signed, scope = initiated(self, clarity=False)
        cq.mark_prepared(**scope,request_uuid=uuid4())
        ballot = cq_reads.vote_status(**scope)["ballot"]
        result = uuid4()
        first = plan(ballot,result,1000)
        self.assertEqual(first["wording"], "Approve the £84 door repair.")
        self.assertEqual(first["wording_sha256"], sha256(first["wording"].encode()).hexdigest())
        self.assertEqual(first["payment_author"], signed["credential"].intevia_identity.pk)
        self.assertEqual(first["intent"], str(scope["thread_uuid"]))
        self.assertEqual((first["result"],first["binding_id"],first["law_version"],first["position"]), (str(result),str(result),1000,2))
        self.assertEqual(plan(ballot,result,1000), first)
        self.assertEqual(discussion._rows("SELECT result FROM public.core_c500paymentapproval",[]),[])

    def test_edited_payment_is_frozen_even_if_the_policy_part_changes_next(self):
        signed, scope = initiated(self, clarity=False)
        words = "Approve £94 for the repair.\nRetain the two quotations."
        payment_version = bundled_ballots.edit(**scope,purpose="PAYMENT",predecessor=signed["request_uuid"],
            request_uuid=uuid4(),wording=words,affirm=False)
        pair_version = bundled_ballots.edit(**scope,purpose="POLICY",predecessor=payment_version,
            request_uuid=uuid4(),wording="[#approval] The Treasurer reports the repair.",affirm=True)
        cq.mark_prepared(**scope,request_uuid=uuid4())
        ballot = cq_reads.vote_status(**scope)["ballot"]
        child = plan(ballot,uuid4(),1001)
        self.assertEqual(child["wording"], words)
        self.assertEqual(child["wording_sha256"], sha256(words.encode()).hexdigest())
        self.assertEqual((child["payment_version"],child["pair_version"]), (str(payment_version),str(pair_version)))
        self.assertEqual(child["intent"], str(scope["thread_uuid"]))
        self.assertEqual(child["payment_author"],signed["credential"].intevia_identity.pk)

    def test_policy_alone_has_no_approval_and_unsourced_inserts_are_refused(self):
        _, scope, last = ready(self)
        ballot = last["ballot_uuid"]
        self.assertIsNone(plan(ballot,uuid4(),1002))
        with self.assertRaises(IntegrityError) as denied, transaction.atomic(), connection.cursor() as cur:
            cur.execute("INSERT INTO public.core_c500paymentapproval(ballot,result,law_version) VALUES(%s,%s,%s)",[ballot,uuid4(),1002])
        self.assertEqual(denied.exception.__cause__.diag.message_primary,"CQ_COMPLETE")
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("TRUNCATE public.core_c500paymentapproval")
        self.assertEqual(discussion._rows("SELECT result FROM public.core_c500paymentapproval",[]),[])

    def test_projected_child_cannot_claim_an_unrelated_ordinary_result(self):
        signed, scope = initiated(self, clarity=False)
        cq.mark_prepared(**scope,request_uuid=uuid4())
        ballot = cq_reads.vote_status(**scope)["ballot"]
        older, = discussion._rows("""SELECT act_uuid FROM public.core_cqact WHERE operation='SETTLE'
            AND organism_id=(SELECT id FROM public.core_livingorganism WHERE organism_id=%s)
            ORDER BY ordinal LIMIT 1""", [scope["organism_uuid"]])
        child = plan(ballot,older["act_uuid"],signed["head"])
        from psycopg.types.json import Jsonb
        with self.assertRaises(IntegrityError) as denied, transaction.atomic(), connection.cursor() as cur:
            cur.execute("""INSERT INTO public.core_c500paymentapproval
                SELECT p.* FROM jsonb_populate_record(NULL::public.core_c500paymentapproval,
                    %s::jsonb || jsonb_build_object('implementation',%s::uuid,'effective_at',public.intevia_clock_statement())) p""",
                [Jsonb(child),uuid4()])
        self.assertEqual(denied.exception.__cause__.diag.message_primary, "CQ_COMPLETE")
        self.assertEqual(discussion._rows("SELECT result FROM public.core_c500paymentapproval", []), [])
