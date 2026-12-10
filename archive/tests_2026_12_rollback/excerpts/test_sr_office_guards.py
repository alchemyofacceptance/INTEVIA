# Source tests/test_sr_office_guards.py lines 44-44 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationRecorder
r'''
from django.db.migrations.recorder import MigrationRecorder
'''

# Source tests/test_sr_office_guards.py lines 62-62 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import before_c500
r'''
from tests.c500_migration_support import before_c500
'''

# Source tests/test_sr_office_guards.py lines 66-66 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import current_core_leaf
r'''
    current_core_leaf,
'''

# Source tests/test_sr_office_guards.py lines 891-892 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# section label for retired SR-C2-09
r'''
    # -- 9. the migration (W-13) -------------------------------------------------

'''

# Source tests/test_sr_office_guards.py lines 893-932 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_sr_c2_09_migration_0052_forward_reverse_clean_and_populated_reverse_refused
r'''
    def test_sr_c2_09_migration_0052_forward_reverse_clean_and_populated_reverse_refused(self):
        """The installed office guards and populated 0052 veto survive at the received head."""
        from verification.isolation.state import NON_CORE_TRIGGER_DELTAS, REQUIRED_TRIGGER_COUNT
        migration = import_module("core.migrations.0052_sr_office_guard_widening")
        guards = self._election_guard_bodies()
        safeguard = import_module("core.migrations.0053_sr_office_safeguards")
        root = import_module("core.migrations.0062_root_genesis")
        clock_storage = import_module("core.migrations.0098_clock_storage_0050_0058")
        clock_root = import_module("core.migrations.0099_clock_storage_0059_0072")
        clock_board = import_module("core.migrations.0101_clock_storage_0081_0087")
        installed = {signature: revised for signature, prior, revised in root.bodies()}
        at_head = self._migration_facts()
        self.assertEqual(at_head["head"], current_core_leaf(connection)[0][1], msg="The applied core head must match the migration graph.")
        self.assertEqual(clock_root.SR_DEFINITION_INSERT_GUARD_LANDED, installed["public.sr_definition_insert_guard()"], msg="The text the INTEVIA Clock's storage migration 0099 replaces must be the definition-insert safeguard's 0062 body.")
        self.assertEqual(at_head["definition_insert"], clock_root.SR_DEFINITION_INSERT_GUARD_CLOCK, msg="The installed definition-insert safeguard must be its 0062 body with its time call on the INTEVIA Clock, as migration 0099 installs it.")
        self.assertEqual(clock_storage.SR_DEFINITION_UPDATE_GUARD_LANDED, safeguard.NEW_SR_DEFINITION_UPDATE_GUARD_BODY, msg="The text the INTEVIA Clock's storage migration 0098 replaces must be the definition-update safeguard's 0053 body.")
        self.assertEqual(at_head["definition_update"], clock_storage.SR_DEFINITION_UPDATE_GUARD_CLOCK, msg="The installed definition-update safeguard must be its 0053 body with its time calls on the INTEVIA Clock, as migration 0098 installs it.")
        applied = MigrationRecorder(connection).applied_migrations()
        self.assertIn(("core", HEAD_0052), applied, msg="The migration history should retain 0052 beneath 0053; its record is missing.")
        self.assertEqual(clock_board.S2B_GUARD_OFFICE_ATTRIBUTION_LANDED, guards["s2b_guard_office_attribution"], msg="The text the INTEVIA Clock's storage migration 0101 replaces must be the attribution safeguard's 0087 body.")
        self.assertEqual(at_head["attribution"], clock_board.S2B_GUARD_OFFICE_ATTRIBUTION_CLOCK, msg="The installed attribution safeguard must be its 0087 body with its time calls on the INTEVIA Clock, as migration 0101 installs it.")
        self.assertEqual(at_head["consent"], guards["s2b_guard_assign_consent"], msg="The installed consent safeguard must match its 0083 body.")
        app_delta = sum(delta for key, delta in NON_CORE_TRIGGER_DELTAS.items() if key in applied)
        expected = REQUIRED_TRIGGER_COUNT[at_head["head"]] + app_delta
        self.assertEqual(at_head["triggers"], expected, "Installed trigger count differs from the isolation declaration.")
        self._occupy_office()
        before = self._state()
        with before_c500():
            at_edge = self._migration_facts()
            self.assertEqual(at_edge["head"], "0119_board_discussion_read_audience")
            self.assertEqual(at_edge["triggers"], REQUIRED_TRIGGER_COUNT[at_edge["head"]] + app_delta)
            self._assert_0052_populated_refusal(migration)
            self.assertEqual(self._migration_facts(), at_edge)
            self.assertEqual(self._state(), before)
        self._assert_0052_populated_refusal(migration)
        self.assertEqual(self._migration_facts(), at_head)
        self.assertEqual(self._state(), before)

    test_sr_c2_09_migration_0052_forward_reverse_clean_and_populated_reverse_refused.ISOLATION_FULL_CAPTURE = True

'''
