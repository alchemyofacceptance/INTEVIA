# Source tests/test_discussion_office_links.py lines 4-4 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import import_module
r'''
from importlib import import_module
'''

# Source tests/test_discussion_office_links.py lines 8-8 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_discussion_office_links.py lines 17-17 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import current_applied_core_head, migrate_to_target_with_restore
r'''
from tests.s015_0021_support import current_applied_core_head, database_now, migrate_to_target_with_restore
'''

# Source tests/test_discussion_office_links.py lines 507-601 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# DiscussionOfficeMigrationTests and its sole test
r'''


class DiscussionOfficeMigrationTests(TransactionTestCase):
    def test_migration_preserves_link_history(self):
        """0110 round-trips unlinked history and refuses to discard a recorded office link."""
        migration = import_module("core.migrations.0110_discussion_office_link")
        parent, = migration.Migration.dependencies
        head = ("core", "0110_discussion_office_link")

        def footprint():
            """Observe the installed schema and each thread pin, including after an unexpected descent."""
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT attnum, atttypid::regtype::text, attnotnull
                    FROM pg_catalog.pg_attribute
                    WHERE attrelid='public.core_discthread'::regclass
                      AND attname='office_definition_uuid' AND NOT attisdropped
                """)
                column = cursor.fetchone()
                cursor.execute("SELECT pg_get_indexdef(to_regclass('public.discp_thread_office_idx'))")
                index, = cursor.fetchone()
                bodies = []
                for signature in (migration.EXECUTE, migration.INPUT):
                    cursor.execute("SELECT prosrc FROM pg_catalog.pg_proc WHERE oid=to_regprocedure(%s)", [signature])
                    bodies.append(cursor.fetchone()[0])
                pins = None
                if column is not None:
                    cursor.execute("SELECT thread_uuid, office_definition_uuid FROM public.core_discthread ORDER BY thread_uuid")
                    pins = dict(cursor.fetchall())
                return column, index, bodies, pins

        owner, author = laws.ordinary_birth()
        circle = circle_commands.form(credential=author.credential, organism_uuid=owner.organism_id,
                                      circle_uuid=uuid4(), kind="GENERIC", purpose="Office link history", request_uuid=uuid4())
        category = discussion_category(owner, author, circle.circle_uuid)
        office = record_office(owner, author, office_basis(owner, author))
        first = discussion_posts.start_topic(**public_start_args(owner, author, circle, category))
        self.assertIsNone(footprint()[3][first["thread"]])

        # This committed descent has real unlinked data. Register restoration of the received heads first.
        received_head = current_applied_core_head(connection)
        migrate_to_target_with_restore(self, parent)
        column, index, bodies, _ = footprint()
        self.assertEqual((column, index, bodies), (None, None, [prior for _, prior, _ in migration.REPLACEMENTS]))
        # Submit the old wire format to the installed 0109 writer and retain its actual answer.
        old = start(category)
        result = discussion._rows("SELECT public.discp_execute(%s::jsonb,%s,%s,%s,%s) AS receipt",
                                  [json.dumps(old), MARKDOWN, author.pk, author.access_epoch, database_now()])[0]["receipt"]
        receipt = {key: UUID(value) for key, value in result.items()}
        MigrationExecutor(connection).migrate([head])
        column, index, bodies, pins = footprint()
        self.assertIsNotNone(column)
        self.assertEqual(column[1:], ("uuid", False))
        self.assertIsNotNone(index)
        self.assertEqual(bodies, [after for _, _, after in migration.REPLACEMENTS])
        self.assertEqual((pins[first["thread"]], pins[receipt["thread"]]), (None, None))
        # Replay and link through the current services with their received Identity schema.
        MigrationExecutor(connection).migrate(received_head)
        retry = public_start_args(owner, author, circle, category)
        retry.update(thread_uuid=UUID(old["thread"]), post_uuid=UUID(old["post"]),
                     request_uuid=UUID(old["request"]), title=old["title"])
        self.assertEqual(discussion_posts.start_topic(**retry), receipt)

        linked = discussion_posts.start_topic(**public_start_args(owner, author, circle, category),
                                              office_definition_uuid=office)
        # Observe only the 0110 inverse, after later migrations have left the schema.
        MigrationExecutor(connection).migrate([head])
        before = footprint()
        self.assertEqual(before[3][linked["thread"]], office)
        ddl = []

        def observe_ddl(execute, sql, params, many, context):
            # A later atomic rollback must not mask a destructive step taken before refusal.
            verb = str(sql).split(None, 1)[0].upper()
            if verb in {"CREATE", "ALTER", "DROP", "UPDATE", "DELETE", "TRUNCATE"}:
                ddl.append(verb)
            return execute(sql, params, many, context)

        with transaction.atomic():
            verdict = "reversed"
            try:
                with connection.execute_wrapper(observe_ddl):
                    MigrationExecutor(connection).migrate([parent])
            except RuntimeError as exc:
                verdict = str(exc)
            after = footprint()
            # Roll back even a successful broken downgrade, including its lost pins and migration ledger row.
            transaction.set_rollback(True)

        self.assertEqual((verdict, ddl, after == before),
                         ("0110 keeps the Board office chosen for a recorded Topic. Leave 0110 applied to preserve that link.",
                          [], True),
                         "A recorded link must stop reversal before any schema or data change and retain the whole footprint.")

    test_migration_preserves_link_history.ISOLATION_FULL_CAPTURE = True
'''
