# Reference only. W12 round trip in both directions (VCF6). Never collect or run.
# tests/test_circle_vacancy_episode.py:421–584, unit 7 tree 6feeef3d85aa73de43449834ab83877913cb2d26 (commit a7102ce6)
# Forward checks remain active.
r'''
    def test_0105_requires_exact_predecessor_and_successor(self):
        """W12. Both directions refuse drift; restoring the expected bytes permits a round trip."""
        care = import_module("core.migrations.0111_care_office_record")
        account = import_module("core.migrations.0113_care_system_account")
        with connection.schema_editor(atomic=True) as editor, connection.cursor() as cursor:
            def altered(sql):
                return sql.replace("AS $function$\n", "AS $function$\n-- W12 drift\n", 1)

            def drift_trigger(source, token, name):
                cursor.execute("DROP TRIGGER " + name + " ON public.core_circlestateevent")
                cursor.execute(source.replace(token, "'W12_DRIFT'"))

            def check_drift(name, source, token, operation, installed):
                drift_trigger(source, token, name)
                before = migration.definition(cursor, records.WRITER)
                with self.assertRaisesMessage(RuntimeError, "0106 installed trigger differs: " + name):
                    operation(None, editor)
                self.assertEqual(migration.definition(cursor, records.WRITER), before,
                                 "The mismatched installed trigger must refuse without changing another object.")
                self.assertEqual(before == records.WRITE_SQL, installed)
                cursor.execute("DROP TRIGGER " + name + " ON public.core_circlestateevent")
                cursor.execute(source)

            # The enclosing rollback restores the head, including the 0146 place guard.
            special = import_module("core.migrations.0146_special_circle_opening")
            special.prepare_reverse(None, editor)
            special.uninstall(None, editor)
            import_module("core.migrations.0139_care_offer_uptake").uninstall(None, editor)
            import_module("core.migrations.0138_care_discussion_guidance").uninstall(None, editor)
            import_module("core.migrations.0134_committee_refresh_projection").uninstall(None, editor)
            account.uninstall(None, editor)
            care.uninstall(None, editor)
            chair.uninstall(None, editor)
            signature, before, after = reseat.REPLACEMENTS[0]
            cursor.execute(altered(after))
            with self.assertRaisesMessage(RuntimeError, "0108 installed definition differs: " + signature):
                reseat.uninstall(None, editor)
            self.assertEqual(migration.definition(cursor, reseat.RESEATABLE), reseat.RESEATABLE_SQL)
            cursor.execute(after)
            reseat.uninstall(None, editor)
            cursor.execute(altered(before))
            with self.assertRaisesMessage(RuntimeError, "0108 installed definition differs: " + signature):
                reseat.install(None, editor)
            self.assertIsNone(migration.definition(cursor, reseat.RESEATABLE))
            cursor.execute(before)
            signature, before, after = committee_cut.REPLACEMENTS[0]
            cursor.execute(altered(after))
            with self.assertRaisesMessage(RuntimeError, "0107 installed definition differs: " + signature):
                committee_cut.uninstall(None, editor)
            self.assertEqual(migration.definition(cursor, committee_cut.APART), committee_cut.APART_SQL)
            cursor.execute(after)
            committee_cut.uninstall(None, editor)
            cursor.execute(altered(before))
            with self.assertRaisesMessage(RuntimeError, "0107 installed definition differs: " + signature):
                committee_cut.install(None, editor)
            self.assertIsNone(migration.definition(cursor, committee_cut.APART))
            cursor.execute(before)
            check_drift("zz_cmt_change", records.REFRESH_SOURCE_NEW, "'RESEAT'", records.uninstall, True)
            check_drift("zz_circle_qualified_activation", records.GUARD_SOURCE_NEW, "'RESEAT'", records.uninstall, True)
            records.uninstall(None, editor)
            check_drift("zz_cmt_change", records.REFRESH_TRIGGER, "'CLOSED'", records.install, False)
            check_drift("zz_circle_qualified_activation", records.GUARD_SOURCE, "'ACTIVATE'", records.install, False)
            cursor.execute(altered(migration.REDUCE_0105))
            with self.assertRaisesMessage(RuntimeError, migration.REDUCE):
                migration.uninstall(None, editor)
            self.assertEqual(migration.definition(cursor, migration.VACANT), migration.VACANT_0105)
            cursor.execute(migration.REDUCE_0105)
            cursor.execute(altered(migration.STATE_DEFINITION))
            with self.assertRaisesMessage(RuntimeError, migration.EFFECTIVE):
                migration.uninstall(None, editor)
            self.assertEqual(migration.definition(cursor, migration.VACANT), migration.VACANT_0105)
            cursor.execute(migration.STATE_DEFINITION)
            migration.uninstall(None, editor)
            self.assertEqual(migration.definition(cursor, migration.VACANT), migration.VACANT_0104)
            for signature, _ in migration.ADDITIONS:
                self.assertIsNone(migration.definition(cursor, signature))
            self.assertEqual(migration.definition(cursor, migration.REDUCE), migration.REDUCE_0104)
            cursor.execute(altered(migration.REDUCE_0104))
            with self.assertRaisesMessage(RuntimeError, migration.REDUCE):
                migration.install(None, editor)
            cursor.execute(migration.REDUCE_0104)
            cursor.execute(altered(migration.VACANT_0104))
            with self.assertRaisesMessage(RuntimeError, migration.VACANT):
                migration.install(None, editor)
            for signature, _ in migration.ADDITIONS:
                self.assertIsNone(migration.definition(cursor, signature))
            cursor.execute(migration.VACANT_0104)
            migration.install(None, editor)
            self.assertEqual(migration.definition(cursor, migration.VACANT), migration.VACANT_0105)
            for signature, sql in migration.ADDITIONS:
                self.assertEqual(migration.definition(cursor, signature), sql)
            self.assertEqual(migration.definition(cursor, migration.REDUCE), migration.REDUCE_0105)
            records.install(None, editor)
            records.expect(cursor, True)
            committee_cut.install(None, editor)
            committee_cut.expect(cursor, True)
            reseat.install(None, editor)
            reseat.expect(cursor, True)
            chair.install(None, editor)
            care.install(None, editor)
            transaction.set_rollback(True)  # Leave this test's schema exactly as it entered.

        # An ordinary LO founding and phase advancement commit before the reducer comparison.
        from tests import test_sr_office_actions as offices

        fixture = offices.SROfficeActionTests()
        fixture.setUp()
        cut = support.database_now()
        with connection.schema_editor(atomic=True) as editor, connection.cursor() as cursor:
            cursor.execute("SELECT public.s015_eligible_event_ids('core_livingorganism',%s,%s,%s)",
                           [fixture.organism.pk, cut, cut])
            ids = cursor.fetchone()[0]
            self.assertGreaterEqual(len(ids), 2)

            def lo_reading():
                result = []
                for prefix in ([], ids[:1], ids):
                    cursor.execute("SELECT public.s015_reduce_projection('core_livingorganism',%s::bigint[])", [prefix])
                    result.append(cursor.fetchone()[0])
                cursor.execute("SELECT public.s015_fold_effective_state('core_livingorganism',id,%s,%s),state,"
                               "public.s015_requalify_governed_cache('core_livingorganism',id),head_event_id "
                               "FROM public.core_livingorganism WHERE id=%s", [cut, cut, fixture.organism.pk])
                return result, cursor.fetchone()

            # The enclosing rollback restores the head, including the 0146 place guard.
            special = import_module("core.migrations.0146_special_circle_opening")
            special.prepare_reverse(None, editor)
            special.uninstall(None, editor)
            import_module("core.migrations.0139_care_offer_uptake").uninstall(None, editor)
            import_module("core.migrations.0138_care_discussion_guidance").uninstall(None, editor)
            import_module("core.migrations.0134_committee_refresh_projection").uninstall(None, editor)
            account.uninstall(None, editor)
            care.uninstall(None, editor)
            chair.uninstall(None, editor)
            reseat.uninstall(None, editor)
            committee_cut.uninstall(None, editor)
            successor = lo_reading()
            self.assertIsNone(successor[0][0])
            self.assertEqual(successor[1], ("ACTIVE", "ACTIVE", True, ids[-1]))
            records.uninstall(None, editor)
            migration.uninstall(None, editor)
            self.assertEqual(lo_reading(), successor, "Living-organism prefixes and cache must match 0104.")
            migration.install(None, editor)
            records.install(None, editor)
            committee_cut.install(None, editor)
            reseat.install(None, editor)
            chair.install(None, editor)
            care.install(None, editor)
            self.assertEqual(lo_reading(), successor)
            transaction.set_rollback(True)

        # Reach the real BEFORE INSERT guard with two edges the old predicate skipped.
        circle_fixture, target = form_with_members()
        head = models.CircleStateEvent.objects.filter(circle=target).latest("sequence")
        for action, prior, refusal in (("RESEAT", "DORMANT", "CIRCLE_RESEAT_SOURCE"),
                                       ("BECOME_DORMANT", "ELIGIBLE", "CIRCLE_VACANCY_SOURCE")):
            with self.subTest(action=action), self.assertRaisesMessage(DatabaseError, refusal), transaction.atomic():
                with connection.cursor() as cursor:
                    at = support.database_now()
                    support.append_event(cursor, "core_circlestateevent", target.pk, head.sequence + 1,
                                         action, prior, "DORMANT", circle_fixture.actor.pk, circle_fixture.subject.pk,
                                         action, pred_id=head.pk, eff=at, occ=at, rec=at)
        target.refresh_from_db()
        self.assertEqual(target.head_event_id, head.pk)
'''
# The method's marker line, removed with it:
# test_0105_requires_exact_predecessor_and_successor.ISOLATION_FULL_CAPTURE = True
