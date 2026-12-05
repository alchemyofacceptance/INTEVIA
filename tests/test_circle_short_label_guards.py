"""Exercise migration 0144 at real opening, storage, upgrade and reversal boundaries."""

from importlib import import_module

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services._record_names import full_name_and_short_label
from src.intevia.services.circle_birth_messages import BirthRefused
from tests.s015_0021_support import (
    current_applied_core_head, database_now, migrate_to_target_with_restore,
)
from tests.test_circle_short_labels import counts, request
from tests.test_law_acts import ordinary_birth


def unnamed(lo, actor):
    args = request(lo, actor, None, None)
    circle = circles.form(**args)
    return dict(circle=circle, birth_event=models.CircleStateEvent.objects.get(circle=circle, sequence=1),
                purpose=args["purpose"], enterer=actor, enterer_access_epoch=actor.access_epoch,
                effective_at=database_now())


def diagnosis(error):
    cause = error.__cause__
    return cause.sqlstate, cause.diag.message_primary


class LabelGuards(TransactionTestCase):
    def setUp(self):
        self.lo, self.actor = ordinary_birth()
        self.migration = import_module("core.migrations.0144_circle_short_labels")

    def direct_refusal(self, fields, label, name, reason):
        with self.assertRaises(IntegrityError, msg="Storage must reject this direct description.") as denied:
            with transaction.atomic():
                models.CircleBirthDescription.objects.create(**fields, short_label=label, name=name)
        self.assertEqual(diagnosis(denied.exception), ("23514", reason),
                         "Only the selected description guard proves this refusal.")

    def test_format(self):
        """L15: the database enforces the complete short-label shape at insertion."""
        with transaction.atomic():
            fields = unnamed(self.lo, self.actor)
            for label in (None, "", " ", "River Team", "A--B", "-A", "A-", "A.B",
                          "A\n", "Cafe\u0301", "123456789012345"):
                with self.subTest(label=label):
                    self.direct_refusal(fields, label, "River", "U4_LABEL_SHAPE")
            record = models.CircleBirthDescription.objects.create(
                **fields, name="River team", short_label="Finance-Grants")
            self.assertEqual(record.short_label, "Finance-Grants",
                             "These same inputs must admit a valid fourteen-character short label.")

    def test_reserved(self):
        """L16: bypassing the command cannot bypass either official-name exclusion."""
        with transaction.atomic():
            fields = unnamed(self.lo, self.actor)
            for name, label in (("Care Team", "Team"), ("Team", "CaRe"),
                                ("The CARE Team", "Team"), ("A cArE Team", "Team"),
                                ("an Care", "Team"), ("Team", "CaRe-Help"), ("Team", "CARE-2"),
                                ("OurInTeViAHelp", "Help"), ("Team", "MyIntevia")):
                with self.subTest(name=name, label=label):
                    self.direct_refusal(fields, label, name, "U4_LABEL_RESERVED")
            row = models.CircleBirthDescription.objects.create(**fields, name="Community Care", short_label="Team")
            self.assertEqual(row.name, "Community Care", "Care later in the name must still be allowed.")

    def test_late_description(self):
        """L17: an earlier unnamed anchor cannot receive a new birth description."""
        fields = unnamed(self.lo, self.actor)
        self.direct_refusal(fields, "River", "River team", "U4_LABEL_BIRTH")

    def test_direct_duplicate(self):
        """L18: the database prevents a second case variant even without a service lookup."""
        circles.form(**request(self.lo, self.actor))
        with transaction.atomic():
            fields = unnamed(self.lo, self.actor)
            with self.assertRaises(IntegrityError, msg="A case variant must be taken.") as denied:
                with transaction.atomic():
                    models.CircleBirthDescription.objects.create(**fields, name="Other", short_label="RIVER")
            self.assertEqual(diagnosis(denied.exception), ("23505", "U4_LABEL_TAKEN"),
                             "The locked lookup must refuse before the unique index.")
            self.assertEqual(denied.exception.__cause__.diag.constraint_name, "u4_label_once",
                             "Only this constraint may be translated as a short-label clash.")

    def test_rollback(self):
        """L19: a late description failure rolls back the opening, place, office and activation."""
        args = request(self.lo, self.actor, "UniqueProbe")
        before = counts()
        hits = []

        def damage(execute, sql, params, many, context):
            if str(sql).startswith('INSERT INTO "core_circlebirthdescription"'):
                hits.append(params.count("UniqueProbe"))
                params = tuple("Bad--Label" if item == "UniqueProbe" else item for item in params)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(damage):
            with self.assertRaises(IntegrityError, msg="The damaged description must fail at storage.") as denied:
                circles.form(**args)
        self.assertEqual(hits, [1], "One actual description insert must have reached the guard.")
        self.assertEqual(diagnosis(denied.exception), ("23514", "U4_LABEL_SHAPE"),
                         "A shape failure must never be translated as a clash.")
        self.assertEqual(counts(), before, "No opening, activation, place, office or description may survive.")
        self.assertEqual(circles.form(**args).circle_uuid, args["circle_uuid"],
                         "The undamaged request must succeed after rollback.")

    def test_reverse_refuses(self):
        """L20: reversal refuses before dropping a recorded short label or its protections."""
        circle = circles.form(**request(self.lo, self.actor))
        with self.assertRaises(DatabaseError, msg="A populated reversal must refuse.") as denied:
            with transaction.atomic(), connection.schema_editor(atomic=False) as editor:
                self.migration.uninstall(None, editor)
        self.assertEqual(diagnosis(denied.exception),
                         ("P0001", "Recorded Circle labels exist. Refusing to remove their history."),
                         "A different database error cannot prove the history check.")
        self.assertEqual(models.CircleBirthDescription.objects.get(circle=circle).short_label, "River",
                         "The recorded short label must remain available.")
        with connection.cursor() as cur:
            cur.execute("SELECT to_regclass('public.u4_label_once') IS NOT NULL")
            self.assertTrue(cur.fetchone()[0], "The short-label index must survive the refusal.")

    def test_old_name(self):
        """L21: a genuine pre-upgrade full name stays visible and blocks reuse after upgrade."""
        received_head = current_applied_core_head(connection)
        parent, = self.migration.Migration.dependencies
        # Register restoration before descent. A real commit separates each schema
        # step from the two-stage coverage updates made by a normal birth.
        old_apps = migrate_to_target_with_restore(self, parent)
        description = old_apps.get_model("core", "CircleBirthDescription")
        with transaction.atomic():
            fields = unnamed(self.lo, self.actor)
            circle = fields["circle"]
            legacy = description.objects.create(
                circle_id=circle.pk, birth_event_id=fields["birth_event"].pk,
                name="River", purpose=fields["purpose"], enterer_id=self.actor.pk,
                enterer_access_epoch=self.actor.access_epoch, effective_at=fields["effective_at"],
            )
        MigrationExecutor(connection).migrate(received_head)
        with transaction.atomic():
            pair = full_name_and_short_label(owner_id=self.lo.pk, cut=database_now(), circle=circle)
        self.assertEqual(pair, ("River", "River"), "The old full name must fill both display positions.")
        self.assertIsNone(models.CircleBirthDescription.objects.get(pk=legacy.pk, circle=circle).short_label,
                          "An upgrade must never invent a confirmation.")
        with self.assertRaises(BirthRefused, msg="The old full name must block reuse.") as refusal:
            circles.form(**request(self.lo, self.actor, "RIVER"))
        self.assertEqual(refusal.exception.code, "R53", "Only the legacy-name clash proves the claim.")

    def test_direct_owner(self):
        """L22: a direct caller cannot supply the organisation used by the unique index."""
        with transaction.atomic():
            fields = unnamed(self.lo, self.actor)
            with self.assertRaises(IntegrityError, msg="Storage must derive the owner itself.") as denied:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute("""
                        INSERT INTO public.core_circlebirthdescription
                          (circle_id,birth_event_id,name,purpose,enterer_id,enterer_access_epoch,
                           effective_at,short_label,label_organisation_id)
                        VALUES (%s,%s,'River team',%s,%s,%s,%s,'River',%s)
                    """, [fields["circle"].pk, fields["birth_event"].pk, fields["purpose"],
                          self.actor.pk, self.actor.access_epoch, fields["effective_at"], self.lo.pk])
            self.assertEqual(diagnosis(denied.exception), ("23514", "U4_LABEL_BIRTH"),
                             "Even the right owner must be derived from the anchor.")

    def test_no_rewrite(self):
        """L23: the original immutable description guard protects the recorded short label."""
        circle = circles.form(**request(self.lo, self.actor))
        with self.assertRaises(DatabaseError, msg="The original description must reject a rewrite."):
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("UPDATE public.core_circlebirthdescription SET short_label='Other' WHERE circle_id=%s",
                            [circle.pk])
        self.assertEqual(models.CircleBirthDescription.objects.get(circle=circle).short_label, "River",
                         "The first short label must survive attempted direct amendment.")


    test_old_name.ISOLATION_FULL_CAPTURE = True
    test_reverse_refuses.ISOLATION_FULL_CAPTURE = True

    def test_database_clash_rechecked(self):
        """L25: the exact database clash is reported only after rollback and fresh admission."""
        circles.form(**request(self.lo, self.actor, "Finance", "Finance Committee"))
        before = counts()
        seen = []

        def miss_once(execute, sql, params, many, context):
            if "SELECT anchor_id FROM public.u4_label_holders" in str(sql):
                seen.append("lookup")
                if seen.count("lookup") == 1:
                    # Miss just the command lookup. The real description trigger still sees Finance.
                    return execute(sql, [params[0], "NotTaken"], many, context)
            if "public.s015_lock_organisms(" in str(sql):
                seen.append("lock")
            if str(sql).startswith('INSERT INTO "core_circlebirthdescription"'):
                seen.append("insert")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(miss_once):
            with self.assertRaises(BirthRefused, msg="A physical clash needs a safe response.") as denied:
                circles.form(**request(self.lo, self.actor, "Finance", "Finance Grants"))
        self.assertIn("insert", seen, "The first attempt must reach the actual trigger.")
        tail = seen[seen.index("insert") + 1:]
        self.assertEqual(tail[:2], ["lock", "lookup"], "Reacquire the owner before resolving the clash.")
        self.assertEqual((denied.exception.code, denied.exception.suggestion), ("R53", "Finance-Grants"),
                         "Return only the newly admitted correction.")
        self.assertEqual(counts(), before, "The losing birth must have rolled back before correction.")


class RootLabelGuard(TransactionTestCase):
    def test_wrong_inventory(self):
        """L24: the root receipt cannot certify an inventory carrying a substituted short label."""
        from src.intevia.services import root_circles, root_genesis
        from tests import root_genesis_support
        from uuid import uuid4, uuid5

        lo = root_genesis.execute(root_genesis_support.command())
        actor = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        root_genesis_support.prepare_root_beta(lo, actor)
        before = counts()
        # Attack the insert guard directly. Never open the held inventory route.
        # These are deliberately invalid receipt inputs, confined to rollback.
        labels = dict(root_circles.SHORT_LABELS)
        labels.update({"INTEVIA Operations": "Operations", "INTEVIA Finance": "Finance",
                       "INTEVIA Marketing and Communications": "Outreach"})
        key = uuid4()
        records = []
        with self.assertRaises(IntegrityError, msg="A substituted inventory must fail.") as denied:
            with transaction.atomic():
                for name, purpose in root_circles.INVENTORY:
                    circle = circles.form(
                        credential=actor.credential, organism_uuid=lo.organism_id,
                        circle_uuid=uuid5(lo.organism_id, "R:initial:" + name), kind="GENERIC",
                        name=name, short_label=labels[name], purpose=purpose, request_uuid=uuid5(key, name),
                    )
                    records.append(dict(name=name, circle_uuid=str(circle.circle_uuid)))
                models.RootCircleBatch.objects.create(
                    batch_uuid=key, living_organism=lo, enterer=actor,
                    circles=records, effective_at=database_now(),
                )
                transaction.set_rollback(True)  # Even a broken guard must leave no batch.
        self.assertEqual(len(records), 10, "Only the receipt insert may be the point of refusal.")
        self.assertEqual(diagnosis(denied.exception), ("23514", "U4_LABEL_INVENTORY"),
                         "The root receipt must reject a legal but incorrect short label.")
        self.assertEqual(counts(), before, "The whole inventory must roll back.")
        self.assertFalse(models.RootCircleBatch.objects.filter(living_organism=lo).exists(),
                         "No receipt may survive the refused batch.")
