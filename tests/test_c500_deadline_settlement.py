"""Prove the two settlement kinds at a missed ballot deadline through each public entry."""
from datetime import timedelta
from unittest import skip
from unittest.mock import patch

from django.test import TransactionTestCase

from intevia.test_postgresql_backend import clock
from src.intevia.services import cq, cq_reads, discussion, timed_events
from tests import cq_authority_support as boards
from tests.test_c500_joint_settlement import approvals, joint_ready
from tests.test_c500_policy_settlement import ready, settle
from tests.test_law_acts import add_member


class DeadlineSettlementTests(TransactionTestCase):
    def check_deadline(self, *, joint, trustee, engine=False):
        four = boards.ordinary(4, board=True)
        owner, _, trustees, _ = four
        with patch.object(boards, "ordinary", return_value=four):
            if joint:
                signed, scope, third, payment, _ = joint_ready(self, skip_signer=True)
            else:
                signed, scope, third = ready(self, leave_founder_out=True)
        cq.answer(**third)
        ballot = third["ballot_uuid"]
        thread = scope["thread_uuid"]
        status = cq_reads.vote_status(**scope)
        self.assertEqual((status["phase"], status["eligible"], status["participated"]), ("VOTING", 4, 3))
        self.assertEqual(settle(scope), [])
        carrier = third["credential"].intevia_identity if trustee else add_member(owner)
        self.assertEqual(carrier.pk in {trustee.pk for trustee in trustees}, trustee)
        membership, = discussion._rows("""
            SELECT public.disc_member_state(%s,%s,public.intevia_clock_statement()) AS state,
                   EXISTS(SELECT FROM public.cq_ballot_entries(%s,public.intevia_clock_statement())
                          WHERE person=%s) AS eligible
        """, [owner.pk, carrier.pk, ballot, carrier.pk])
        self.assertEqual(membership, {"state": "ACTIVE", "eligible": trustee})
        clock.advance_to(status["deadline"] + timedelta(seconds=1))
        due = discussion._rows("SELECT source_ref FROM public.te_cq_settle_due(%s,public.intevia_clock_statement()) WHERE source_ref=%s",
                               [owner.pk, str(thread)])
        self.assertEqual(due, [{"source_ref": str(thread)}])

        wake = timed_events.Wake(str(owner.organism_id), carrier.pk, carrier.credential_id, carrier.access_epoch)
        if not engine and not trustee:
            # The two positive engine cases below stay owed to C1-350. Give the actual
            # CQ consumer a turn while a qualified, independently verified ballot is due.
            purposes = discussion._rows("SELECT purpose FROM public.te_consumers() WHERE consumer='CQ'", [])
            self.assertNotIn("SETTLE", [r["purpose"] for r in purposes],
                             "A settlement consumer has been registered; revisit the C1-350 deadline boundary.")
            turn = self.cq_turn(wake)
            self.assertEqual(turn.result, "IDLE", f"A CQ turn on this due ballot should be idle; got {turn}.")
            self.assertEqual(settle(scope), [], "The timed engine recorded a result before the member's catch-up.")

        if engine:
            for _ in range(2):
                self.cq_turn(wake)
        else:
            self.assertEqual(cq.catch_up(credential=carrier.credential), "Due work recorded.")
            self.assertEqual(cq.catch_up(credential=carrier.credential), "Nothing is due.")

        results = settle(scope)
        self.assertEqual(len(results), 1, "The deadline carrier must record one SETTLE for this ballot.")
        result, = results
        result_id = result["act_uuid"]
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertEqual(result["facts"]["count"]["participated"], 3)
        binding = discussion._rows("""
            SELECT b.binding_uuid, b.version_id, old.binding_uuid AS predecessor
              FROM public.core_organismlawbinding b
              JOIN public.core_organismlawbinding old ON old.binding_uuid=b.predecessor_id
              JOIN public.core_libpublicationfact p ON p.version_id=b.version_id
             WHERE b.organism_id=%s AND b.binding_uuid=%s
               AND public.l_visible_window(b,public.intevia_clock_statement(),public.intevia_clock_statement())
        """, [owner.pk, result_id])
        self.assertEqual(binding, [{"binding_uuid": result_id, "version_id": result["facts"]["domain_plan"]["version"],
                                   "predecessor": signed["binding"]}])
        children = approvals(scope)
        self.assertEqual(len(children), int(joint))
        if joint:
            self.assertEqual((children[0]["binding_id"], children[0]["payment_version"]), (result_id, payment))
        acts = discussion._rows("""
            SELECT a.operation, a.actor_id, a.authority_source->>'kind' AS authority,
                   (SELECT count(*) FROM public.core_teorigin o WHERE o.effect_table='core_cqact'
                      AND o.effect_key=a.act_uuid::text AND o.top_xid=a.execution_xid) AS origins
              FROM public.core_cqact a WHERE a.thread_uuid=%s AND a.operation IN ('SETTLE','IMPLEMENT')
        """, [thread])
        self.assertCountEqual([a["operation"] for a in acts], ["SETTLE", "IMPLEMENT"])
        self.assertTrue(all(a["actor_id"] == carrier.pk for a in acts))
        self.assertEqual(next(a["authority"] for a in acts if a["operation"] == "SETTLE"), "RULE")
        for a in acts:
            if a["authority"] == "RULE":
                self.assertEqual(a["origins"], 1, a["operation"])
        receipts = discussion._rows("""
            SELECT effect_ref, enterer_id, due_at, outcome FROM public.core_tereceipt
             WHERE organism_id=%s AND consumer='CQ' AND purpose='SETTLE' AND source_ref=%s
        """, [owner.pk, str(thread)])
        if engine:
            self.assertEqual(receipts, [{"effect_ref": str(result_id), "enterer_id": carrier.pk,
                                         "due_at": status["deadline"], "outcome": "OPENED"}],
                             "The deadline settlement must have one linked engine receipt.")
        else:
            self.assertEqual(receipts, [], f"Member catch-up should leave no engine receipt for {ballot}; got {receipts}.")

    def cq_turn(self, wake):
        for _ in range(64):
            turn = timed_events.run(wake, alias="default")
            if turn.consumer == "CQ":
                return turn
        self.fail("The active member's wake did not give CQ a turn while the ballot was due.")

    def test_joint_deadline_by_trustee_catch_up(self):
        self.check_deadline(joint=True, trustee=True)

    def test_policy_deadline_by_trustee_catch_up(self):
        self.check_deadline(joint=False, trustee=True)

    def test_joint_deadline_by_non_trustee_catch_up(self):
        self.check_deadline(joint=True, trustee=False)

    def test_policy_deadline_by_non_trustee_catch_up(self):
        self.check_deadline(joint=False, trustee=False)

    @skip("C1-350: deadline settlement through the timed engine is owed before Beta.")
    def test_joint_deadline_by_non_trustee_engine(self):
        self.check_deadline(joint=True, trustee=False, engine=True)

    @skip("C1-350: deadline settlement through the timed engine is owed before Beta.")
    def test_policy_deadline_by_non_trustee_engine(self):
        self.check_deadline(joint=False, trustee=False, engine=True)
