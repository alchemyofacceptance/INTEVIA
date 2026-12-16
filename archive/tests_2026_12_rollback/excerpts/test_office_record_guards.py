# Source tests/test_office_record_guards.py lines 12-12 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 executor import
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_office_record_guards.py lines 147-147 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 unused historical fixture option
r'''
def committed_observation(*, legacy=False):
'''

# Source tests/test_office_record_guards.py lines 152-152 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 historical Enterer branch
r'''
        propose_observation(owner, founder, source, key, enterer=founder if legacy else None)
'''

# Source tests/test_office_record_guards.py lines 617-628 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 CareRequesterMigrationTests and step
r'''


class CareRequesterMigrationTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def step(self, forward):
        executor = MigrationExecutor(connection)
        edge = executor.loader.get_migration("core", "0113_care_system_account")
        previous = executor.loader.project_state(edge.dependencies)
        method = executor.apply_migration if forward else executor.unapply_migration
        method(previous, edge)

'''

# Source tests/test_office_record_guards.py lines 629-668 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# check_reverse_refusal
r'''
    def check_reverse_refusal(self, expected):
        def seed_and_recorder():
            with connection.cursor() as cur:
                cur.execute("""
                    SELECT i.id, u.id, r.identity_id, r.credential_link, t.tgenabled
                    FROM public.core_identity i
                    JOIN public.auth_user u ON u.id=i.credential_id
                    JOIN public.core_identityresolution r ON r.identity_id=i.id
                    JOIN pg_trigger t ON t.tgrelid='public.core_identityresolution'::regclass
                                     AND t.tgname='s015_0022_resolution_severance'
                    WHERE i.identity_id=%s
                """, ["b79c7d99-67b3-4dd0-8ab7-ee1328d1e183"])
                return cur.fetchall()

        old_rows, old_schema, old_seed = all_care_rows(), care_schema(), seed_and_recorder()
        changes = []

        def observe(execute, statement, params, many, context):
            text = statement.as_string(connection.connection) if isinstance(statement, sql.Composable) else statement
            # Locking reads include FOR UPDATE. It is not a data change.
            changes.extend(change_verbs(re.sub(r"\bFOR (?:NO KEY )?UPDATE\b", "", text, flags=re.I)))
            return execute(statement, params, many, context)

        with transaction.atomic():
            try:
                with transaction.atomic(), connection.execute_wrapper(observe):
                    self.step(False)
            except RuntimeError as exc:
                outcome = str(exc)
            except DatabaseError as exc:
                outcome = diagnostic(exc).message_primary
            else:
                outcome = "reversed"
            self.assertEqual(outcome, expected,
                             "The reverse must stop at the named history preflight before any change.")
            self.assertEqual(changes, [], "The reverse must refuse before its first data or schema change.")
            self.assertEqual((all_care_rows(), care_schema(), seed_and_recorder()), (old_rows, old_schema, old_seed),
                             "The refused reverse must preserve history, heads, schema, ledger, CARE and the recorder.")
            transaction.set_rollback(True)

'''

# Source tests/test_office_record_guards.py lines 669-720 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_legacy_observation_survives_upgrade_and_reverse
r'''
    def test_legacy_observation_survives_upgrade_and_reverse(self):
        # This test commits its descent. Restore 0113 before reapplying its later writer.
        guidance = import_module("core.migrations.0138_care_discussion_guidance")
        def run_guidance(operation):
            with connection.schema_editor(atomic=True) as editor:
                operation(None, editor)
        uptake = import_module("core.migrations.0139_care_offer_uptake")
        run_guidance(uptake.uninstall)
        self.addCleanup(run_guidance, uptake.install)
        run_guidance(guidance.uninstall)
        self.addCleanup(run_guidance, guidance.install)
        self.step(False)
        # Restore the received edge even if the legacy fixture or an assertion fails.
        self.addCleanup(self.restore_head)
        previous_schema = care_schema()
        owner, founder, key = committed_observation(legacy=True)
        old_rows = all_care_rows()
        with connection.cursor() as cur:
            cur.execute("SELECT requester_id, requester_epoch FROM public.core_careofficeobservation "
                        "WHERE event_uuid=%s", [key])
            self.assertEqual(cur.fetchone(), (founder.pk, founder.access_epoch),
                             "The previous edge must have committed a real observation with both original inputs.")
        self.step(True)
        self.assertEqual(requester_schema(), ([("requester_epoch", False), ("requester_id", False)],
                                             (False, "((requester_id IS NULL) AND (requester_epoch IS NULL))")),
                         "A populated upgrade must keep both columns and add the unvalidated two-NULL check.")
        self.assertEqual(all_care_rows(), old_rows, "The upgrade must preserve the entire legacy history and owner head.")
        # Exercise the installed event-Enterer FK probe now, using the real
        # legacy event as a positive control. Observe, without altering, the
        # actual downgrade query and the bound CARE key on the old-only path.
        care_pk = care_account().pk
        event_queries = []

        def see_enterer(execute, statement, params, many, context):
            if (isinstance(statement, str) and "core_livingorganismevent child" in statement
                    and "child.enterer_identity_id = parent.id" in statement):
                event_queries.append((statement, tuple(params)))
            return execute(statement, params, many, context)

        with connection.execute_wrapper(see_enterer):
            self.step(False)
        self.assertEqual([params for _, params in event_queries], [(care_pk,)],
                         "The reverse must consult the installed event Enterer reference with CARE's local key.")
        with connection.cursor() as cur:
            cur.execute(event_queries[0][0], [founder.pk])
            self.assertEqual(cur.fetchone(), (True,), "The same reference probe must find the real legacy Enterer.")
        self.assertEqual(all_care_rows(), old_rows,
                         "A legacy-only history must reverse with the same records, evidence, identities and head.")
        self.assertEqual(care_schema(), previous_schema, "Reversal must restore the previous catalogue and migration ledger.")
        self.assertEqual(head_receipt(owner, observation_footprint(owner)[2]), (key, "RECORD_CARE_OFFICE_OBSERVATION"),
                         "The old head must still name the original observation after reversal.")

'''

# Source tests/test_office_record_guards.py lines 721-724 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 restore_head
r'''
    def restore_head(self):
        edge = ("core", "0113_care_system_account")
        if edge not in MigrationExecutor(connection).loader.applied_migrations:
            self.step(True)
'''

# Source tests/test_office_record_guards.py lines 725-738 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_new_format_detail_refuses_reverse_at_preflight
r'''

    def test_new_format_detail_refuses_reverse_at_preflight(self):
        owner, founder, office, _, _, _ = approved_office()
        source = read_source_candidate(owner, founder, office)
        with transaction.atomic():
            insert_observation_input(source, uuid4(), founder.pk, founder.access_epoch)
            self.check_reverse_refusal(
                "CARE's migration could not be reversed. An observation uses the new private record format. "
                "Its history has been kept. Keep this migration in place and ask the database operator "
                "to review the observation history."
            )
            # The event is deliberately still pending, so no event FK can mask this refusal.
            transaction.set_rollback(True)

'''

# Source tests/test_office_record_guards.py lines 739-753 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_care_entered_observation_refuses_reverse_at_reference_preflight
r'''
    def test_care_entered_observation_refuses_reverse_at_reference_preflight(self):
        owner, opener, office, _, _, _ = approved_office()
        source = read_source_candidate(owner, opener, office)
        care = care_account()
        key = uuid4()
        with transaction.atomic():
            propose_observation(owner, opener, source, key, enterer=care)
        with connection.cursor() as cur:
            cur.execute("SELECT enterer_identity_id FROM public.core_livingorganismevent WHERE event_uuid=%s", [key])
            self.assertEqual(cur.fetchone(), (care.pk,), "A committed ILC event must actually name CARE as its Enterer.")
        self.check_reverse_refusal(
            "CARE's account could not be removed. Another record refers to it. "
            "The account and its history have been kept. Keep this migration in place. "
            "Ask the database operator to review the references before any further action."
        )
'''

# Reference only. V.1 drift through 0138, 0139 and 0113 reverses (VCF6). Never collect or run.
# tests/test_office_record_guards.py:576–613, unit 7 tree 6feeef3d85aa73de43449834ab83877913cb2d26 (commit a7102ce6)
# Forward checks remain active.
r'''
    def test_0111_refuses_drift_in_each_shared_definition(self):
        """An empty install or reverse must refuse unrelated edits to either shared routine."""
        care = import_module("core.migrations.0111_care_office_record")
        operation = care.Migration.operations[0]
        with connection.schema_editor(atomic=True) as editor, connection.cursor() as cursor:
            initial = care_schema()
            # Rehearse 0111 against its own writer and gateway. The enclosing
            # rollback restores 0113, including its seed and its definitions.
            import_module("core.migrations.0139_care_offer_uptake").uninstall(None, editor)
            import_module("core.migrations.0138_care_discussion_guidance").uninstall(None, editor)
            import_module("core.migrations.0113_care_system_account").uninstall(None, editor)
            for direction in ("reverse", "forward"):
                if direction == "forward":
                    operation.reverse_code(None, editor)
                apply = operation.code if direction == "forward" else operation.reverse_code
                for signature in (care.GATEWAY, care.WRITER):
                    with self.subTest(direction=direction, signature=signature), transaction.atomic():
                        clean = care.installed_definition(cursor, signature)
                        marker = "AS $function$\n"
                        self.assertEqual(clean.count(marker), 1,
                                         "The drift fixture must identify one PostgreSQL function body.")
                        changed = clean.replace(marker, marker + "-- V.1 drift witness\n", 1)
                        cursor.execute(changed)
                        self.assertEqual(care.installed_definition(cursor, signature), changed,
                                         "The catalogue must contain the altered definition before testing the guard.")
                        drifted = care_schema()
                        with self.assertRaises(RuntimeError, msg="0111 must refuse an altered shared definition.") as refusal:
                            with transaction.atomic():
                                apply(None, editor)
                        self.assertEqual(str(refusal.exception), "0111 found an unexpected function definition for " + signature,
                                         "The migration must identify the particular shared definition that drifted.")
                        self.assertEqual(care_schema(), drifted,
                                         "Atomic refusal must retain the received schema and both received function bodies.")
                        transaction.set_rollback(True)
            # The test transaction also encloses its real empty inverse.
            transaction.set_rollback(True)
        self.assertEqual(care_schema(), initial,
                         "After the rehearsal the received schema, routine definitions, OIDs and ledger must be restored.")
'''
# The method's marker line, removed with it:
# test_0111_refuses_drift_in_each_shared_definition.ISOLATION_FULL_CAPTURE = True
