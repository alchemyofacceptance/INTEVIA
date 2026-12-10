# Source tests/test_uc1_appearance.py lines 5-5 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_uc1_appearance.py lines 14-72 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# AppearanceMigrationTests and its sole test
r'''
class AppearanceMigrationTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_existing_identity_follows_device(self):
        """0112 gives old and new identities the device default. The model and database admit
        device, light and dark; a fourth choice is refused without changing the stored preference.
        """
        executor = MigrationExecutor(connection)
        migration = executor.loader.get_migration("core", "0112_identity_colour_mode")
        parent = executor.loader.project_state(migration.dependencies)
        # Exercise only this migration, even when another migration follows it.
        executor.unapply_migration(parent, migration)
        try:
            with connection.cursor() as cursor:
                existing = seed_identity(cursor, "uc1-existing")
        finally:
            executor.apply_migration(parent, migration)

        reader = connection.copy()
        self.addCleanup(reader.close)

        def stored(pk):
            with reader.cursor() as cursor:
                cursor.execute("SELECT colour_mode FROM public.core_identity WHERE id = %s", [pk])
                return cursor.fetchall()

        self.assertEqual(stored(existing), [("device",)],
                         "A pre-existing identity must follow the device after upgrade.")
        new = create_test_identity(username="uc1-appearance-new")
        self.assertEqual((new.colour_mode, stored(new.pk)), ("device", [("device",)]),
                         "A newly created identity must follow the device by default.")
        with connection.cursor() as cursor:
            sql_created = seed_identity(cursor, "uc1-sql-default")
        self.assertEqual(stored(sql_created), [("device",)],
                         "An insert that omits the preference must receive the database default.")

        field = Identity._meta.get_field("colour_mode")
        for mode in ("light", "dark", "device"):
            with self.subTest(mode=mode):
                try:
                    field.clean(mode, new)
                    Identity.objects.filter(pk=new.pk).update(colour_mode=mode)
                except (ValidationError, IntegrityError) as exc:
                    self.fail(f"The model and database must accept the colour choice {mode!r}: {exc}")
                self.assertEqual(stored(new.pk), [(mode,)],
                                 "The requested colour choice must be visible on a second connection.")

        with self.assertRaises(ValidationError, msg="The model must reject an unknown colour choice."):
            field.clean("sepia", new)
        with self.assertRaises(IntegrityError, msg="The database must reject an unknown colour choice.") as refusal:
            with transaction.atomic():
                Identity.objects.filter(pk=new.pk).update(colour_mode="sepia")
        diagnostic = refusal.exception.__cause__.diag
        self.assertEqual((diagnostic.sqlstate, diagnostic.constraint_name), ("23514", "identity_colour_mode_valid"),
                         "An unknown colour choice must be refused by the named colour constraint.")
        self.assertEqual(stored(new.pk), [("device",)],
                         "A refused fourth choice must preserve the last committed colour preference.")


'''
