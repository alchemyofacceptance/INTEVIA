"""Check the Library's decision when a learner leaves or the taking is unclear."""

from concurrent.futures import Future, ThreadPoolExecutor, wait

from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority
from src.intevia.services.organism_membership_service import OrganismMembershipService
from tests import test_c1b_departure as departures
from tests.test_education_document_archive import DocumentArchiveFixture, _LEARNER
from tests.test_law_acts import add_member


class TakingArchiveTests(DocumentArchiveFixture, TransactionTestCase):
    def test_departure(self):
        """A member's departure releases the accepted list without erasing the acceptance."""
        learner = add_member(self.lo)
        head = self.assign()
        taking = self.accept(head, learner)
        self.revision_for(head.delivery, predecessor=head, size=0)
        self.blocked(_LEARNER)
        authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
        service = OrganismMembershipService(authority=authority, clock=database_now)
        service.leave_organism(departures.DepartureTests().command(taking.membership))
        taking.membership.refresh_from_db()
        self.assertEqual(taking.membership.state, "ENDED")
        self.assertEqual(models.CourseWithdrawal.objects.get(taking=taking).cause, "DEPARTURE")
        self.retire()
        retained = models.CourseEnrolment.objects.get(pk=taking.pk, learner=learner)
        self.assertEqual(retained.reading_revision_id, head.pk)
        item = models.DeliveryReadingItem.objects.get(revision=head)
        self.assertEqual((item.document_id, item.publication_number), (self.doc.document_key, self.doc.version_number))

    def test_unreadable(self):
        """An archive check older than a newly visible taking must hold it and name it for review."""
        head = self.assign()
        pid = Future()
        warnings = []

        def read():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET statement_timeout = '30s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pid.set_result(cursor.fetchone()[0])
                    connection.connection.add_notice_handler(
                        lambda notice: warnings.append((notice.constraint_name, notice.message_primary)))
                    cursor.execute("""
                        SELECT public.education_reading_archive_reason(locked.id)
                        FROM (SELECT id FROM public.core_libraryresource WHERE id=%s FOR UPDATE) locked
                    """, [self.resource.pk])
                    return cursor.fetchone()[0]
            finally:
                connections.close_all()

        # The statement Clock precedes acceptance. The VOLATILE function sees the committed
        # taking after the wait. Its real state reader therefore refuses sc_date_cut.
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                models.LibraryResource.objects.select_for_update().get(pk=self.resource.pk)
                pending = pool.submit(read)
                worker = pid.result(timeout=30)
                for _ in range(300):
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done():
                        self.fail(f"The check did not wait for the document: {pending.result()}")
                    wait([pending], timeout=0.02)
                else:
                    self.fail("The archive check never waited for the document.")
                taking = self.accept(head)
                self.revision_for(head.delivery, predecessor=head, size=0)
            reason = pending.result(timeout=30)
        self.assertEqual(reason, _LEARNER.format(course=self.release.definition.course_name))
        self.assertIn(("education_taking_review", f"Course taking {taking.pk} needs Governor review "
                       "(sc_date_cut). The document remains in use."), warnings)
        self.assertFalse(models.CourseWithdrawal.objects.filter(taking=taking).exists())
        self.withdraw(taking)
        self.retire()
