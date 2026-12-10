# Source tests/test_application_notice_delivery.py lines 124-125 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_decline_and_record_guards · executor import
r'''
        from django.db.migrations.executor import MigrationExecutor

'''

# Source tests/test_application_notice_delivery.py lines 157-162 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_decline_and_record_guards · reversal and snapshot
r'''
        before = self._snapshot()
        with self.assertRaisesRegex(RuntimeError, "discard application notice recipients",
                                    msg="An inverse must refuse before discarding an addressed record."):
            MigrationExecutor(connection).migrate([("core", "0148_application_claim_period")])
        self.assertEqual(self._snapshot(), before, "A refused descent must preserve recipients and events.")

'''
