# Source tests/test_c500_lost_response.py lines 203-229 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# IncidentMigrationTests and its sole test
r'''
class IncidentMigrationTests(TransactionTestCase):
    def test_0141_refuses_to_discard_an_incident_and_reverses_cleanly_once_empty(self):
        from uuid import uuid4
        from django.db.migrations.executor import MigrationExecutor

        from tests.s015_0021_support import current_applied_core_head, restore_migration_targets

        prior = ("core", "0140_late_payment_restart")
        heads = current_applied_core_head(connection)
        self.addCleanup(restore_migration_targets, connection, heads)
        incident = VoteResultIncident.objects.create(reference=uuid4(), operation="ANSWER",
                                                     version=uuid4(), guard_class="database")
        with self.assertRaisesMessage(RuntimeError, "Operator incidents still exist"):
            MigrationExecutor(connection).migrate([prior])
        self.assertTrue(VoteResultIncident.objects.filter(pk=incident.pk).exists(),
                        "Reversing 0141 with an incident should preserve it; the stored incident disappeared.")
        incident.delete()
        try:
            MigrationExecutor(connection).migrate([prior])
            self.assertNotIn(VoteResultIncident._meta.db_table, connection.introspection.table_names(),
                             "Reversing an empty 0141 should remove its operational table; the table still exists.")
        finally:
            MigrationExecutor(connection).migrate(heads)
        self.assertEqual(VoteResultIncident.objects.count(), 0,
                         "Reapplying 0141 should create an empty incident register; a row was present.")


'''
