"""Check the last reading decision and the atomicity of a Course booking."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

from django.db import DatabaseError, connection, connections
from django.test import TransactionTestCase

from core import models
from src.intevia.services import education_admission as admission
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope
from src.intevia.services.education_releases import Reading, revise_collection
from tests import test_cq_clarity as clarity
from tests import test_education_date_admission as bookings
from tests import test_education_delivery_data as delivery
from tests.test_education_document_archive import DocumentArchiveFixture


class AdmissionReadingTests(DocumentArchiveFixture, TransactionTestCase):
    book = bookings.AdmissionTests.book
    check = bookings.AdmissionTests.check
    refused_booking = bookings.AdmissionTests.refused_booking
    booking_facts = delivery.DeliveryDataTests.booking_facts
    contend = clarity.CQClarityTests.contended_commands

    def setUp(self):
        super().setUp()
        self.learner = LearnerScope(self.actor.credential, self.actor.identity_id,
                                    self.actor.access_epoch, self.lo.organism_id)

    def offer(self, run, reading):
        return admission.Proposal(self.placement.course.course_id, self.release.reference, run.pk,
                                  self.owner.circle_uuid, reading, admission.CONSENT, uuid4())

    def personal(self):
        saved = revise_collection(**self.common(self.release.collection.reference),
                                  readings=(Reading(self.doc.document_key, "RECOMMENDED"),))
        return self.offer(delivery.self_menu(self, collection=saved.reference), saved.reference)

    def persisted(self):
        def read():
            try:
                return self.booking_facts()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(read).result(timeout=30)

    def retry(self, offered):
        result = self.book(offered)
        row = models.CourseEnrolment.objects.get()
        self.assertEqual((row.pk, row.delivery_id, row.request), (result.taking, offered.delivery, offered.request))
        item = models.DeliveryReadingItem.objects.get(revision=row.reading_revision)
        self.assertEqual((item.document_id, item.publication_number), (self.doc.document_key, 1))
        self.assertEqual(row.reading_revision.personal, row.delivery.delivery_mode == "SELF_DELIVERED")
        if row.reading_revision.personal:
            self.assertEqual(row.reading_revision.source_revision.reference, offered.reading)
        else:
            self.assertEqual(row.reading_revision_id, offered.reading)
        self.assertEqual(models.CourseDateObservation.objects.get(taking=row).endpoint, "START")
        saved = self.booking_facts()
        self.assertEqual(self.book(offered), admission.CoursePage(offered.course))
        self.assertEqual(self.persisted(), saved, "Repeating the booking changed its records.")

    def lose_reading(self, offered, query):
        self.assertEqual(self.check(offered).editions, ((self.doc.document_key, 1),))
        before = self.booking_facts()
        cuts = []
        xid = None

        def hold():
            nonlocal xid
            models.LibraryResource.objects.select_for_update().get(pk=self.resource.pk)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_current_xact_id()::text")
                xid = cursor.fetchone()[0]

        # An active reading cannot legally be deprecated. Project only loss of
        # visibility at the holder's commit. An early query still sees the edition.
        def visible(execute, sql, params, many, context):
            if sql == query:
                cuts.append(sql)
                sql = (f"SELECT * FROM ({sql}) editions "
                       "WHERE NOT pg_visible_in_snapshot(%s::xid8, pg_current_snapshot())")
                params = (*params, xid)
            return execute(sql, params, many, context)

        def enter():
            with connection.execute_wrapper(visible):
                return self.book(offered)

        with self.assertLogs(admission.__name__, "WARNING") as log:
            _, waiting = self.contend(hold, enter)
            with self.assertRaises(CourseRefused) as refused:
                waiting.result()
        message = "The Course reading is unavailable. Ask the Circle Coordinator."
        self.assertEqual(str(refused.exception), message)
        self.assertIn(message, " ".join(log.output))
        self.assertEqual(cuts, [query], "The waiting learner did not check the edition once.")
        self.assertEqual(self.booking_facts(), before, "A refused reading left a booking or part of one.")

    def test_class_reading(self):
        """D15. Recheck the pinned edition after waiting for the class reading."""
        head = self.assign()
        self.lose_reading(self.offer(head.delivery, head.pk), scheduling._TEACHING_EDITIONS)

    def test_personal_reading(self):
        """D16. Loss of the recommended edition during the wait prevents a private list."""
        self.lose_reading(self.personal(), scheduling._EDITIONS)

    def test_shared_successor(self):
        """F07. A waiting learner must confirm the committed replacement list."""
        root = delivery.open_class(self)
        old = self.offer(root.delivery, root.pk)
        self.assertEqual(self.check(old).shared, root)
        changed = "The Course has changed. Check the offer again."

        def edit():
            updated = scheduling.revise_delivery_reading(
                scope=delivery.coordinator(self), delivery=root.delivery_id, request=uuid4(),
                previous=root.pk, session=None,
                readings=(scheduling.TeachingReading(self.doc.document_key, "REQUIRED", 1),))
            fresh = replace(old, request=uuid4(), reading=updated.reference)
            self.refused_booking(fresh, changed)
            return fresh, self.booking_facts()

        (fresh, committed), waiting = self.contend(edit, lambda: self.book(old))
        with self.assertRaises(CourseRefused) as refused:
            waiting.result()
        self.assertEqual(str(refused.exception), changed)
        self.assertEqual(self.persisted(), committed, "The outdated proposal took a place.")
        self.retry(fresh)

    def test_interrupted_personal_booking(self):
        """F12. Failure after the private item or the enrolment insert rolls back the whole attempt."""
        offered = self.personal()
        before = self.booking_facts()
        for model in (models.DeliveryReadingItem, models.CourseEnrolment):
            target = 'INSERT INTO ' + connection.ops.quote_name(model._meta.db_table)
            writes = []

            def interrupt(execute, sql, params, many, context):
                result = execute(sql, params, many, context)
                if sql.startswith(target):
                    writes.append(context["cursor"].rowcount)
                    raise DatabaseError("Interrupted Course booking")
                return result

            with self.subTest(table=model._meta.db_table):
                with connection.execute_wrapper(interrupt):
                    self.refused_booking(offered, "We could not check this place. Try again.")
                self.assertEqual(writes, [1], "The intended insert never completed.")
                self.assertEqual(self.persisted(), before, "A partial booking survived the failed write.")
        self.retry(offered)
