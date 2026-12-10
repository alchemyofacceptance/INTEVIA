# Source tests/test_c500_joint_settlement.py lines 12-14 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import board_before_release
r'''
from tests.test_c500_signature import board_before_release


'''

# Source tests/test_c500_joint_settlement.py lines 118-125 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_real_bundle_release_gate_preserves_the_two_answers
r'''
    def test_real_bundle_release_gate_preserves_the_two_answers(self):
        prepared = board_before_release(self)
        _, scope, last, _, _ = joint_ready(self, prepared_board=prepared)
        with self.assertRaises(cq.CQRefused):
            cq.answer(**last)
        self.assertEqual(settle(scope), [])
        self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)

'''
