# Source tests/test_c500_policy_settlement.py lines 11-11 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import board_before_release
r'''
from tests.test_c500_signature import board_before_release, reviewed
'''

# Source tests/test_c500_policy_settlement.py lines 97-104 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_unreleased_writer_refuses_without_recording_the_last_answer
r'''
    def test_unreleased_writer_refuses_without_recording_the_last_answer(self):
        prepared = board_before_release(self)
        _, scope, last = ready(self, prepared_board=prepared)
        with self.assertRaises(cq.CQRefused):
            cq.answer(**last)
        self.assertEqual(settle(scope), [])
        self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)

'''
