# Reference only. ELECT-10 populated reversal walk only (VCF6). Never collect or run.
# tests/test_elections.py:624–706, unit 7 tree 6feeef3d85aa73de43449834ab83877913cb2d26 (commit a7102ce6)
# Forward checks remain active.
r'''
        # Reach the populated historical reversal before recording an 0084 activation choice.
        from importlib import import_module
        migration = import_module("core.migrations.0083_elect_board_continuity")
        care = import_module("core.migrations.0111_care_office_record")
        account = import_module("core.migrations.0113_care_system_account")
        board = import_module("core.migrations.0114_alpha_treasurer_board_clause")
        with connection.schema_editor(atomic=True) as editor:
            with connection.cursor() as check:
                care_at_head = {sig: care.installed_definition(check, sig) for sig in (care.WRITER, care.GATEWAY)}
            # Unwind the preparation rule, then the three CARE migrations, in reverse order.
            preparer = import_module("core.migrations.0115_suggestion_preparer")
            clarity_open = import_module("core.migrations.0116_clarity_full_participation")
            chair_commands = import_module("core.migrations.0117_board_chair_commands")
            author_clarity = import_module("core.migrations.0118_author_clarity_and_conflict")
            from tests.test_cq_decisions import c500_migration_overlays
            c500_state, overlays = c500_migration_overlays()
            for overlay in reversed(overlays):
                overlay.unapply(c500_state, editor)
            author_clarity.uninstall(None, editor)
            chair_commands.uninstall(None, editor)
            clarity_open.uninstall(None, editor)
            preparer.uninstall(None, editor)  # 0084 checks its own cq_source body on descent.
            board.uninstall(None, editor)
            account.uninstall(None, editor)
            care.uninstall(None, editor)
            # The inner rollback restores 0108 and 0109 before the outer transaction reapplies 0111.
            with (
                self.assertRaises(RuntimeError, msg="Recorded recognition must refuse the 0083 downgrade.") as populated,
                transaction.atomic(),
            ):
                # INTEVIA Clock: 0102 and 0101 move functions of 0089 to 0095 and of 0083 to 0087 onto the clock, and
                # those migrations' reverses check the landed text. They unwind first, newest first.
                records = import_module("core.migrations.0106_circle_vacancy_records")
                committee_cut = import_module("core.migrations.0107_committee_circle_dormancy")
                reseat = import_module("core.migrations.0108_circle_reseat")
                chair = import_module("core.migrations.0109_committee_chair_reservation")
                chair.uninstall(None, editor)
                reseat.uninstall(None, editor)
                committee_cut.uninstall(None, editor)
                with connection.cursor() as check:
                    self.assertIsNone(records.episode.definition(check, committee_cut.APART))
                records.uninstall(None, editor)
                with connection.cursor() as record_check:
                    record_check.execute("SELECT to_regprocedure(%s)", [records.WRITER])
                    self.assertIsNone(record_check.fetchone()[0], "Descend through 0106 before 0105.")
                import_module("core.migrations.0105_circle_vacancy_episode").uninstall(None, editor)
                with connection.cursor() as check:
                    check.execute("SELECT to_regprocedure(%s)", ["public.circle_episode(bigint,timestamptz,timestamptz)"])
                    self.assertIsNone(check.fetchone()[0], "ELECT-10 must descend through the episode reading first.")
                import_module("core.migrations.0102_clock_storage_0088_0095").uninstall(None, editor)
                import_module("core.migrations.0101_clock_storage_0081_0087").uninstall(None, editor)
                # TIMED EVENTS: 0095 replaces te_consumers(), which 0094's reverse checks. It unwinds first.
                import_module("core.migrations.0095_te_c2_join").uninstall(None, editor)
                # TIMED EVENTS: 0094 replaces cmt_changed(), which 0084's reverse checks. It unwinds first.
                import_module("core.migrations.0094_te_committee").uninstall(None, editor)
                import_module("core.migrations.0090_stand_down_supersession").uninstall(None, editor)
                import_module("core.migrations.0089_members_restore_board").uninstall(None, editor)
                import_module("core.migrations.0088_constitutional_board_makeup").uninstall(None, editor)
                import_module("core.migrations.0087_members_stand_down").uninstall(None, editor)
                import_module("core.migrations.0086_board_continuity").uninstall(None, editor)
                import_module("core.migrations.0085_board_voting").uninstall(None, editor)
                import_module("core.migrations.0084_committee_mandates").change(editor, True)
                migration.uninstall(None, editor)
            care.install(None, editor)
            account.install_migration(None, editor)
            board.install(None, editor)
            preparer.install(None, editor)
            clarity_open.install(None, editor)
            chair_commands.install(None, editor)
            author_clarity.install(None, editor)
            for overlay in overlays:
                c500_state = overlay.apply(c500_state, editor)
        self.assertEqual(str(populated.exception), "ELECT P3 retains recorded recognitions and Board notices.",
                         "Recorded recognition must reach and refuse the 0083 downgrade.")
        with connection.cursor() as record_check:
            for signature, expected in care_at_head.items():
                self.assertEqual(care.installed_definition(record_check, signature), expected,
                                 "Reapplying the received CARE migrations must restore this exact function: " + signature)
            chair.expect(record_check, True)
            self.assertEqual(records.episode.definition(record_check, committee_cut.APART), reseat.APART_NEW,
                             "ELECT-10 must roll the populated descent back to 0108.")
            self.assertEqual(records.trigger(record_check, "zz_te_origin"), records.ORIGIN_TRIGGER,
                             "ELECT-10 rolls its populated descent back to the 0106 head.")
'''
