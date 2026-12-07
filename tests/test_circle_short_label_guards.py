"""Exercise migration 0144 at real opening, storage, upgrade and reversal boundaries."""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4, uuid5

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles, member_navigation, root_circles, root_genesis
from tests import root_genesis_support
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
    def root(self):
        lo = root_genesis.execute(root_genesis_support.command())
        actor = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        root_genesis_support.prepare_root_beta(lo, actor)
        return lo, actor

    def inventory(self, lo, actor, key, fault=None):
        records = []
        with circles.command_context("default", actor.credential, lo.organism_id,
                                     require_member=True) as (owner, founder, cut):
            root_circles._founder("default", owner, founder, cut)
            for slot, (name, purpose) in enumerate(root_circles.INVENTORY, 1):
                args = dict(credential=actor.credential, organism_uuid=lo.organism_id,
                            circle_uuid=uuid5(lo.organism_id, "R:initial:" + name),
                            purpose=purpose, request_uuid=uuid5(key, name))
                if slot == fault:
                    # Simulate a caller past the service reservation. Use the real
                    # generic birth, office and activation, even at slots 5 and 7.
                    label = {5: "Operations", 7: "Finance", 10: "Outreach"}[slot]
                    with patch.object(circles, "_root_reservation", return_value=None):
                        circle = circles.form(**args, kind="GENERIC", name=name, short_label=label)
                elif slot in (5, 7):
                    if fault == "purpose" and slot == 5:
                        args["purpose"] = "An unrelated purpose."
                    circle = circles._form_locked(
                        "default", founder.credential, owner, founder, database_now(), args["circle_uuid"],
                        {5: "OPERATIONS", 7: "FINANCE"}[slot], args["purpose"], args["request_uuid"],
                        None, None, False, root_batch=key,
                    )
                else:
                    circle = circles._root_ordinary("default", owner, founder, key, name)
                records.append(dict(name=name, circle_uuid=str(circle.circle_uuid)))
        if fault == "order":
            records[4], records[6] = records[6], records[4]
        if fault == "shape":
            records[0]["extra"] = True
        return records

    def insert(self, lo, actor, key, records):
        return models.RootCircleBatch.objects.create(
            batch_uuid=key, living_organism=lo, enterer=actor,
            circles=records, effective_at=database_now(),
        )

    def rejected(self, fault, reason, isolate=None):
        lo, actor = self.root()
        before, key, records = counts(), uuid4(), []
        with self.assertRaises(IntegrityError, msg="The receipt must refuse the substitution.") as denied:
            with transaction.atomic():
                records = self.inventory(lo, actor, key, fault)
                if isolate:
                    # Neutralise only the other call after all ten births.
                    # The root input still supplies the genuine database stamp.
                    migration = import_module("core.migrations.0146_special_circle_opening")
                    clock = import_module("core.migrations._clock_conversion")
                    other = ("public.u4_circle_label_input()" if isolate == "root"
                             else "public.r_root_circle_batch_input()")
                    with connection.cursor() as cur:
                        cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [other])
                        body, = cur.fetchone()
                        self.assertEqual(body.count(migration.CERTIFY), 1, "Identify the other receipt call.")
                        clock.swap(cur, other, body, body.replace(migration.CERTIFY, " RETURN NEW;"))
                self.insert(lo, actor, key, records)
                transaction.set_rollback(True)  # Never count a later deferred failure as this refusal.
        self.assertEqual(len(records), 10, "Reach the receipt with ten completed openings.")
        self.assertEqual(diagnosis(denied.exception), ("23514", reason), "Require the particular receipt refusal.")
        self.assertEqual(counts(), before, "Roll back the entire inventory.")
        self.assertFalse(models.RootCircleBatch.objects.filter(living_organism=lo).exists(),
                         "A refused receipt cannot survive.")

    def test_wrong_inventory(self):
        """L24: refuse a legal but incorrect Marketing label with both special Circles in place."""
        self.rejected(10, "U4_LABEL_INVENTORY")

    def test_operations_substitute(self):
        """H01: the root input alone rejects a generic Operations with genuine Finance."""
        self.rejected(5, "R_ROOT_CIRCLE_BATCH_INCOMPLETE", "root")

    test_operations_substitute.ISOLATION_FULL_CAPTURE = True

    def test_finance_substitute(self):
        """H02: the label input alone rejects a generic Finance with genuine Operations."""
        self.rejected(7, "R_ROOT_CIRCLE_BATCH_INCOMPLETE", "label")

    test_finance_substitute.ISOLATION_FULL_CAPTURE = True

    def test_mixed_inventory(self):
        """H03: the ordered eight descriptions and two special chains can commit as one receipt."""
        lo, actor = self.root()
        key = uuid4()
        with transaction.atomic():
            records = self.inventory(lo, actor, key)
            batch = self.insert(lo, actor, key, records)
            with connection.cursor() as cur:
                cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        batch.refresh_from_db()
        expected = [dict(name=name, circle_uuid=str(uuid5(lo.organism_id, "R:initial:" + name)))
                    for name, _ in root_circles.INVENTORY]
        self.assertEqual(batch.circles, expected, "The stored order and exact keys must agree.")
        self.assertEqual(dict(models.CircleBirthDescription.objects.filter(
            circle__parent_organism=lo).values_list("name", "short_label")), root_circles.SHORT_LABELS,
            "Only the eight ordinary Circles have descriptions.")
        for slot, kind in ((5, "OPERATIONS"), (7, "FINANCE")):
            item = expected[slot - 1]
            special = models.Circle.objects.get(parent_organism=lo, circle_uuid=item["circle_uuid"], kind=kind)
            self.assertEqual(list(models.CircleStateEvent.objects.filter(circle=special).order_by(
                "sequence").values_list("action", flat=True)), ["CREATE_DORMANT", "ACTIVATE"],
                "Each fixed Circle must have its actual opening and activation.")

    def test_receipt_order(self):
        """H04: exchanging the two valid special entries invalidates the receipt."""
        self.rejected("order", "R_ROOT_CIRCLE_BATCH_INVENTORY")

    def test_receipt_shape(self):
        """H05: no extra field belongs in an inventory entry."""
        self.rejected("shape", "R_ROOT_CIRCLE_BATCH_INVENTORY")

    def test_slot_purpose(self):
        """H06: a real special opening with the wrong purpose cannot fill its reserved slot."""
        self.rejected("purpose", "R_ROOT_CIRCLE_BATCH_INCOMPLETE")

    def test_reserved_ordinary(self):
        """H07: the ordinary command keeps the root inventory names, labels and keys free."""
        lo, actor = self.root()
        before = counts()
        for name, label, code in (("intevia operations", "Team", "R46"), ("River team", "fINANCE", "R45"),
                                  ("INTEVIA Library", "Library", "R49"), ("Another team", "Team", "R63")):
            args = request(lo, actor, label, name)
            if code == "R63":
                args["circle_uuid"] = uuid5(lo.organism_id, "R:initial:INTEVIA Education")
            with self.subTest(code=code), self.assertRaises(BirthRefused, msg="Keep this slot free.") as refusal:
                circles.form(**args)
            self.assertEqual(refusal.exception.code, code, "Explain precisely what is reserved.")
        self.assertEqual(counts(), before, "Do not leave an anchor for the refused name.")

    def test_unreceipted_name(self):
        """H08: storage blocks a reserved generic name even if the service check is removed."""
        lo, actor = self.root()
        before = counts()
        with self.assertRaises(IntegrityError, msg="Require a receipt at commit.") as denied:
            with transaction.atomic():
                with patch.object(circles, "_root_reservation", return_value=None):
                    args = request(lo, actor, "Team", "INTEVIA Operations")
                    args["circle_uuid"] = uuid5(lo.organism_id, "R:initial:INTEVIA Operations")
                    circles.form(**args)
        self.assertEqual(diagnosis(denied.exception), ("23514", "U4H_ROOT_RESERVATION"),
                         "The deferred receipt boundary must be the reason.")
        self.assertEqual(counts(), before, "The unreceipted name must roll back.")

    def check_heading(self, lo, actor, kind, expected):
        from django.urls import reverse
        from tests.test_uc1_office_page import signed_in

        special = models.Circle.objects.get(parent_organism=lo, kind=kind)
        page = member_navigation.member_navigation(
            credential=actor.credential, organism_uuid=lo.organism_id,
            circle_uuid=special.circle_uuid, include_offices=False)
        selected = page["selected_circle"]
        directory = next(row for row in page["circles"] if row["circle_uuid"] == special.circle_uuid)
        self.assertEqual((selected["short_label"], directory["short_label"], directory["full_name"]),
                         (kind.title(),) * 3, "The prefix is never part of the directory or short label.")
        response = signed_in(actor).get(reverse("circle_page", args=[lo.organism_id, special.circle_uuid]))
        self.assertContains(response, f'<h1 class="record-heading page-title">{expected}</h1>',
                            count=1, msg_prefix="The visible heading must follow the admitted owner.")

        self.assertContains(response, f"<title>{expected} | INTEVIA</title>", count=1, html=True,
                            msg_prefix="The browser tab must use the same heading.")

    def test_root_heading(self):
        """H09: the qualified root prefixes only the two special page headings."""
        lo, actor = self.root()
        key = uuid4()
        with transaction.atomic():
            self.insert(lo, actor, key, self.inventory(lo, actor, key))
        for kind in ("FINANCE", "OPERATIONS"):
            self.check_heading(lo, actor, kind, "INTEVIA " + kind.title())

    def test_other_heading(self):
        """H10: another organisation keeps its fixed headings and short labels."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        for kind in ("FINANCE", "OPERATIONS"):
            circles.form(credential=actor.credential, organism_uuid=lo.organism_id, kind=kind,
                         circle_uuid=uuid4(), request_uuid=uuid4(), purpose="Support our members.")
            self.check_heading(lo, actor, kind, kind.title())

    def test_inventory_keys(self):
        """H11: storage derives the same inventory keys as Python for all ten slots."""
        root, key = uuid4(), uuid4()
        with connection.cursor() as cur:
            for name, _ in root_circles.INVENTORY:
                for namespace, text in ((root, "R:initial:" + name), (key, name),
                                        (uuid5(key, name), "first-circle-coordinator")):
                    cur.execute("SELECT public.u4h_key(%s,%s)", [namespace, text])
                    self.assertEqual(cur.fetchone()[0], uuid5(namespace, text),
                                     "The database and the command must calculate the same UUID.")

    def test_narrowed_trigger(self):
        """H12: preflight stops when only the firing condition of the active-edge trigger has changed."""
        migration = import_module("core.migrations.0146_special_circle_opening")
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("DROP TRIGGER zz_circle_qualified_activation ON public.core_circlestateevent")
            cur.execute("""CREATE TRIGGER zz_circle_qualified_activation BEFORE INSERT
                           ON public.core_circlestateevent FOR EACH ROW WHEN (NEW.action='ACTIVATE')
                           EXECUTE FUNCTION public.circle_guard_active_event()""")
            with self.assertRaisesMessage(RuntimeError, "active-edge trigger"):
                migration._preflight(SimpleNamespace(connection=connection), True)
            transaction.set_rollback(True)

    test_narrowed_trigger.ISOLATION_FULL_CAPTURE = True

    def test_reserved_after_flush(self):
        """H13: an unrelated anchor cannot take a reserved name after its opening checks have fired."""
        lo, actor = self.root()
        before = counts()
        reached = False
        with self.assertRaises(IntegrityError, msg="The late description must still prove the slot.") as denied:
            with transaction.atomic(), connection.cursor() as cur:
                fields = unnamed(lo, actor)
                cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
                reached = True
                models.CircleBirthDescription.objects.create(
                    **fields, name="INTEVIA Finance", short_label="Team")
                transaction.set_rollback(True)
        self.assertTrue(reached, "The unnamed opening must first satisfy all its own checks.")
        self.assertEqual(diagnosis(denied.exception), ("23514", "U4H_ROOT_DESCRIPTION"),
                         "Catch this substitution at description insertion.")
        self.assertEqual(counts(), before, "The unrelated anchor must roll back.")

    def test_bare_reservation(self):
        """H14: a bare reserved name stays reserved with or without a separate short label."""
        lo, actor = self.root()
        before = counts()
        for name, label, code in (("Finance", None, "R49"), ("Finance", "Team", "R46"),
                                  ("Legal and Compliance", "Team", "R46")):
            with self.subTest(name=name, label=label):
                with self.assertRaises(BirthRefused, msg="Reserve the name before label validation.") as failure:
                    circles.form(**request(lo, actor, label, name))
                self.assertEqual(failure.exception.code, code, "Tell the founder which fields are held.")
        self.assertEqual(counts(), before, "A reserved name must leave no Circle.")

    def test_earlier_openings(self):
        """H15: a fresh receipt cannot certify even the same ten births from a previous transaction."""
        lo, actor = self.root()
        key = uuid4()
        receipt = root_circles.birth_inventory(credential=actor.credential, organism_uuid=lo.organism_id,
                                               request_uuid=key)
        with self.assertRaises(IntegrityError, msg="Reject the old origins before uniqueness.") as denied:
            # Reach the BEFORE trigger without model uniqueness validation.
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("""
                    INSERT INTO public.core_rootcirclebatch
                        (batch_uuid, living_organism_id, enterer_id, circles, effective_at)
                    SELECT batch_uuid, living_organism_id, enterer_id, circles, %s
                    FROM public.core_rootcirclebatch WHERE id = %s
                """, [database_now(), receipt.pk])
        self.assertEqual(diagnosis(denied.exception), ("23514", "R_ROOT_CIRCLE_BATCH_INCOMPLETE"),
                         "A duplicate key failure cannot stand in for checking the birth transaction.")
        self.assertEqual(models.RootCircleBatch.objects.get(living_organism=lo).pk, receipt.pk,
                         "The original receipt must remain readable.")

    def denied_slot(self, lo, actor, name):
        with patch.object(circles, "_form_locked", wraps=circles._form_locked) as form:
            with self.assertRaises(circles.CircleAccessRefused, msg="The slot helper itself must refuse.") as failure:
                circles._root_ordinary("default", lo, actor, uuid4(), name)
            self.assertEqual(str(failure.exception), circles._UNAVAILABLE, "Use the quiet refusal.")
            self.assertFalse(form.called, "A refusal further inside formation does not prove this boundary.")

    def test_slot_outside_command(self):
        """H16: a reserved ordinary slot needs an existing transaction."""
        lo, actor = self.root()
        self.denied_slot(lo, actor, "INTEVIA Library")

    def test_slot_outside_eight(self):
        """H17: the ordinary slot helper cannot take Finance."""
        lo, actor = self.root()
        with transaction.atomic():
            self.denied_slot(lo, actor, "INTEVIA Finance")

    def test_slot_non_founder(self):
        """H18: an admitted member cannot open an ordinary root slot in the founder's place."""
        from tests.test_law_acts import add_member

        lo, _ = self.root()
        member = add_member(lo)
        with transaction.atomic():
            self.denied_slot(lo, member, "INTEVIA Library")

    def storage_boundary(self, lo, actor, args, reason, bypass_description=False):
        before = counts()
        with self.assertRaises(IntegrityError, msg="Refuse the unreceipted anchor in storage.") as denied:
            with transaction.atomic(), connection.cursor() as cur:
                if bypass_description:
                    clock = import_module("core.migrations._clock_conversion")
                    sig = "public.u4_circle_label_input()"
                    cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [sig])
                    body, = cur.fetchone()
                    anchor = "WHERE anchor.id=NEW.circle_id AND org.platform_root"
                    self.assertEqual(body.count(anchor), 1, "Isolate only the early reservation.")
                    clock.swap(cur, sig, body, body.replace(anchor, anchor + " AND FALSE"))
                with patch.object(circles, "_root_reservation", return_value=None):
                    circles.form(**args)
                cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
                transaction.set_rollback(True)
        self.assertEqual(diagnosis(denied.exception), ("23514", reason), "Reach the named storage rule.")
        self.assertEqual(counts(), before, "Roll back the complete attempt.")

    def test_label_only_storage(self):
        """H19: the held short label alone reserves a slot at insertion and at the deferred check."""
        lo, actor = self.root()
        for late, reason in ((False, "U4H_ROOT_DESCRIPTION"), (True, "U4H_ROOT_RESERVATION")):
            self.storage_boundary(lo, actor, request(lo, actor, "Finance", "River team"), reason, late)

    test_label_only_storage.ISOLATION_FULL_CAPTURE = True

    def test_key_only_storage(self):
        """H20: an unnamed ordinary Circle cannot occupy a reserved root key."""
        lo, actor = self.root()
        args = request(lo, actor, None, None)
        args["circle_uuid"] = uuid5(lo.organism_id, "R:initial:INTEVIA Finance")
        self.storage_boundary(lo, actor, args, "U4H_ROOT_RESERVATION")

    def test_unqualified_heading(self):
        """H21: the platform flag alone cannot give an admitted Finance page the root prefix."""
        from src.intevia.services._record_names import circle_heading

        lo, actor = self.root()
        root_circles.birth_inventory(credential=actor.credential, organism_uuid=lo.organism_id, request_uuid=uuid4())
        special = models.Circle.objects.get(parent_organism=lo, kind="FINANCE")
        self.check_heading(lo, actor, "FINANCE", "INTEVIA Finance")
        clock = import_module("core.migrations._clock_conversion")
        sig = "public.r_circle_root_qualified(bigint,timestamptz,timestamptz)"
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [sig])
            clock.swap(cur, sig, cur.fetchone()[0], " SELECT false")
            self.assertTrue(lo.platform_root, "Keep the platform flag set.")
            self.assertEqual(circle_heading(owner_id=lo.pk, cut=database_now(), circle=special,
                                            full_name="Finance", alias="default"), "Finance",
                             "A failed qualification must leave the heading plain.")
            transaction.set_rollback(True)

    test_unqualified_heading.ISOLATION_FULL_CAPTURE = True

    def test_fixed_key_vectors(self):
        """H22: the database reproduces fixed UUIDv5 answers for both padding lengths."""
        dns = "6ba7b810-9dad-11d1-80b4-00c04fd430c8"
        with connection.cursor() as cur:
            for value, answer in (
                ("www.widgets.com", "21f7f8de-8051-5b89-8680-0195ef798b6a"),
                ("R:initial:INTEVIA Marketing and Communications", "080965ce-3385-56b6-bcb7-52611665f2e7"),
            ):
                cur.execute("SELECT public.u4h_key(%s::uuid,%s)::text", [dns, value])
                self.assertEqual(cur.fetchone(), (answer,), "The stored key must match the fixed answer.")

    def test_foreign_activation(self):
        """H23: an authorised officer cannot distinguish a foreign activation target from a missing one."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        other, holder = ordinary_birth(offering_choice="FREE")
        foreign = circles.form(**request(other, holder))
        before = counts()
        select, resolved = circles.target_circle, []

        def observe(*values):
            result = select(*values)
            resolved.append(result.pk)
            return result

        for target in (foreign.circle_uuid, uuid4()):
            with patch.object(circles, "target_circle", side_effect=observe), self.assertRaises(
                circles.CircleAccessRefused, msg="Require the selected owner."
            ) as failure:
                circles.activate(credential=actor.credential, organism_uuid=lo.organism_id,
                                 circle_uuid=target, request_uuid=uuid4())
            self.assertEqual((failure.exception.code, str(failure.exception)),
                             ("CIRCLE_UNAVAILABLE", circles._UNAVAILABLE), "Do not reveal the other owner.")
        self.assertEqual(resolved, [], "Never return a foreign target to the activation handler.")
        self.assertEqual(counts(), before, "A wrong target must cause no writes.")

    def test_malformed_owner(self):
        """H24: a malformed owner at special formation gets the common Circle refusal."""
        _, actor = ordinary_birth(offering_choice="FREE")
        for owner in ("broken", None):
            with self.assertRaises(circles.CircleAccessRefused, msg="Do not disclose the owner.") as failure:
                circles.form(credential=actor.credential, organism_uuid=owner, circle_uuid=uuid4(),
                             request_uuid=uuid4(), kind="FINANCE", purpose="Look after accounts.")
            self.assertEqual((failure.exception.code, str(failure.exception)),
                             ("CIRCLE_UNAVAILABLE", circles._UNAVAILABLE), "Use one answer for an unusable owner.")

    def test_bare_storage(self):
        """H25: storage protects the bare name even with an unrelated short label and key."""
        lo, actor = self.root()
        for late, reason in ((False, "U4H_ROOT_DESCRIPTION"), (True, "U4H_ROOT_RESERVATION")):
            self.storage_boundary(lo, actor, request(lo, actor, "Team", "Finance"), reason, late)

    test_bare_storage.ISOLATION_FULL_CAPTURE = True

    def test_full_label(self):
        """H26: a held label matching a full slot name takes the reservation refusal."""
        self.reserved_form("INTEVIA Finance", "River team", "R45")

    def test_long_bare_label(self):
        """H27: a held label matching a bare multi-part slot name is reserved."""
        self.reserved_form("Legal and Compliance", "River team", "R45")

    def test_name_held_as_label(self):
        """H28: the name used as its own label must report both reserved fields."""
        self.reserved_form(None, "INTEVIA People", "R49")

    def reserved_form(self, label, name, code):
        lo, actor = self.root()
        before = counts()
        with self.assertRaises(BirthRefused, msg="Check the reservation before label shape.") as denied:
            circles.form(**request(lo, actor, label, name))
        self.assertEqual(denied.exception.code, code, "Name the held field or fields.")
        self.assertEqual(counts(), before, "The reservation must leave no Circle.")

    def hold(self, side, marker=False):
        lo, actor = self.root()
        before, key, records = counts(), uuid4(), []
        migration = import_module("core.migrations.0146_special_circle_opening")
        clock = import_module("core.migrations._clock_conversion")
        other = ("public.u4_circle_label_input()" if side == "root"
                 else "public.r_root_circle_batch_input()")
        with self.assertRaises(IntegrityError, msg="The remaining receipt guard must enforce the hold.") as denied:
            with transaction.atomic(), connection.cursor() as cur:
                records = self.inventory(lo, actor, key)
                cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [other])
                body, = cur.fetchone()
                self.assertEqual(body.count(migration.CERTIFY), 1, "Isolate the other receipt call.")
                clock.swap(cur, other, body, body.replace(migration.CERTIFY, " RETURN NEW;"))
                source = migration.BATCH_BODY
                # Change the input to the installed condition, never the database or its clock.
                needle, value = (("public.intevia_test_clock_offset_us", "public.u4_missing_counter")
                                 if marker else ("current_database()", "'outside_family'::name"))
                self.assertEqual(source.count(needle), 1, "Change one hold input only.")
                clock.swap(cur, migration.BATCH_SIG, source, source.replace(needle, value))
                self.insert(lo, actor, key, records)
                transaction.set_rollback(True)
        self.assertEqual(len(records), 10, "Complete the slots before testing the hold.")
        self.assertEqual(diagnosis(denied.exception), ("23514", "U4I_REHEARSAL_ONLY"),
                         "The hold itself must stop the receipt.")
        self.assertEqual(counts(), before, "No rehearsal data may survive.")

    def test_root_input_hold(self):
        """I10: the root receipt trigger independently rejects an outside database."""
        self.hold("root")

    test_root_input_hold.ISOLATION_FULL_CAPTURE = True

    def test_label_input_hold(self):
        """I11: the label receipt trigger independently rejects an outside database."""
        self.hold("label")

    test_label_input_hold.ISOLATION_FULL_CAPTURE = True

    def test_missing_test_marker(self):
        """I12: a matching database name alone cannot permit a new receipt."""
        self.hold("root", marker=True)

    test_missing_test_marker.ISOLATION_FULL_CAPTURE = True
