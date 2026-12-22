"""Witness the shared Library archive decision across releases, classes and enrolments."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from core import models
from django.db import IntegrityError, transaction
from django.test import TransactionTestCase
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services import education_taking_dates as dates
from src.intevia.services.education_circle_authority import CourseRefused, Scope
from src.intevia.services.education_releases import Reading, revise_collection
from tests import s015_0021_support as support
from tests import test_cq_clarity as clarity
from tests import test_education_delivery_data as delivery
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.test_education_document_archive import DocumentArchiveFixture, _CLASS


class DocumentArchiveTests(DocumentArchiveFixture, TransactionTestCase):
    def test_ended_class(self):
        """U8-ARC-08. An ended class holds neither its shared head nor its superseded release."""
        self.release_with((Reading(self.doc.document_key, "REQUIRED"),))
        with transaction.atomic():
            course = self.schedule("EDUCATOR_LED", ends_at=support.database_now() - timedelta(days=1))
            self.appoint(course)
            root = self.revision_for(course)
            self.put_item(root)
        self.release_with(())
        self.retire()

    def test_enrolled_after_end(self):
        """U8-ARC-09. At the exclusive end the class and its learner both release the document."""
        head = self.assign()
        taking = self.accept(head)
        self.blocked(_CLASS)
        advance_to(head.delivery.ends_at)
        self.assertEqual(dates.sc_taking_state(taking.pk, support.database_now()).status, "ENDED")
        with self.assertRaisesRegex(CourseRefused, r"^This Course has ended\.$"):
            delivery.withdraw(taking)
        with self.refused("sc_date_stale"):
            delivery.direct_withdraw(taking)
        self.assertFalse(models.CourseWithdrawal.objects.filter(taking=taking).exists())
        self.archive_and_review(taking)

    def test_deprecated_draft(self):
        """U8-ARC-10. A deprecated draft reading prevents sealing until it is removed."""
        draft = revise_collection(
            **self.common(self.release.collection.reference), readings=(Reading(self.doc.document_key, "REQUIRED"),)
        )
        self.deprecate_only()
        self.rejected_seal(draft, "A deprecated document cannot enter a new release.")

    def test_deprecated_lists(self):
        """U8-ARC-11. A deprecated edition is unavailable to both class and personal learner lists."""
        good = reads._publish(publishing._args(self.lo, self.actor))
        course, _, root = delivery.DeliveryDataTests.led(self)
        scope = Scope(
            self.actor.credential,
            self.actor.identity_id,
            self.actor.access_epoch,
            self.lo.organism_id,
            self.owner.circle_uuid,
        )
        # 0163 still sees the published row. The 0164 locking read must
        # wait for deprecation and reject the new assignment after it wins.
        def assign_while_published():
            with transaction.atomic():
                self.put_item(self.revision_for(course, predecessor=root, size=1))

        _, waiting = clarity.CQClarityTests.contended_commands(
            self, self.deprecate_only, assign_while_published
        )
        with self.assertRaises(IntegrityError, msg="A competing deprecation escaped the lock.") as refused:
            waiting.result()
        cause = refused.exception.__cause__
        self.assertEqual(
            (cause.sqlstate, cause.diag.constraint_name, cause.diag.message_primary),
            ("23514", "education_archived_reading", "A deprecated document cannot enter a new reading list."),
            "The locking check must reject the newly deprecated reading.",
        )
        first = scheduling.TeachingReading(good.document_key, "REQUIRED", 1)
        retired = scheduling.TeachingReading(self.doc.document_key, "REQUIRED", 1)

        def propose(readings):
            return scheduling.revise_delivery_reading(
                scope=scope, delivery=course.pk, request=uuid4(), session=None, previous=root.pk, readings=readings
            )

        with self.assertRaises(CourseRefused, msg="The Educator could assign a deprecated edition.") as error:
            propose((first, retired))
        self.assertEqual(
            str(error.exception), "Reading 2 is unavailable. Check this item.",
            "The Educator must see the unavailable reading's position.",
        )
        with self.refused("sc_i_guard"):
            self.put_item(self.revision_for(course, predecessor=root, size=1))
        accepted = propose((first,))
        self.assertEqual(accepted.predecessor, root.pk, "A valid class assignment must still succeed.")

        listed = revise_collection(**self.common(self.release.collection.reference),
                                   readings=(Reading(good.document_key, "REQUIRED"),))
        menu = delivery.self_menu(self, collection=listed.reference)
        with transaction.atomic():
            snapshot = self.revision_for(menu, personal=True)
            item = models.DeliveryReadingItem(
                revision=snapshot, document_id=self.doc.document_key, position=1, publication_number=1, level="REQUIRED"
            )
            # There is no learner editing command here. Exercise qualification and storage separately.
            act = SimpleNamespace(host=self.lo, actor=self.actor, at=support.database_now())
            with self.assertRaises(CourseRefused, msg="The deprecated learner item qualified.") as error:
                scheduling._check_editions(act, (), (item,))
            self.assertEqual(
                str(error.exception), "Reading 1 is unavailable. Check this item.",
                "Qualification must report the position in the learner's proposed list.",
            )
            with self.refused("sc_i_guard"):
                item.save(force_insert=True)
            valid = models.DeliveryReadingItem(
                revision=snapshot, position=1, document_id=good.document_key, publication_number=1, level="REQUIRED"
            )
            scheduling._check_editions(act, (), (valid,))
            valid.save(force_insert=True)
            transaction.set_rollback(True)
        taking = self.accept(menu)
        actual = models.DeliveryReadingItem.objects.get(revision=taking.reading_revision)
        self.assertEqual((actual.document_id, actual.publication_number), (good.document_key, 1),
                         "The valid learner snapshot must commit.")
