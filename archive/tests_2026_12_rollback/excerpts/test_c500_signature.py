# Source tests/test_c500_signature.py lines 12-12 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import migrate_to_target_with_restore
r'''
from tests.s015_0021_support import migrate_to_target_with_restore
'''

# Source tests/test_c500_signature.py lines 18-25 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# board_before_release
r'''
def board_before_release(case):
    # Only formation and seating need today's schema. Adopt the Policy,
    # activate the Board and make every decision on the real predecessor.
    prepared = seats.ordinary(3, board=True)
    migrate_to_target_with_restore(case, ("core", "0141_vote_result_incident"))
    return prepared


'''
