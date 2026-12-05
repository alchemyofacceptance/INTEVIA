"""A joint Board vote records the exact payment under its own newly effective Policy."""
from contextlib import contextmanager
from uuid import uuid4

from django.db import DatabaseError, connection
from django.test import TransactionTestCase

from core.models import Identity, LibraryResourceVersion
from src.intevia.services import bundled_ballots, cq, cq_reads, discussion
from tests.test_c500_pair_clarity import initiated
from tests.test_c500_policy_settlement import ready, settle, voting_members
from tests.test_c500_signature import board_before_release


@contextmanager
def settlement_trial():
    """Open only the two test kinds, under the database owner, and restore the gate."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.c500_settlement_released(text)'::regprocedure)")
        original, = cursor.fetchone()
        cursor.execute(original.replace("SELECT false",
            "SELECT kind IN ('BUNDLED_BALLOT','PUBLISH_AND_ADOPT_POLICY')"))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(original)


def joint_ready(case, *, edited=False, choice="QUALIFIED", skip_signer=False, prepared_board=None):
    signed, scope = initiated(case, clarity=False, prepared_board=prepared_board)
    if edited:
        payment = bundled_ballots.edit(**scope, purpose="PAYMENT", predecessor=signed["request_uuid"],
            request_uuid=uuid4(), wording="Approve £94 for the repair.\nKeep both quotations.", affirm=False)
        pair = bundled_ballots.edit(**scope, purpose="POLICY", predecessor=payment,
            request_uuid=uuid4(), wording="[#approval] The Board reviews repair quotations.", affirm=True)
    else:
        pair = signed["request_uuid"]
        opening, = discussion._rows("SELECT payment_opening FROM public.core_c500bundle WHERE thread_uuid=%s",
                                    [scope["thread_uuid"]])
        payment = opening["payment_opening"]
    cq.mark_prepared(**scope, request_uuid=uuid4())
    ballot = cq_reads.vote_status(**scope)["ballot"]
    people = discussion._rows("SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement()) ORDER BY person", [ballot])
    people = voting_members(case, signed, people, skip_signer)
    for i, row in enumerate(people):
        last = scope | dict(credential=Identity.objects.get(pk=row["person"]).credential,
                            ballot_uuid=ballot, choice=choice, request_uuid=uuid4())
        if i < len(people)-1:
            cq.answer(**last)
    return signed, scope, last, payment, pair


def approvals(scope):
    return discussion._rows("""SELECT child.*, law.version_id AS adopted_version,
            ev.event_uuid AS adoption_event, ending.successor_id, impl.execution_xid=child.execution_xid AS same_tx,
            law.in_force_from=child.effective_at AS same_cut
        FROM public.core_c500paymentapproval child
        JOIN public.core_organismlawbinding law ON law.binding_uuid=child.binding_id
        JOIN public.core_organismlawending ending ON ending.binding_id=law.predecessor_id
        JOIN public.core_livingorganismevent ev ON ev.id=law.adoption_event_id
        JOIN public.core_cqact impl ON impl.act_uuid=child.implementation AND impl.operation='IMPLEMENT'
        WHERE child.intent=%s""", [scope["thread_uuid"]])


class JointSettlementTests(TransactionTestCase):
    def test_last_answer_adopts_before_recording_the_exact_edited_payment(self):
        signed, scope, last, payment, pair = joint_ready(self, edited=True)
        with settlement_trial():
            answer = cq.answer(**last)
            self.assertEqual(cq.answer(**last), answer)
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        child, = approvals(scope)
        self.assertEqual(child["binding_id"], result["act_uuid"])
        self.assertEqual(child["result"], child["successor_id"])
        self.assertEqual(child["adoption_event"], child["implementation"])
        self.assertEqual(child["payment_version"], payment)
        self.assertEqual(child["pair_version"], pair)
        self.assertEqual(child["wording"], "Approve £94 for the repair.\nKeep both quotations.")
        self.assertEqual(child["payment_author"], signed["credential"].intevia_identity.pk)
        self.assertEqual(child["adopted_version"], child["law_version"])
        self.assertEqual(child["position"], 2)
        self.assertTrue(child["same_tx"] and child["same_cut"])
        self.assertEqual(LibraryResourceVersion.objects.get(pk=child["law_version"]).content,
                         "[#approval] The Board reviews repair quotations.")

    def test_missing_approval_rejects_the_commit_and_restores_the_previous_head(self):
        signed, scope, last, _, _ = joint_ready(self)
        with connection.cursor() as cursor:
            cursor.execute("""CREATE FUNCTION pg_temp.suppress_payment() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN RETURN NULL; END $$""")
            cursor.execute("""CREATE TRIGGER zz_test_suppress_payment BEFORE INSERT ON public.core_c500paymentapproval
                FOR EACH ROW EXECUTE FUNCTION pg_temp.suppress_payment()""")
        try:
            with settlement_trial():
                with self.assertRaises((cq.CQRefused, DatabaseError)) as refused:
                    cq.answer(**last)
            self.assertIn("CQ_COMPLETE", str(refused.exception.__cause__ or refused.exception))
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER zz_test_suppress_payment ON public.core_c500paymentapproval")
                cursor.execute("DROP FUNCTION pg_temp.suppress_payment()")
        self.assertEqual(settle(scope), [])
        self.assertEqual(approvals(scope), [])
        self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)
        self.assertEqual(LibraryResourceVersion.objects.get(pk=signed["head"]).resource.current_version_id, signed["head"])

    def test_policy_only_applies_without_an_approval(self):
        _, scope, last = ready(self)
        with settlement_trial():
            cq.answer(**last)
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertNotIn("approval", result["facts"]["domain_plan"])
        self.assertEqual(discussion._rows("SELECT result FROM public.core_c500paymentapproval", []), [])

    def test_real_bundle_release_gate_preserves_the_two_answers(self):
        prepared = board_before_release(self)
        _, scope, last, _, _ = joint_ready(self, prepared_board=prepared)
        with self.assertRaises(cq.CQRefused):
            cq.answer(**last)
        self.assertEqual(settle(scope), [])
        self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)

    def test_rival_draft_head_preserves_the_count_and_makes_no_joint_effect(self):
        from src.intevia.services import library_policy
        signed, scope, last, _, _ = joint_ready(self)
        first = LibraryResourceVersion.objects.select_related("resource").get(pk=signed["head"])
        rival = library_policy.draft_policy(credential=signed["credential"], organism_uuid=scope["organism_uuid"],
            resource_reference=first.resource.resource_id, content="Independently drafted wording",
            authors=[first.created_by.identity_id], predecessor_version_id=first.pk, request_uuid=uuid4())
        with settlement_trial():
            cq.answer(**last)
        result, = settle(scope)
        self.assertEqual((result["facts"]["disposition"], result["facts"]["settlement_row"]), ("NO_EFFECT", "03"))
        self.assertEqual(approvals(scope), [])
        first.resource.refresh_from_db()
        self.assertEqual(first.resource.current_version_id, rival.pk)

    def test_rejected_joint_motion_records_a_count_only(self):
        signed, scope, last, _, _ = joint_ready(self, choice="NOT_QUALIFIED")
        with settlement_trial():
            cq.answer(**last)
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "NO_AUTHORITY")
        self.assertEqual(approvals(scope), [])
        self.assertEqual(LibraryResourceVersion.objects.get(pk=signed["head"]).resource.current_version_id, signed["head"])
