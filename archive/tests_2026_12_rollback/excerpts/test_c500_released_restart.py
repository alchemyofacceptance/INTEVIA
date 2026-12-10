# Source tests/test_c500_released_restart.py lines 5-5 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS1 unused database imports
r'''
from django.db import connection, transaction
'''

# Source tests/test_c500_released_restart.py lines 9-9 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS1 incident import
r'''
from core.models import LibraryResourceVersion, OrganismRoleDefinition, VoteResultIncident
'''

# Source tests/test_c500_released_restart.py lines 19-20 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS1 migration imports
r'''
from tests.test_c500_release_migrations import HEADS, migrate
from tests.s015_0021_support import current_applied_core_head, restore_migration_targets
'''

# Source tests/test_c500_released_restart.py lines 123-147 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS1 downgrade witness
r'''


    def test_downgrade_preserves_both_the_late_restart_and_the_incident(self):
        scope, _, _, child, _, _ = self.restart_after_nomination()
        parent, = settle(scope)
        child_uuid = child["thread_uuid"]
        incident = VoteResultIncident.objects.create(reference=uuid4(), operation="ANSWER",
                                                     version=uuid4(), guard_class="database")
        self.addCleanup(restore_migration_targets, connection, current_applied_core_head(connection))
        migrate(HEADS[-2])
        with self.assertRaisesMessage(RuntimeError, "Operator incidents still exist"):
            migrate(HEADS[-3])
        with transaction.atomic():
            # Isolate 0140's own refusal without permanently removing the incident.
            VoteResultIncident.objects.filter(pk=incident.pk).delete()
            migrate(HEADS[-3])
            with self.assertRaisesMessage(RuntimeError, "A separate payment still cites its recorded result"):
                migrate(HEADS[-4])
            rows = discussion._rows("SELECT origin_result FROM public.core_c500alternative WHERE child=%s", [child_uuid])
            self.assertEqual(rows, [{"origin_result": parent["act_uuid"]}],
                             f"Refusing the populated 0140 reversal should retain the restart's result, got {rows}.")
            transaction.set_rollback(True)
        migrate(HEADS[-1])
        self.assertTrue(VoteResultIncident.objects.filter(pk=incident.pk, version=incident.version).exists(),
                        "Returning to the released schema should preserve the original incident.")
'''
