# Source tests/test_office_record_services.py lines 1827-1829 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_0114_switches_the_qualified_clause_and_reverses · former name, description and executor
r'''
    def test_0114_switches_the_qualified_clause_and_reverses(self):
        """Run the real migration in both directions against two in-force, vacant Treasurer offices."""
        from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_office_record_services.py lines 1856-1856 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# 0114 · old-only expectation
r'''
        old_only = [[(old[-1], True)], []]
'''

# Source tests/test_office_record_services.py lines 1858-1871 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# 0114 · executor round trip and previous assertions
r'''
        executor = MigrationExecutor(connection)
        edge = executor.loader.get_migration("core", "0114_alpha_treasurer_board_clause")
        before = executor.loader.project_state(edge.dependencies)
        # PostgreSQL rolls back both the qualifier DDL and the migration ledger
        # to the received head, including when an assertion interrupts the walk.
        with transaction.atomic():
            executor.unapply_migration(before, edge)
            self.assertEqual(qualified(), old_only, "At 0113 only the complete former clause must qualify.")
            executor.apply_migration(before, edge)
            self.assertEqual(qualified(), board_only, "0114 must qualify the Board clause and refuse the former wording.")
            executor.unapply_migration(before, edge)
            self.assertEqual(qualified(), old_only, "Reversing 0114 must restore only the former complete clause.")
            transaction.set_rollback(True)
        self.assertEqual(qualified(), board_only, "The witness must return the database to its received 0114 behaviour.")
'''
