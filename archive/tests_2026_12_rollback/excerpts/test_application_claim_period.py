# Source tests/test_application_claim_period.py lines 40-44 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_governed_versions · rewind setup
r'''
        # A later migration may reverse successfully before 0148 refuses.
        period_head = ("core", "0148_application_claim_period")
        support.migrate_to_target_with_restore(self, period_head)
        self.assertEqual(support.current_applied_core_head(connection), [period_head],
                         "The refusal check must start at the claim period migration itself.")
'''

# Source tests/test_application_claim_period.py lines 77-96 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_governed_versions · historical catalogue and ledger snapshot
r'''
        from django.db.migrations.executor import MigrationExecutor
        from django.db.migrations.recorder import MigrationRecorder

        def catalogue():
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT (SELECT array_agg(pg_get_triggerdef(oid) ORDER BY tgname) FROM pg_trigger
                            WHERE tgfoid IN (to_regprocedure('public.application_claim_period_guard()'),
                                             to_regprocedure('public.application_claim_deadline_guard()'))),
                           pg_get_functiondef('public.s015_guard_organismentitlement()'::regprocedure),
                           pg_get_functiondef('public.s015_entitlement_effective(uuid,text,timestamptz)'::regprocedure),
                           (SELECT pg_get_constraintdef(oid) FROM pg_constraint
                            WHERE conrelid='public.core_loapplicationsettingsversion'::regclass
                              AND conname='application_claim_period_days_ck')
                """)
                definitions = cursor.fetchone()
                cursor.execute("SELECT id, applied FROM django_migrations WHERE app = %s AND name = %s", period_head)
                period_entry = cursor.fetchone()
                return definitions, set(MigrationRecorder(connection).applied_migrations()), period_entry

'''

# Source tests/test_application_claim_period.py lines 108-119 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_governed_versions · refused walk and restoration
r'''
        before = catalogue()
        self.assertIsNotNone(before[2], "The ledger must record the claim period migration before reversal.")
        self.assertTrue(len(before[0][0]) == 3 and before[0][3], "Require all three guards and the range constraint.")
        with transaction.atomic():
            with self.assertRaisesRegex(RuntimeError, "discard application claim period evidence",
                                        msg="An explicit nine alone must prevent a destructive reversal."):
                MigrationExecutor(connection).migrate([("core", "0147_application_reason_quota")])
            self.assertEqual(catalogue(), before, "The refused executor descent must restore the catalogue and ledger.")
            transaction.set_rollback(True)
        self.restore_received_migrations()
        self.assertEqual(support.current_applied_core_head(connection), support.current_core_leaf(connection),
                         "Restore the received migration head before continuing the settings checks.")
'''

# Source tests/test_application_claim_period.py lines 121-122 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_governed_versions · receipt of draft after the old walk
r'''
        self.assertEqual((nine.claim_period_days, days()), (9, 9),
                         "The refusal must preserve the draft and the unchosen effective default.")
'''

# Source tests/test_application_claim_period.py lines 358-359 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_missing_evidence_and_retry · rewind setup
r'''
        # Challenge the 0148 veto at its own head, before notice evidence can stop 0149.
        support.migrate_to_target_with_restore(self, ("core", "0148_application_claim_period"))
'''

# Source tests/test_application_claim_period.py lines 442-452 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_missing_evidence_and_retry · refused descent and restore
r'''
        from django.db.migrations.executor import MigrationExecutor

        with transaction.atomic():
            with self.assertRaisesRegex(RuntimeError, "discard recorded application claim deadlines",
                                        msg="Even a default claim must keep its evidence on a real descent."):
                MigrationExecutor(connection).migrate([("core", "0147_application_reason_quota")])
            self._check(request, first, claim, 9, "DEFAULT")
            transaction.set_rollback(True)

        self.restore_received_migrations()

'''

# Source tests/test_application_claim_period.py lines 577-612 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_historical_deadline
r'''
    def test_historical_deadline(self):
        """U4C-G111. Upgrade a 0147 assignment without inventing settings or changing its recorded deadline."""
        # Seed the manual submission before the notice table and producer exist.
        support.migrate_to_target_with_restore(self, ("core", "0148_application_claim_period"))
        request = self._prepare()
        old = support.migrate_to_target_with_restore(self, ("core", "0147_application_reason_quota"))
        app = old.get_model("core", "Application").objects.get(application_uuid=request.application_uuid)
        office = old.get_model("core", "ContextualRoleAssignment").objects.get(
            membership__living_organism_id=app.living_organism_id, membership__identity_id=self.founder.pk,
            role_definition__scope="LIVING_ORGANISM", role_definition__code="COORDINATOR")
        now = support.database_now()
        due = now + timedelta(days=27)
        prior = old.get_model("core", "CSAAssignment").objects.create(
            application_id=app.pk, assignee_office_id=office.pk, assignee_membership_id=office.membership_id,
            actor_id=self.founder.pk, enterer_id=self.founder.pk, occurred_at=now, effective_at=now,
            received_at=now, completion_due_at=due)
        prior.refresh_from_db()
        self.restore_received_migrations()
        self.assertFalse(models.ApplicationNoticeRecipient.objects.filter(
            event__application_lineage__application_id=app.pk).exists(),
            "Upgrading must not present historical events as new notices.")
        restored = models.CSAAssignment.objects.get(pk=prior.pk)
        self.assertEqual((restored.completion_due_at, restored.claim_period_days, restored.claim_period_at,
                          restored.claim_period_settings_uuid, restored.completion_due_source, restored.claim_period_entitled),
                         (due, None, None, None, None, None), "The old deadline must survive without a made-up election.")
        payload = dict(application_uuid=str(app.application_uuid), action=OrganismAction.CLAIM_APPLICATION.value,
                       recorded_at=gateway.canonical_timestamp(prior.recorded_at), lineage_reference="fixture-lineage",
                       authority_reference="fixture-authority", authority_decision_reference="fixture-decision",
                       record_uuid=str(prior.assignment_uuid), completion_due_at=gateway.canonical_timestamp(due),
                       completion_due_source="DEFAULT (no settings store)")
        decoded = gateway._result_from_receipt(payload)
        self.assertEqual((decoded.completion_due_at, decoded.claim_period_days, decoded.receipt_payload()),
                         (due, 27, payload), "A legacy receipt must keep its time, source and original key set.")

    test_historical_deadline.ISOLATION_FULL_CAPTURE = True

'''
