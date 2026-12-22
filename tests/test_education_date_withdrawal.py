"""Learner withdrawals on a real Course calendar and the database Clock."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from core import models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import education_personal_dates as actions
from src.intevia.services import education_taking_dates as dates
from src.intevia.services.clock import database_now
from src.intevia.services.education_calendar import opening
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope
from tests import test_education_date_measures as measures
from tests import test_education_date_taking as taking
from tests.test_education_date_admission import changes
from tests.test_law_acts import add_member


class WithdrawalTests(taking.TakingFixture, TransactionTestCase):
    schedule_class = measures.MeasureTests.schedule_class

    def request_for(self, row):
        return dict(scope=self.learner, taking=row.pk, request=uuid4(), confirmed=True, csrf_checked=True)

    def unchanged(self, args, message=None):
        with transaction.atomic():
            before = changes()
            if message is None:
                result = actions.withdraw(**args)
            else:
                with self.assertLogs(actions.__name__, "WARNING"), self.assertRaises(CourseRefused) as caught:
                    actions.withdraw(**args)
                self.assertEqual(str(caught.exception), message)
                result = None
            self.assertEqual(changes(), before, "A refused or repeated withdrawal wrote application data.")
            return result

    def check_owner(self, args, peer):
        other = LearnerScope(peer.credential, peer.identity_id, peer.access_epoch, self.lo.organism_id)
        self.unchanged(args | dict(scope=other), "Course unavailable.")
        self.unchanged(args | dict(scope=other, taking=uuid4()), "Course unavailable.")
        self.unchanged(args | dict(taking=uuid4()), "Course unavailable.")
        for value in (False, 1, None):
            self.unchanged(args | dict(confirmed=value), "Confirm ending this taking now.")
        self.unchanged(args | dict(csrf_checked=False), "Confirm this Education action again.")

    def test_personal_history(self):
        """W01, W02, W04. Only the owner can confirm. A retry cannot end the new taking."""
        row = self.launch(observe=False)
        args = self.request_for(row)
        original = models.CourseEnrolment.objects.values().get(pk=row.pk)
        peer = add_member(self.lo)
        self.check_owner(args, peer)
        self.unchanged(args | dict(request=row.request), "This request already records a different change.")
        with taking.historical(row):
            self.unchanged(args, "The Course dates need review.")
        self.assertFalse(models.CourseDateObservation.objects.exists())
        self.assertFalse(models.CourseWithdrawal.objects.exists())

        saved = actions.withdraw(**args)
        event = models.CourseWithdrawal.objects.get()
        self.assertEqual((event.pk, event.actor, event.membership, event.request, event.cause),
                         (saved.event, self.actor, row.membership, args["request"], "LEARNER"))
        self.assertEqual((event.occurred_at, event.recorded_at), (saved.occurred_at, saved.occurred_at))
        self.assertEqual((saved.current.status, saved.current.actual_start, saved.current.end_observed),
                         ("WITHDRAWN", row.occurred_at, True))
        self.assertCountEqual(models.CourseDateObservation.objects.values_list("endpoint", flat=True),
                              ["START", "END"])
        next_row = self.accept(self.offer_row)
        self.assertNotEqual(next_row.pk, row.pk)
        self.assertNotEqual(next_row.reading_revision_id, row.reading_revision_id)
        self.assertEqual(self.unchanged(args), saved)
        self.unchanged(args | dict(request=uuid4()), "This Course has ended.")
        self.unchanged(args | dict(taking=next_row.pk), "This request already records a different change.")
        self.assertEqual(models.CourseWithdrawal.objects.count(), 1)
        self.assertEqual(dates.sc_taking_state(next_row.pk, database_now()).status, "LIVE")
        host, owner, _ = actions._scope(self.learner, "default", writing=False)
        self.assertEqual(actions._own(host, owner, "default").values().get(pk=row.pk), original)
        self.assertEqual(dates.sc_taking_state(row.pk, database_now()), saved.current)

    def test_class_seat(self):
        """W01, W02, W04. A confirmed advance exit frees the only seat for another learner immediately."""
        rev = self.schedule_class(self.day + timedelta(days=1), self.day + timedelta(days=3), cap=1)
        row = self.accept(rev)
        args = self.request_for(row)
        peer = add_member(self.lo)
        self.check_owner(args, peer)
        with self.assertRaisesRegex(CourseRefused, r"^This class is full\.$"):
            self.accept(rev, peer)
        saved = actions.withdraw(**args)
        successor = self.accept(rev, peer)
        self.assertEqual((successor.learner, successor.delivery_id), (peer, row.delivery_id))
        event = models.CourseWithdrawal.objects.get()
        self.assertEqual((event.taking, event.prior_phase, event.prior_day), (row, "CLASS", row.scheduled_last))
        end = models.CourseDateObservation.objects.get(taking=row)
        self.assertEqual((end.endpoint, end.teaching_started, end.effective_at), ("END", False, saved.occurred_at))
        self.assertEqual(self.unchanged(args), saved)
        self.unchanged(self.request_for(row), "This Course has ended.")
        self.assertEqual(dates.sc_taking_state(successor.pk, database_now()).status, "LIVE")

    def test_closed_offer(self):
        """W03. A closed self-led offer leaves its learner free to withdraw during notice."""
        row = self.launch(7)
        advance_to(opening(row.original_expected + timedelta(days=1)))
        self.assertLess(self.offer_row.available_until, database_now().date())
        self.assertEqual(dates.sc_taking_state(row.pk, database_now()).phase, "NOTICE")
        args = self.request_for(row)
        saved = actions.withdraw(**args)
        event = models.CourseWithdrawal.objects.get()
        self.assertEqual((event.prior_phase, event.prior_day), ("NOTICE", row.original_expected))
        self.assertEqual((saved.current.status, saved.current.ends_at), ("WITHDRAWN", event.occurred_at))
        advance_to(opening(row.original_expected + timedelta(days=29)))
        self.assertEqual(self.unchanged(args), saved)

    def test_personal_end(self):
        """W05. A chosen last day includes the full day. Expiry writes neither an exit nor an observation."""
        row = self.launch(7)
        last = row.original_expected + timedelta(days=1)
        advance_to(opening(last))
        fixed = actions.choose_final(scope=self.learner, taking=row.pk, request=uuid4(), csrf_checked=True,
                                     prior_phase="NOTICE", prior_day=row.original_expected,
                                     chosen_on=last, shortening_confirmed=True)
        end = opening(last + timedelta(days=1))
        self.assertEqual(fixed.current.ends_at, end)
        self.assertEqual(dates.sc_taking_state(row.pk, end - timedelta(microseconds=1)).status, "LIVE")
        advance_to(end)
        self.unchanged(self.request_for(row), "This Course has ended.")
        self.assertEqual(dates.sc_taking_state(row.pk, end).status, "ENDED")
        self.assertFalse(models.CourseWithdrawal.objects.exists())
        self.assertFalse(models.CourseDateObservation.objects.filter(endpoint="END").exists())

    def test_class_end_race(self):
        """W05. Let the real class end between validation and the database's withdrawal stamp."""
        rev = self.schedule_class(self.day, self.day + timedelta(days=1))
        row = self.accept(rev)
        args = self.request_for(row)
        end = rev.delivery.ends_at
        advance_to(end - timedelta(seconds=8))
        ready, resume = Event(), Event()

        def pause(execute, sql, params, many, context):
            if sql.startswith('INSERT INTO "core_coursewithdrawal"'):
                ready.set()
                self.assertTrue(resume.wait(16))
            return execute(sql, params, many, context)

        def attempt():
            try:
                with connection.execute_wrapper(pause):
                    actions.withdraw(**args)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool, self.assertLogs(actions.__name__, "WARNING") as log:
            worker = pool.submit(attempt)
            try:
                self.assertTrue(ready.wait(8), "The insert did not reach the class boundary.")
                taking.TakingTests.cross(self, end)
            finally:
                resume.set()
            with self.assertRaisesRegex(CourseRefused, r"^This Course has ended\.$"):
                worker.result(timeout=30)
        self.assertIn("sc_date_midnight", " ".join(log.output))
        self.unchanged(args, "This Course has ended.")
        self.assertEqual(dates.sc_taking_state(row.pk, end).status, "ENDED")
        self.assertFalse(models.CourseWithdrawal.objects.exists())
        self.assertFalse(models.CourseDateObservation.objects.filter(endpoint="END").exists())
