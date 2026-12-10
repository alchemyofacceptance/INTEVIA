# Source tests/test_c500_settlement_proof.py lines 8-8 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_c500_settlement_proof.py lines 111-125 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_populated_downgrade_preserves_the_commit_proof_and_both_release_gates
r'''
    def test_populated_downgrade_preserves_the_commit_proof_and_both_release_gates(self):
        _, scope, last, _, _ = joint_ready(self)
        with settlement_trial():
            cq.answer(**last)
        before, gates_before = approvals(scope), release_gates()
        self.assertEqual(len(before), 1)
        # 0138 can descend while its receipt table is empty. Roll the entire
        # rehearsal back when 0137 refuses, so the test keeps the received head.
        with self.assertRaisesMessage(RuntimeError, "Reversal would remove the commit proof"), transaction.atomic():
            MigrationExecutor(connection).migrate([("core", "0136_ordered_joint_settlement")])
        self.assertEqual(approvals(scope), before)
        gates_after = release_gates()
        self.assertEqual(gates_after, gates_before,
                         f"Refused populated downgrade should preserve release settings {gates_before}. Got {gates_after}.")

'''

# Source tests/test_c500_settlement_proof.py lines 407-411 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# release_gates
r'''


def release_gates():
    return discussion._rows("""SELECT public.c500_settlement_released('PUBLISH_AND_ADOPT_POLICY') AS policy,
                                      public.c500_settlement_released('BUNDLED_BALLOT') AS bundle""")
'''
