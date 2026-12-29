"""Direction 501 — one founding, short real-record checks, no reverse migrations."""
from importlib import import_module
from uuid import uuid4
from django.db import connection, transaction
from django.test import SimpleTestCase, TransactionTestCase
from core import models, privacy_office as office, support, removal
from src.intevia.services import root_genesis
from tests import root_genesis_support
from tests.test_law_acts import add_member


class PrivacyOfficeWordsTests(SimpleTestCase):
    def test_bad_page_refuses_without_database(self):
        """No database: an invalid command is rejected at parsing."""
        from types import SimpleNamespace
        actor = SimpleNamespace(pk=1, access_epoch=1)
        with self.assertRaisesMessage(support.Refused, office.CHANGED):
            office.command(actor, "ACCEPT", key="not-a-key", holder=1, head=2)

    def test_migration_is_forward_only_and_scope_explicit(self):
        """No database: inspect the one forward migration and checked root role."""
        m = import_module("core.migrations.0344_privacy_coordinator_office")
        self.assertEqual(m.Migration.dependencies, [("core", "0341_chair_appointment_vote")])
        self.assertFalse(m.Migration.operations[0].reversible)
        self.assertIn("d.code='INTEVIA_PRIVACY_COORDINATOR'", m.SQL)
        self.assertIn("lo.platform_root", m.SQL)
        from django.db.migrations.loader import MigrationLoader
        graph = MigrationLoader(None)
        consent = import_module("core.migrations.0345_privacy_appointment_consent")
        self.assertEqual(consent.Migration.dependencies, [("core", "0344_privacy_coordinator_office")])
        self.assertFalse(consent.Migration.operations[0].reversible)
        leaf, = graph.graph.leaf_nodes("core")
        plan = graph.graph.forwards_plan(leaf)
        chain = [("core", name) for name in ("0345_privacy_appointment_consent",
                 "0346_board_outside", "0347_board_meeting_only")]
        self.assertEqual([node for node in plan if node in chain], chain)


class PrivacyOfficeRecordsTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.root = root_genesis.execute(root_genesis_support.command())
        self.founder = models.RootGenesis.objects.get(organism_uuid=self.root.organism_id).founder
        self.nominee = add_member(self.root)
        self.member = models.OrganismMembership.objects.get(living_organism=self.root, identity=self.nominee)

    def press(self, actor, operation, nominee=None, key=None, snapshot=None):
        seen = snapshot or office.snapshot()
        return office.command(actor, operation, key=key or uuid4(), holder=seen["holder"], head=seen["head"],
                              revision=seen["revision"], proposal=seen["proposal"], nominee=nominee)

    def holder(self, person):
        self.assertEqual(support.privacy_coordinators(), [person.pk])

    def test_accept_decline_stale_replay_and_resign(self):
        """One root fixture, seven short database presses; no extra founding or browser."""
        self.holder(self.founder)
        stale, key = office.snapshot(), uuid4()
        self.press(self.founder, "PROPOSE", self.member.pk, key, stale)
        self.assertEqual(self.press(self.founder, "PROPOSE", self.member.pk, key, stale), "RECORDED")
        self.holder(self.founder)
        with self.assertRaisesMessage(support.Refused, office.CHANGED):
            self.press(self.nominee, "ACCEPT", snapshot=stale)
        self.press(self.nominee, "DECLINE")
        self.holder(self.founder)
        self.press(self.founder, "PROPOSE", self.member.pk)
        with self.assertRaisesMessage(support.Refused, office.AUTHORITY):
            self.press(self.founder, "ACCEPT")
        self.press(self.nominee, "ACCEPT")
        self.holder(self.nominee)
        self.press(self.nominee, "RESIGN")
        self.holder(self.founder)
        with connection.cursor() as c:
            c.execute("SELECT operation FROM public.core_privacyofficeact ORDER BY ordinal")
            self.assertEqual([row[0] for row in c.fetchall()], ["PROPOSE","DECLINE","PROPOSE","ACCEPT","RESIGN"])
        self.assertEqual(list(models.OfficeAppointmentConsent.objects.filter(
            assignment__role_definition__code=support.PRIVACY_OFFICE).order_by("pk").values_list("action","actor_id")),
            [("DECLINE",self.nominee.pk),("CONSENT",self.nominee.pk)])
        self.assertEqual(models.ContextualRoleAssignmentStateEvent.objects.filter(
            assignment__role_definition__code=support.PRIVACY_OFFICE, action="END").count(), 2)

    def test_take_back_and_open_requests_follow_holder(self):
        """One root and one request, no email dispatch: prove the dynamic authority and takeover."""
        asker = add_member(self.root)
        req = support.ask_removal(asker, key=uuid4())
        self.press(self.founder, "PROPOSE", self.member.pk)
        self.press(self.nominee, "ACCEPT")
        self.holder(self.nominee)
        with self.assertRaisesMessage(support.Refused, "Only the INTEVIA Privacy Coordinator"):
            removal.not_them(self.founder, req)
        self.press(self.founder, "TAKE_BACK")
        self.holder(self.founder)
        removal.not_them(self.founder, req)
        req.refresh_from_db()
        self.assertEqual(req.status, "CLOSED")

    def test_conflict_before_and_after_nomination(self):
        """One root and one request; no waiting period or background process."""
        self.press(self.founder, "PROPOSE", self.member.pk)
        req = support.ask_removal(self.nominee, key=uuid4())
        with self.assertRaisesMessage(support.Refused, office.CONFLICT):
            self.press(self.nominee, "ACCEPT")
        self.holder(self.founder)
        self.press(self.nominee, "DECLINE")
        self.press(self.founder, "PROPOSE", self.member.pk)
        with self.assertRaisesMessage(support.Refused, office.CONFLICT):
            self.press(self.nominee, "ACCEPT")
        removal.withdraw(self.nominee, req)
        self.press(self.nominee, "ACCEPT")
        self.holder(self.nominee)
        own = support.ask_removal(self.nominee, key=uuid4())
        with self.assertRaisesMessage(support.Refused, office.OWN_REQUEST):
            removal.not_them(self.nominee, own)
        removal.withdraw(self.nominee, own)  # The requester still has their own requester's authority.


    def test_account_loss_and_fallback_rollback_together(self):
        """One root and one identity update in a savepoint, then the same update committed."""
        self.press(self.founder, "PROPOSE", self.member.pk)
        self.press(self.nominee, "ACCEPT")
        def close():
            models.Identity.objects.filter(pk=self.nominee.pk).update(
                access_state=models.Identity.AccessState.DEACTIVATED, access_epoch=self.nominee.access_epoch+1,
                deactivated_at=support._now())
        with transaction.atomic():
            close()
            self.holder(self.founder)
            transaction.set_rollback(True)
        self.holder(self.nominee)
        close()
        self.holder(self.founder)
        with connection.cursor() as c:
            c.execute("SELECT operation FROM public.core_privacyofficeact ORDER BY ordinal DESC LIMIT 1")
            self.assertEqual(c.fetchone()[0], "ACCOUNT_CLOSE")

    def test_vacant_founder_does_not_invent_a_replacement(self):
        """One root; two short deactivations and a refused resignation, no clock waiting."""
        from django.db import DatabaseError
        self.press(self.founder, "PROPOSE", self.member.pk)
        self.press(self.nominee, "ACCEPT")
        models.Identity.objects.filter(pk=self.founder.pk).update(
            access_state=models.Identity.AccessState.DEACTIVATED,access_epoch=self.founder.access_epoch+1,
            deactivated_at=support._now())
        self.holder(self.nominee)
        with self.assertRaisesMessage(support.Refused, office.NO_FOUNDER):
            self.press(self.nominee, "RESIGN")
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                models.Identity.objects.filter(pk=self.nominee.pk).update(
                    access_state=models.Identity.AccessState.DEACTIVATED,access_epoch=self.nominee.access_epoch+1,
                    deactivated_at=support._now())
        self.holder(self.nominee)
