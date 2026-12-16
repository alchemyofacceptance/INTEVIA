# Reference only. DISC2-19 before BN1. Never collect or run.
# tests/test_cq_decisions.py:988–1316, main 66fc0ed2178f38788a248e699090d10bf5acdfcb
# Input tree 89c6d032c8bea65468c05f8b3076639cb9b96ad9. Forward checks remain active.
r'''
    def test_atomic_result_integrity_and_populated_reversal(self):
        """DISC2-19. A populated forum/CQ journey keeps its committed history through rollback and reversal.

        Reversal cases from test_history_retirement_guards_rollback_and_reversal (0072),
        test_guards_rollback_request_scope_and_populated_reversal (0073) and
        test_access_refusal_rollback_and_populated_reversal (0074) join 0075.
        """
        lo, scope, people, settings_version = self.setup_board(3)
        journey, category_id = self.confirmed(scope, people)
        ballot = cq_reads.vote_status(**journey)["ballot"]
        for member in people[:2]:
            self.cast(journey, ballot, member)
        key = uuid4()
        with transaction.atomic():
            self.cast(journey, ballot, people[2], key=key)
            result = self.closed(journey, ballot)["post_uuid"]
            self.assertEqual(
                models.LivingOrganismEvent.objects.filter(
                    event_uuid__in=[result, key]
                ).count(),
                2,
            )
            transaction.set_rollback(True)
        self.assertFalse(
            models.LivingOrganismEvent.objects.filter(
                event_uuid__in=[key, result]
            ).exists()
        )
        self.assertEqual(cq_reads.vote_status(**journey)["participated"], 2)
        self.cast(journey, ballot, people[2], key=key)
        result = self.closed(journey, ballot)["post_uuid"]
        self.assertEqual(self.facts(result)["authority_source"]["kind"], "RULE")
        with (
            self.assertRaises(IntegrityError) as forged,
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """INSERT INTO public.core_cqact(act_uuid,organism_id,board_uuid,thread_uuid,operation,
                  actor_id,actor_epoch,received_at,request,facts) SELECT %s,organism_id,board_uuid,thread_uuid,
                  operation,actor_id,actor_epoch,public.intevia_clock_statement(),request,facts FROM public.core_cqact WHERE act_uuid=%s""",
                [uuid4(), result],
            )
        self.assertEqual(forged.exception.__cause__.diag.message_primary, "CQ_COMPLETE")
        def category_versions():
            return [row["version_uuid"] for row in disc.category_history(**scope, category_uuid=category_id)]

        def opening_body():
            return posts.read_thread(**journey)["posts"][0]["markdown"]

        versions = category_versions()
        self.assertTrue(versions, "The functional category needs its recorded provisioning version.")
        checks = (
            ("0072_discussion_boards", "DISC1 reversal refused while discussion history exists.",
             category_versions, versions),
            ("0073_discussion_posts", "DISC1 P2 reversal refused while post history exists.",
             opening_body, "Open on Saturdays"),
            ("0074_cq_clarity", "DISC2 reversal refused while CQ history exists.",
             lambda: cq.settings(**scope)["version"], settings_version),
            ("0075_cq_decisions", "DISC2 vote reversal refused while ballot history exists.",
             lambda: self.closed(journey, ballot)["post_uuid"], result),
        )
        for module, refusal, read_back, expected in checks:
            with self.subTest(reversal=module):
                migration = import_module("core.migrations." + module)
                with connection.schema_editor(atomic=True) as editor, self.assertRaises(RuntimeError) as stopped:
                    migration.reverse(None, editor)
                self.assertEqual(str(stopped.exception), refusal)
                self.assertEqual(read_back(), expected)

        terms = import_module("core.migrations.0082_elect_term_continuity")
        continuity = import_module("core.migrations.0083_elect_board_continuity")
        hard = terms.hard
        with connection.schema_editor(atomic=True) as editor, connection.cursor() as cursor:
            committees = import_module("core.migrations.0084_committee_mandates")
            board_voting = import_module("core.migrations.0085_board_voting")
            board_continuity = import_module("core.migrations.0086_board_continuity")
            stand_down = import_module("core.migrations.0087_members_stand_down")
            makeup = import_module("core.migrations.0088_constitutional_board_makeup")
            restoration = import_module("core.migrations.0089_members_restore_board")
            supersession = import_module("core.migrations.0090_stand_down_supersession")
            # TIMED EVENTS: 0094 replaces cmt_changed(), which 0084's reverse checks. It unwinds first.
            dated_end = import_module("core.migrations.0094_te_committee")
            # TIMED EVENTS: 0095 replaces te_consumers(), which 0094's reverse checks. It unwinds first.
            c2_join = import_module("core.migrations.0095_te_c2_join")
            # INTEVIA Clock: 0102 and 0101 move functions of 0089 to 0095 and of 0083 to 0087 onto the clock, and
            # those migrations' reverses check the landed text. They unwind first, newest first, and are applied
            # again last, which itself requires the landed text.
            clock_0081_0087 = import_module("core.migrations.0101_clock_storage_0081_0087")
            clock_0088_0095 = import_module("core.migrations.0102_clock_storage_0088_0095")
            records = import_module("core.migrations.0106_circle_vacancy_records")
            committee_cut = import_module("core.migrations.0107_committee_circle_dormancy")
            reseat = import_module("core.migrations.0108_circle_reseat")
            chair = import_module("core.migrations.0109_committee_chair_reservation")
            care = import_module("core.migrations.0111_care_office_record")
            account = import_module("core.migrations.0113_care_system_account")
            board = import_module("core.migrations.0114_alpha_treasurer_board_clause")
            # Unwind the preparation rule, then the three CARE migrations, in reverse order.
            preparer = import_module("core.migrations.0115_suggestion_preparer")
            clarity_open = import_module("core.migrations.0116_clarity_full_participation")
            chair_commands = import_module("core.migrations.0117_board_chair_commands")
            author_clarity = import_module("core.migrations.0118_author_clarity_and_conflict")
            c500_state, overlays = c500_migration_overlays()
            *earlier, quota_base, period_base = overlays
            self.assertEqual((quota_base.name, period_base.name),
                             ("0147_application_reason_quota", "0148_application_claim_period"),
                             "Keep the listing and period guards at their own migration boundaries.")
            def vote_definitions():
                cursor.execute("""
                    SELECT pg_get_functiondef('public.cq_source(bigint,uuid,uuid,text,bigint,timestamptz)'::regprocedure),
                           pg_get_functiondef('public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)'::regprocedure),
                           pg_get_functiondef('public.cq3_attachment_facts(public.core_cqact,timestamptz)'::regprocedure),
                           pg_get_viewdef('public.cq_phases'::regclass)
                """)
                return cursor.fetchone()

            earlier_settings = list(models.LOApplicationSettingsVersion.objects.filter(
                living_organism=lo, entitlement_choice=None).order_by("pk").values_list("pk", "applications_open"))
            self.assertTrue(any(opened for _, opened in earlier_settings), "Start with an explicitly open version.")
            # Exercise the actual reverse inside a savepoint, then discard only our listed fixture.
            from django.db import DatabaseError

            def listing_state():
                cursor.execute("""
                    SELECT (SELECT jsonb_agg(to_jsonb(s) ORDER BY s.id)
                              FROM public.core_loapplicationsettingsversion s),
                           (SELECT array_agg(ARRAY[pg_get_triggerdef(t.oid), t.tgenabled::text,
                                                   pg_get_functiondef(t.tgfoid)] ORDER BY t.tgname)
                              FROM pg_trigger t WHERE
                              (t.tgrelid, t.tgname) IN (
                                ('public.core_application'::regclass, 's3_10_application_reason'),
                                ('public.core_livingorganismevent'::regclass, 's3fu_11_written_question'))),
                           pg_get_functiondef('public.se_package_limits(uuid,integer,text,text,jsonb)'::regprocedure),
                           pg_get_functiondef('public.se_entitlement_limits_valid(jsonb)'::regprocedure),
                           pg_get_functiondef('public.s015_entitlement_limit(uuid,text,timestamptz)'::regprocedure),
                           (SELECT pg_get_constraintdef(oid) FROM pg_constraint
                              WHERE conrelid = 'public.core_loapplicationsettingsversion'::regclass
                                AND conname = 'application_listing_requires_open_or_closed_choice_ck')
                """)
                return cursor.fetchone()

            open_pk = next(pk for pk, opened in earlier_settings if opened)
            stale = models.LOApplicationSettingsVersion.objects.get(pk=open_pk)
            stale.pk = None
            stale.version_uuid = uuid4()
            stale.supersedes_id = None
            stale.directory_listed = True
            stale.recorded_at = None
            with self.assertRaises(IntegrityError, msg="A copy without the current predecessor must fail.") as bad:
                with transaction.atomic():
                    stale.save(force_insert=True)
            self.assertEqual(bad.exception.__cause__.diag.message_primary,
                             "APPLICATION_SETTINGS_PREDECESSOR_MISMATCH",
                             "Report the wrong predecessor independently of the period.")
            # Test the 0147 listing veto at 0147 with its historical row type.
            parent_state = MigrationLoader(None).project_state([("core", quota_base.name)])
            from copy import copy
            period_base = copy(period_base)
            evidence = import_module("core.migrations.0148_application_claim_period").CLAIM_EVIDENCE
            # Keep the assignment columns and their reverse veto together at head.
            # This rehearsal unwinds the overlapping definitions, never claim evidence.
            period_base.operations = [step for step in period_base.operations if step not in evidence]
            self.assertEqual(len(period_base.operations), len(overlays[-1].operations) - len(evidence),
                             "Keep all assignment evidence operations outside the forum overlay walk.")
            period_base.unapply(parent_state, editor)
            historical = parent_state.apps.get_model("core", "LOApplicationSettingsVersion")
            with transaction.atomic():
                listed = historical.objects.using(connection.alias).get(pk=open_pk)
                listed.pk = None
                listed.version_uuid = uuid4()
                listed.directory_listed = True
                listed.recorded_at = None
                listed.save(force_insert=True)
                snapshot = listing_state()
                self.assertEqual(len(snapshot[1]), 2, "Both prospective guards must exist before reversal.")
                with self.assertRaises(DatabaseError, msg="Protect even a listed draft on reversal.") as stopped:
                    with transaction.atomic():
                        quota_base.unapply(c500_state, editor)
                self.assertEqual(stopped.exception.__cause__.diag.message_primary,
                                 "Cannot remove directory choices while a listed settings version exists. "
                                 "Remove listed versions in a deliberate data step first.",
                                 "Explain the deliberate data step needed before reversing.")
                self.assertEqual(listing_state(), snapshot,
                                 "A refused reverse must preserve settings, both guards and the package catalogue.")
                transaction.set_rollback(True)
            at_head = vote_definitions()
            for migration in reversed(overlays[:-1]):
                migration.unapply(c500_state, editor)
            author_clarity.uninstall(None, editor)
            chair_commands.uninstall(None, editor)
            clarity_open.uninstall(None, editor)
            preparer.uninstall(None, editor)  # 0084 checks its own cq_source body on descent.
            board.uninstall(None, editor)
            account.uninstall(None, editor)
            care.uninstall(None, editor)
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
            clock_0088_0095.uninstall(None, editor)
            clock_0081_0087.uninstall(None, editor)
            c2_join.uninstall(None, editor)
            dated_end.uninstall(None, editor)
            supersession.uninstall(None, editor)
            restoration.uninstall(None, editor)
            makeup.uninstall(None, editor)
            stand_down.uninstall(None, editor)
            board_continuity.uninstall(None, editor)
            board_voting.uninstall(None, editor)
            committees.change(editor, True)
            continuity.uninstall(None, editor)
            terms.uninstall(None, editor)
            hard.uninstall(None, editor)
            self.assertIsNone(hard.installed(cursor, hard.SELECTOR))
            for signature, previous, _ in hard.edits():
                self.assertEqual(hard.installed(cursor, signature), hard.body(previous), signature)
            self.assertEqual(self.closed(journey, ballot)["post_uuid"], result)
            hard.install(None, editor)
            for signature, _, replacement in hard.edits():
                self.assertEqual(hard.installed(cursor, signature), hard.body(replacement), signature)
            self.assertEqual(hard.installed(cursor, hard.SELECTOR), hard.body(hard.SELECTOR_SQL))
            terms.install(None, editor)
            for signature, _, replacement in terms.edits():
                self.assertEqual(hard.installed(cursor, signature), hard.body(replacement), signature)
            continuity.install(None, editor)
            for _, replacement in continuity.edits():
                signature = continuity.signature(replacement)
                self.assertEqual(hard.installed(cursor, signature), hard.body(replacement), signature)
            committees.change(editor, False)
            board_voting.install(None, editor)
            board_continuity.install(None, editor)
            stand_down.install(None, editor)
            makeup.install(None, editor)
            restoration.install(None, editor)
            supersession.install(None, editor)
            dated_end.install(None, editor)
            c2_join.install(None, editor)
            clock_0081_0087.install(None, editor)
            clock_0088_0095.install(None, editor)
            import_module("core.migrations.0105_circle_vacancy_episode").install(None, editor)
            records.install(None, editor)
            committee_cut.install(None, editor)
            self.assertEqual(records.episode.definition(cursor, committee_cut.APART), committee_cut.APART_SQL)
            reseat.install(None, editor)
            reseat.expect(cursor, True)
            chair.install(None, editor)
            care.install(None, editor)
            account.install_migration(None, editor)
            board.install(None, editor)
            preparer.install(None, editor)
            clarity_open.install(None, editor)
            chair_commands.install(None, editor)
            author_clarity.install(None, editor)
            # Restore through the settings column. The real intake needs autocommit
            # while the earlier answer is created, before the prospective guards.
            for migration in earlier:
                c500_state = migration.apply(c500_state, editor)
            quota = copy(quota_base)
            period = copy(period_base)
            schema_steps = [op for op in period_base.operations if isinstance(op, migrations.AddField)]
            remaining_steps = [op for op in period_base.operations if not isinstance(op, migrations.AddField)]
            column, guards = quota.operations
            quota.operations = [column]
            try:
                with transaction.atomic():
                    c500_state = quota.apply(c500_state, editor)
                    # The live submission reads the settings row before 0147's prospective guards.
                    # Supply its two nullable fields here. Restore the function overlays in order.
                    period.operations = schema_steps
                    c500_state = period.apply(c500_state, editor)
            except IntegrityError as exc:
                if exc.__cause__.diag.constraint_name != "application_listing_requires_open_or_closed_choice_ck":
                    raise
                self.fail("Keep every earlier open choice and infer no permission to list.")

        from unittest.mock import patch
        from src.intevia.services import organism_application_service as submission

        try:
            restored = list(models.LOApplicationSettingsVersion.objects.filter(
                living_organism=lo, entitlement_choice=None).order_by("pk").values_list(
                    "pk", "applications_open", "directory_listed"))
            self.assertEqual(restored, [(pk, opened, False) for pk, opened in earlier_settings],
                             "Keep every earlier open choice and infer no permission to list.")
            person = support.register_test_learner(username="prior-" + uuid4().hex)
            question = models.LOApplicationQuestionVersion.objects.get(living_organism=lo)
            service = submission.OrganismApplicationService(
                authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=support.database_now)
            now = support.database_now()
            key = uuid4().hex
            with patch.object(submission, "_validate_gateway_answer", return_value=None):
                prior = service.submit_application(submission.SubmitApplicationCommand(
                    credential=person.credential, living_organism_id=lo.organism_id,
                    request_reference="prior:" + key, idempotency_key=key, occurred_at=now, effective_at=now,
                    question_version_uuid=question.version_uuid, answer="An earlier reason."))
            row = models.Application.objects.get(application_uuid=prior.application_uuid)
            before = (row.pk, row.question_version_id, row.recorded_at, row.answer.encode())
            self.assertEqual(before[-1], b"An earlier reason.", "Start with a stored short answer.")
        finally:
            quota.operations = [guards]
            try:
                with connection.schema_editor(atomic=True) as editor:
                    c500_state = quota.apply(c500_state, editor)
                    period.operations = remaining_steps
                    period.apply(c500_state, editor)
            except IntegrityError as exc:
                if exc.__cause__.diag.constraint_name != "application_reason_canonical_length":
                    raise
                self.fail("Earlier short answers must not prevent installation.")
        self.assertEqual(list(models.LOApplicationSettingsVersion.objects.filter(
            living_organism=lo, entitlement_choice=None).order_by("pk").values_list(
                "pk", "claim_period_days", "claim_period_decision")),
            [(pk, None, None) for pk, _ in earlier_settings],
            "A round trip must not turn an implicit default into an election.")
        row.refresh_from_db()
        self.assertEqual((row.pk, row.question_version_id, row.recorded_at, row.answer.encode()), before,
                         "Installation must neither replace nor rewrite an earlier answer.")
        with connection.cursor() as cursor:
            self.assertEqual(vote_definitions(), at_head, "Restore the C1-500 vote functions and phase view at head.")
            self.assertEqual(records.trigger(cursor, "zz_te_origin"), records.ORIGIN_TRIGGER)
            cursor.execute("SELECT to_regprocedure(%s)", ["public.circle_episode(bigint,timestamptz,timestamptz)"])
            self.assertIsNotNone(cursor.fetchone()[0], "DISC2-19 must restore the episode reading at head.")
        self.assertEqual(self.closed(journey, ballot)["post_uuid"], result)
'''
