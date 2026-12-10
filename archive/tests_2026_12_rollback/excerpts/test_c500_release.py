# Source tests/test_c500_release.py lines 3-3 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_c500_release.py lines 8-8 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import current_applied_core_head
r'''
from tests.s015_0021_support import current_applied_core_head
'''

# Source tests/test_c500_release.py lines 38-56 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_reverse_then_forward_restores_the_installed_definition
r'''
    def test_reverse_then_forward_restores_the_installed_definition(self):
        def definition():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_get_functiondef('public.c500_settlement_released(text)'::regprocedure)")
                return cursor.fetchone()[0]

        executor = MigrationExecutor(connection)
        heads = current_applied_core_head(connection)
        original = definition()
        try:
            executor.migrate([("core", "0141_vote_result_incident")])
            closed = releases()
            self.assertTrue(all(value is False for value in closed.values()),
                            f"Reversing the release should close every checked kind at 0141. The predecessor returned {closed}.")
        finally:
            MigrationExecutor(connection).migrate(heads)
        self.assertEqual(definition(), original,
                         "Reapplying the release should restore its exact installed SQL definition. The definitions differ.")

'''
