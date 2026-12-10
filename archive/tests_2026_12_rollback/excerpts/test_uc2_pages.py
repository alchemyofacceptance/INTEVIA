# Source tests/test_uc2_pages.py lines 4-4 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import import_module
r'''
from importlib import import_module
'''

# Source tests/test_uc2_pages.py lines 10-10 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_uc2_pages.py lines 15-15 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import ClockConversionRefused, swap
r'''
from core.migrations._clock_conversion import ClockConversionRefused, swap
'''

# Source tests/test_uc2_pages.py lines 19-19 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import before_c500
r'''
from tests.c500_migration_support import before_c500
'''

# Source tests/test_uc2_pages.py lines 30-32 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import NON_CORE_TRIGGER_DELTAS
r'''
from verification.isolation.state import NON_CORE_TRIGGER_DELTAS


'''

# Source tests/test_uc2_pages.py lines 261-310 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_0115_preparation_body_and_authority_round_trip
r'''
    def test_0115_preparation_body_and_authority_round_trip(self):
        owner, board, _, chair, author = seated_board(clarity=True)
        support = post_support.DiscussionPostTests()
        args = support.board(owner, chair, board) | {"credential": author.credential}
        topic = support.start(args, topic_type="SUGGESTION")
        scope = support.read_args(args) | {"thread_uuid": topic["thread"]}
        cq.put_forward(**scope, version_uuid=topic["version"], request_uuid=uuid4())

        def installed():
            row, = discussion._rows("""SELECT octet_length(convert_to(prosrc,'UTF8')) AS bytes,
                encode(sha256(convert_to(prosrc,'UTF8')),'hex') AS digest FROM pg_proc
                WHERE oid=to_regprocedure('public.cq_source(bigint,uuid,uuid,text,bigint,timestamptz)')""")
            return row["bytes"], row["digest"], cq.board_topic_vote(**scope).get("operation")

        original = (4582, "f92eef4fe708e9f97984aee177b13f0cb576a3432d85b1e6a971fe8acf3cfe5b", None)
        revised = (5381, "2dcb881609dd82fe12e3efcbb0de86e0232f410e247ef18b1a11e4c0b9e9e4bc", "PREPARED")
        executor = MigrationExecutor(connection)
        edge = executor.loader.get_migration("core", "0115_suggestion_preparer")
        before = executor.loader.project_state(edge.dependencies)
        chair_head = (7015, "3dcef46dadf792068cafdd409f237e16dd74d4c1ca764c5a0bfdd944ff33f84f", "PREPARED")
        chair_edge = executor.loader.get_migration("core", "0117_board_chair_commands")
        chair_base = executor.loader.project_state(chair_edge.dependencies)
        author_edge = executor.loader.get_migration("core", "0118_author_clarity_and_conflict")
        author_base = executor.loader.project_state(author_edge.dependencies)
        received = installed()
        with transaction.atomic():
            # The live page reader still needs the C1-500 views. Unwind only the
            # two later function-swap steps that own the phase and authority bodies.
            with connection.schema_editor() as editor:
                for name in ("0128_independent_suggestions", "0126_pair_clarity"):
                    import_module("core.migrations." + name).uninstall(None, editor)
            executor.unapply_migration(author_base, author_edge)
            self.assertEqual(installed(), chair_head, "At 0117 the Chair rule must still admit the author.")
            executor.unapply_migration(chair_base, chair_edge)
            self.assertEqual(installed(), revised, "Reversing 0117 must restore the complete 0115 function.")
            executor.unapply_migration(before, edge)
            self.assertEqual(installed(), original, "Reversing must restore the complete office-only predecessor.")
            executor.apply_migration(before, edge)
            self.assertEqual(installed(), revised, "Forward must install the complete new body and admit the author.")
            executor.unapply_migration(before, edge)
            self.assertEqual(installed(), original, "A second reversal must restore the exact old function.")
            executor.apply_migration(before, edge)
            self.assertEqual(installed(), revised, "Forward again must restore the identical author rule.")
            executor.apply_migration(chair_base, chair_edge)
            self.assertEqual(installed(), chair_head, "Forward again must restore every byte of the Chair rule.")
            transaction.set_rollback(True)
        self.assertEqual(installed(), received, "Rollback must leave the received 0118 head intact.")

    test_0115_preparation_body_and_authority_round_trip.ISOLATION_FULL_CAPTURE = True

'''

# Source tests/test_uc2_pages.py lines 950-1006 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_0116_reverses_and_refuses_installed_drift
r'''
    def test_0116_reverses_and_refuses_installed_drift(self):
        migration = import_module("core.migrations.0116_clarity_full_participation")
        executor = MigrationExecutor(connection)
        edge = executor.loader.get_migration("core", "0116_clarity_full_participation")
        state = executor.loader.project_state(edge.dependencies)
        # Independent known-answer pairs from P0 Appendix A, in installation order.
        known = BR2_CATALOGUE_PINS

        def catalogue():
            with connection.cursor() as cursor:
                pins = []
                for signature, _, _ in known:
                    cursor.execute("""SELECT octet_length(convert_to(prosrc,'UTF8')),
                        encode(sha256(convert_to(prosrc,'UTF8')),'hex') FROM pg_proc
                        WHERE oid=to_regprocedure(%s)""", [signature])
                    pins.append(cursor.fetchone())
                cursor.execute("""SELECT count(*) FILTER (WHERE NOT t.tgisinternal),
                    count(*) FILTER (WHERE c.relname='core_cqact' AND t.tgname='cq_br2_confirm')
                    FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                    WHERE c.relnamespace=current_schema()::regnamespace""")
                count, br2 = cursor.fetchone()
                cursor.execute("SELECT app,name FROM django_migrations")
                applied = set(cursor.fetchall())
            non_core = sum(n for key, n in NON_CORE_TRIGGER_DELTAS.items() if key in applied)
            return pins, count - non_core, br2

        parent = ([old for _, old, _ in known], 738, 0)
        revised = ([new for _, _, new in known], 739, 1)
        author_edge = executor.loader.get_migration("core", "0118_author_clarity_and_conflict")
        author_base = executor.loader.project_state(author_edge.dependencies)
        received = catalogue()
        with before_c500():
            executor.unapply_migration(author_base, author_edge)
            self.assertEqual(catalogue(), revised, "The 0117 edge retains the four exact 0116 bodies and its trigger.")
            executor.unapply_migration(state, edge)
            self.assertEqual(catalogue(), parent, "Reverse must restore all four 0115 bodies and remove the new trigger.")
            # Drift the last routine so a refused forward also tests rollback of the first three swaps.
            signature, before, _ = migration.qualified_bodies()[-1]
            with connection.cursor() as cursor:
                swap(cursor, signature, before, before + "\n")
            drifted = catalogue()
            with self.assertRaises(ClockConversionRefused, msg="Forward must refuse drift in the last installed body."):
                with transaction.atomic():
                    executor.apply_migration(state, edge)
            self.assertEqual(catalogue(), drifted, "A refused forward must roll back all preceding swaps.")
            with connection.cursor() as cursor:
                swap(cursor, signature, before + "\n", before)
            executor.apply_migration(state, edge)
            self.assertEqual(catalogue(), revised, "A clean forward must install the exact approved catalogue.")
            executor.unapply_migration(state, edge)
            self.assertEqual(catalogue(), parent, "Reversing the fresh installation must reproduce the same parent.")
            executor.apply_migration(state, edge)
            self.assertEqual(catalogue(), revised, "Forward again must reproduce the identical catalogue.")
        self.assertEqual(catalogue(), received, "The round trip must leave the received 0118 head intact.")

    test_0116_reverses_and_refuses_installed_drift.ISOLATION_FULL_CAPTURE = True

'''

# Source tests/test_uc2_pages.py lines 1921-1967 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_0118_reverses_to_the_five_exact_0117_bodies
r'''

    def test_0118_reverses_to_the_five_exact_0117_bodies(self):
        known = (
            ("public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)",
             (10796, "4f2afac2d23f6f5ffc82fb1292325c392d384e60734c5f5ece0cc499524bdddc"),
             (11780, "e01827c071a370ff03d8438aeed5ebea52e44c5b975ae09909f84c68e90c403c")),
            ("public.cq_open_source(bigint,uuid,uuid,bigint,bigint,jsonb)",
             (776, "0bba7e8d526aa151f3fe2a7c5fc0fc4bd4731b2b9a2a75fe6f43a337d6aa2e9a"),
             (803, "f2971d236ed135cc6a43a0198acdd6728eb1cfd8763611bdcfb01107159c68c6")),
            ("public.cq_vote_followup()",
             (1218, "48bf4c6444e05daaff92a1a370dc88f4a6193d58ccdde5522ec2103d1d69d43b"),
             (1287, "d83877525c46c36ffb02281a900e56029b832f8ff586138b273ecef93356d3e3")),
            ("public.cq_complete()",
             (6506, "2ef23724983d44ef5af47f8897b4051ee0d3f76c0c6b8ee82da48edba8f2bfe6"),
             (6522, "b1d35a0ba1be2445dd7513dcaebf65c90d6ee037386aa837ca16bce45d07ccc1")),
            ("public.cq_source(bigint,uuid,uuid,text,bigint,timestamptz)",
             (7015, "3dcef46dadf792068cafdd409f237e16dd74d4c1ca764c5a0bfdd944ff33f84f"),
             (7143, "29eb48e8d128ac4ae5693444082ffa0dde0f76b1403cc98ca31da6935eb553e1")),
        )

        def catalogue():
            with connection.cursor() as cursor:
                result = []
                for signature, _, _ in known:
                    cursor.execute("""SELECT octet_length(convert_to(prosrc,'UTF8')),
                                      encode(sha256(convert_to(prosrc,'UTF8')),'hex') FROM pg_proc
                                      WHERE oid=to_regprocedure(%s)""", [signature])
                    result.append(cursor.fetchone())
                return result

        previous, current = [old for _, old, _ in known], [new for _, _, new in known]
        executor = MigrationExecutor(connection)
        edge = executor.loader.get_migration("core", "0118_author_clarity_and_conflict")
        state = executor.loader.project_state(edge.dependencies)
        received = catalogue()
        with before_c500():
            self.assertEqual(catalogue(), current, "Head must contain the five independently pinned 0118 bodies.")
            with transaction.atomic():
                executor.unapply_migration(state, edge)
                self.assertEqual(catalogue(), previous, "Reversal must restore every byte present at 0117.")
                executor.apply_migration(state, edge)
                self.assertEqual(catalogue(), current, "Forward must reinstall the five identical 0118 bodies.")
                transaction.set_rollback(True)
            self.assertEqual(catalogue(), current, "The witness must leave head intact.")
        self.assertEqual(catalogue(), received, "Restore the five bodies installed at the received head.")

    test_0118_reverses_to_the_five_exact_0117_bodies.ISOLATION_FULL_CAPTURE = True
'''
