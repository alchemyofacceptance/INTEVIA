# Source tests/test_board_discussion_audience.py lines 294-337 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_0119_round_trip_restores_the_exact_posting_guard
r'''

    def test_0119_round_trip_restores_the_exact_posting_guard(self):
        """Exercise the real migration operations in a rolled-back schema transaction."""
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        edge = executor.loader.get_migration("core", "0119_board_discussion_read_audience")
        parent = executor.loader.project_state(edge.dependencies)
        helpers = ["public.disc_read_audience(bigint,bigint,bigint,text,timestamptz)",
                   "public.disc_board_place_ok(bigint,bigint,bigint,timestamptz)"]

        def catalogue():
            return one("""SELECT pg_get_functiondef(%s::regprocedure), pg_get_functiondef(%s::regprocedure),
                                 pg_get_functiondef(to_regprocedure(%s)), pg_get_functiondef(to_regprocedure(%s))""",
                       [SOURCE, AUDIENCE, *helpers])

        posts = import_module("core.migrations.0073_discussion_posts")
        extract = import_module("core.migrations.0076_cq_authority").function
        body = import_module("core.migrations.0081_hard_voting_authority").body
        old_body = body(extract(posts.FORWARD, "discp_source"))
        head = catalogue()
        self.assertTrue(all(head), "Both Board helpers and the two original audience gates must exist at head.")
        guidance = executor.loader.get_migration("core", "0138_care_discussion_guidance")
        guidance_parent = executor.loader.project_state(guidance.dependencies)
        uptake = executor.loader.get_migration("core", "0139_care_offer_uptake")
        uptake_parent = executor.loader.project_state(uptake.dependencies)
        with transaction.atomic():
            executor.unapply_migration(uptake_parent, uptake)
            executor.unapply_migration(guidance_parent, guidance)
            executor.unapply_migration(parent, edge)
            old_source, old_audience, read, place = catalogue()
            self.assertEqual((read, place), (None, None), "The reverse must remove both new helpers.")
            self.assertEqual(one("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [SOURCE]),
                             (old_body,), "Reversing must restore the exact posting source received from 0073.")
            self.assertNotEqual(head[0], old_source, "The forward migration must change the posting source.")
            self.assertEqual(head[1], old_audience, "The original audience must stay byte-identical across 0119.")
            executor.apply_migration(parent, edge)
            executor.apply_migration(guidance_parent, guidance)
            executor.apply_migration(uptake_parent, uptake)
            self.assertEqual(catalogue(), head, "Forward again must restore all four complete definitions.")
            transaction.set_rollback(True)
        self.assertEqual(catalogue(), head, "The round-trip test must leave the received head intact.")

    test_0119_round_trip_restores_the_exact_posting_guard.ISOLATION_FULL_CAPTURE = True
'''
