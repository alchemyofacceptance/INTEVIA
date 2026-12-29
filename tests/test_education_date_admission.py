"""Course proposals and bookings on the owned PostgreSQL test route."""

from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext

from core import models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services import education_admission as admission
from src.intevia.services.clock import database_now
from src.intevia.services.education_calendar import opening
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope
from src.intevia.services.education_releases import Reading, revise_collection, seal_release
from tests import test_education_curriculum as curriculum
from tests import test_education_date_taking as taking
from tests import test_education_delivery_data as delivery_data
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.test_education_date_taking import TakingFixture, historical
from tests.test_education_scheduling import dated, edit_dates
from tests.test_law_acts import add_member


def proposal(case, run, reading):
    return admission.Proposal(case.plan.course, case.release.reference, run.pk, case.owner.circle_uuid,
                              reading, admission.CONSENT, uuid4())


def changes():
    # Include every application table, including observations, revisions and new tables.
    # The registered organisation lock maintains its own transaction register.
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT relid, n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_xact_user_tables
            WHERE relname <> 's015_transaction_register'
              AND n_tup_ins + n_tup_upd + n_tup_del > 0 ORDER BY relid
        """)
        return cursor.fetchall()


class AdmissionTests(TakingFixture, TransactionTestCase):
    def led(self, *, first=None, cap=1, new=True, opens=None):
        if new:
            receipt = seal_release(**self.seal())
            self.release = models.CourseRelease.objects.get(reference=receipt.reference)
        first = first or self.day
        calendar = replace(dated(self.placement, first), opens_on=opens or self.day, ends_on=first + timedelta(days=2))
        plan = replace(self.plan, calendar=calendar, seat_cap=cap, cohort_ref=uuid4().hex)
        run = self.confirm(self.offer(plan))
        revision = models.DeliveryReading.objects.get(delivery_id=run.delivery)
        return revision, proposal(self, revision.delivery, revision.pk)

    def self_offer(self):
        definition = self.version(self.draft(7))
        receipt = seal_release(**self.seal(definition_id=definition.pk, opens_on=self.day, available_until=self.day))
        self.release = models.CourseRelease.objects.get(reference=receipt.reference)
        run = models.ScheduledCourse.objects.get(starting_release=self.release)
        return run, proposal(self, run, self.release.collection.reference)

    def check(self, offered, scope=None):
        with transaction.atomic():
            before = changes()
            try:
                return admission.check_place(scope=scope or self.learner, proposal=offered)
            finally:
                self.assertEqual(changes(), before, "A place check wrote application data.")

    def refusal(self, offered, message, scope=None):
        with self.assertLogs(admission.__name__, "WARNING") as log, self.assertRaises(CourseRefused) as caught:
            self.check(offered, scope)
        self.assertEqual(str(caught.exception), message)
        self.assertNotIn(str(offered.request), " ".join(log.output))
        return " ".join(log.output)

    def book(self, offered, scope=None):
        return admission.take_place(scope=scope or self.learner, proposal=offered,
                                    method="POST", confirmed=True, csrf_checked=True)

    def refused_booking(self, offered, message, scope=None):
        with self.assertLogs(admission.__name__, "WARNING"), self.assertRaises(CourseRefused) as refused:
            self.book(offered, scope)
        self.assertEqual(str(refused.exception), message)

    def test_window(self):
        """U8-PLACE01 / D14. Opening admits an advance booking, freezes edits and retains an exclusive end."""
        first = self.day + timedelta(days=3)
        rev, offered = self.led(first=first, opens=self.day + timedelta(days=1))
        at = opening(self.day + timedelta(days=1))
        end = rev.delivery.ends_at
        with patch.object(admission, "database_now", side_effect=[database_now(), at - timedelta(microseconds=1)]):
            self.refusal(offered, "Enrolment has not opened yet.")
        with (
            patch.object(admission, "database_now", side_effect=[database_now(), at]),
            CaptureQueriesContext(connection) as queries
        ):
            checked = self.check(offered)
            self.assertEqual(checked.at, at)
        locks = [q["sql"] for q in queries if "FOR UPDATE" in q["sql"] or "FOR NO KEY UPDATE" in q["sql"]
                 or "s015_lock_organisms" in q["sql"]]
        expected = ('FROM "core_identity"', "s015_lock_organisms", 'FROM "core_circle"',
                    'FROM "core_courseplacement"', 'FROM "core_course"', 'FROM "core_courserelease"',
                    'FROM "core_scheduledcourse"', 'FROM "core_courseenrolment"')
        positions = [next(i for i, sql in enumerate(locks) if text in sql) for text in expected]
        self.assertEqual(positions, sorted(positions))
        for index in positions[2:6]:
            self.assertIn("FOR NO KEY UPDATE", locks[index])
        self.assertEqual(sum('FROM "core_identity"' in sql for sql in locks), 1)
        self.assertEqual(positions[0], 0)
        self.assertEqual((checked.shared, checked.dates["planned_start"]), (rev, first))
        self.assertLess(checked.at, rev.delivery.starts_at)
        with patch.object(admission, "database_now", side_effect=[database_now(), end - timedelta(microseconds=1)]):
            self.assertEqual(self.check(offered).run, rev.delivery)
        with patch.object(admission, "database_now", side_effect=[database_now(), end]):
            self.refusal(offered, "Enrolment has closed.")
        # This isolates the aggregate. The real early booking and withdrawal have their own proof.
        # Feed one typed, unpersisted booking to the real aggregate only. Leave the
        # withdrawal anti-join, filters, run and cap comparison in the production path.
        table = connection.ops.quote_name(models.CourseEnrolment._meta.db_table)
        counts = []

        def advance(execute, sql, params, many, context):
            if sql.startswith("SELECT COUNT(") and f"FROM {table}" in sql:
                counts.append(sql)
                sql = """WITH proposed AS (
                    SELECT (jsonb_populate_record(NULL::public.core_courseenrolment,
                        jsonb_build_object('id', %s::uuid, 'delivery_id', %s::uuid,
                        'accepted_release_id', %s::bigint, 'occurred_at', %s::timestamptz,
                        'recorded_at', %s::timestamptz, 'accepted_on', %s::date, 'calendar_zone', 'UTC',
                        'planned_start', %s::date, 'scheduled_last', %s::date))).*
                ) """ + sql.replace(f"FROM {table}", f"FROM proposed AS {table}")
                params = (uuid4(), rev.delivery_id, self.release.pk, at, at, rev.delivery.opens_on,
                          first, rev.delivery.ends_on, *params)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(advance), patch.object(admission, "database_now", return_value=at):
            self.refusal(offered, "This class is full.")
        self.assertEqual(len(counts), 1)
        self.assertNotIn("sc_taking_state", counts[0])
        self.assertFalse(models.CourseEnrolment.objects.exists())

        # An editor commits a later opening while the learner waits at the old one.
        peer = add_member(self.lo)
        scope = LearnerScope(peer.credential, peer.identity_id, peer.access_epoch, self.lo.organism_id)
        args = dict(scope=self.scope, delivery=rev.delivery_id)
        previous = scheduling.read_calendar(**args)
        self.assertEqual(previous.window.opens_at, at)
        shifted = dated(self.placement, first + timedelta(days=3))

        def edit():
            return edit_dates(**args, previous=previous, calendar=shifted,
                                               confirmed=True, csrf_checked=True)

        self.refused_booking(offered, "Enrolment has not opened yet.", scope)
        advance_to(at - timedelta(seconds=8))
        saved = self.contend(edit, lambda: self.book(offered, scope), "Enrolment has not opened yet.",
                             boundary=at)
        self.assertGreaterEqual(database_now(), at)
        self.assertEqual(scheduling.read_calendar(**args), saved)
        self.assertEqual(saved.window.opens_at, opening(shifted.opens_on))
        self.assertFalse(models.CourseEnrolment.objects.exists())
        with self.assertRaisesRegex(CourseRefused, "The class has changed"):
            edit()

        # Reverse the order at the new opening. Booking wins and all class times stay fixed.
        previous = saved
        shifted = dated(self.placement, saved.calendar.starts_on + timedelta(days=2))
        advance_to(saved.window.opens_at)
        result = self.contend(lambda: self.book(offered, scope), edit,
                              "The class has changed. Check it and try again.")
        row = models.CourseEnrolment.objects.get()
        self.assertEqual((row.pk, row.learner, row.planned_start, row.scheduled_last),
                         (result.taking, peer, saved.calendar.starts_on, saved.calendar.ends_on))
        self.assertGreaterEqual(row.occurred_at, saved.window.opens_at)
        self.assertLess(row.occurred_at, saved.window.starts_at)
        self.assertEqual(scheduling.read_calendar(**args), replace(previous, taken=1, booked=True))
        self.assertFalse(models.CourseDateObservation.objects.exists())

    def test_self(self):
        """U8-PLACE02. Self-led bookings follow the live grant, preserve accepted terms and check the default."""
        run, offered = self.self_offer()
        peer = add_member(self.lo)
        scope = LearnerScope(peer.credential, peer.identity_id, peer.access_epoch, self.lo.organism_id)
        self.refusal(offered, "This Course is unavailable. Check the offer again.", replace(scope, epoch=-1))
        unavailable = "This Course is unavailable. Check the offer again."
        self.refused_booking(offered, unavailable, replace(scope, epoch=-1))
        self.refused_booking(replace(offered, consent_text="Other terms"), "Check and confirm the Course terms.", scope)
        busy = "We could not check this place. Try again."
        for problem, message in ((ValueError(), unavailable), (DatabaseError(), busy)):
            with patch.object(admission, "_take", side_effect=problem):
                self.refused_booking(offered, message, scope)
        review = "The Course dates need review. Ask the Circle Coordinator."
        for name, message in (("sc_date_midnight", busy), ("sc_date_isolation", unavailable),
                              ("sc_date_personal", review), ("sc_date_class", review), ("sc_date_cut", review)):
            error = DatabaseError()
            error.__cause__ = Exception()
            error.__cause__.diag = SimpleNamespace(constraint_name=name)
            with patch.object(admission, "_take", side_effect=error):
                self.refused_booking(offered, message, scope)
        self.refusal(replace(offered, consent_text=""), "Check and confirm the Course terms.", scope)
        self.refusal(replace(offered, owner=uuid4()), "The Course has changed. Check the offer again.", scope)
        self.refusal(replace(offered, release=uuid4()), "This Course is unavailable. Check the offer again.", scope)
        self.refusal(replace(offered, reading=uuid4()), "The Course has changed. Check the offer again.", scope)
        answer = self.check(offered, scope)
        self.assertEqual((answer.run, answer.member.identity, answer.shared, answer.editions), (run, peer, None, ()))
        self.assertEqual((answer.dates["multiplier"], answer.dates["policy_source"], answer.dates["outer_day"]),
                         (3, "DEFAULT", self.day + timedelta(days=21)))
        self.assertFalse(models.DeliveryReading.objects.exists())
        renewed = curriculum.grant(self.lo, self.actor, self.owner, prior=self.teaching)
        self.assertNotEqual(renewed, self.release.delivery_grant)
        taken = self.accept(run)
        self.assertEqual(taken.accepted_release_id, self.release.pk)
        end = opening(self.day + timedelta(days=1))
        with patch.object(admission, "database_now", side_effect=[database_now(), end]):
            self.refusal(offered, "Enrolment has closed.", scope)
        with patch.object(admission, "database_now", return_value=end):
            self.assertEqual(self.check(replace(offered, request=taken.request)),
                             admission.Repeat(taken.pk, taken.occurred_at))

        self.assertEqual(self.check(offered, scope).member.identity, peer)
        other = curriculum.circle(self.lo, self.actor)
        curriculum.grant(self.lo, self.actor, other, prior=renewed)
        before = delivery_data.DeliveryDataTests.booking_facts(self)
        self.assertIn("Education delivery grant", self.refusal(offered, unavailable, scope))
        self.refused_booking(offered, unavailable, scope)
        self.assertEqual(delivery_data.DeliveryDataTests.booking_facts(self), before)

    def contend(self, first, second, refusal, *, direct=False, boundary=None):
        # Only the runner connection can move the Clock. It also witnesses the lock wait.
        owner, ready, release = Future(), Future(), Event()

        def compete(command, signal, hold):
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '15s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                    if not hold:
                        signal.set_result(pid)
                    result = command()
                    if hold:
                        signal.set_result(pid)
                        self.assertTrue(release.wait(20), "The first command was never released.")
                    return result
            except Exception as error:
                if not signal.done():
                    signal.set_exception(error)
                raise
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            winner = pool.submit(compete, first, owner, True)
            try:
                blocker = owner.result(timeout=15)
                waiter = pool.submit(compete, second, ready, False)
                pid = ready.result(timeout=8)
                with connection.cursor() as cursor:
                    for _ in range(400):
                        cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [blocker, pid])
                        if cursor.fetchone()[0]:
                            break
                        if waiter.done():
                            waiter.result()
                            self.fail("The second command did not wait for the first.")
                        wait([waiter], timeout=0.02)
                    else:
                        self.fail("The two commands never contended on the database.")
                if boundary is not None:
                    taking.TakingTests.cross(self, boundary)
            finally:
                release.set()
            result = winner.result(timeout=15)
            with self.assertRaises(IntegrityError if direct else CourseRefused) as caught:
                waiter.result(timeout=15)
            actual = caught.exception.__cause__.diag.constraint_name if direct else str(caught.exception)
            self.assertEqual(actual, refusal)
        return result

    def only_booking(self, row):
        self.assertEqual(list(models.CourseEnrolment.objects.values_list("pk", "learner_id", "delivery_id")),
                         [(row.pk, row.learner_id, row.delivery_id)])
        self.assertFalse(models.DeliveryReading.objects.filter(personal=True).exists())
        self.assertEqual(list(models.CourseDateObservation.objects.values_list("taking_id", "endpoint")),
                         [(row.pk, "START")])

    def test_two_runs(self):
        """U8-PLACE03 / D12. Competing runs see one taking across transactions and within the first one."""
        rev, offered = self.led(cap=2)
        sibling, other = self.led(new=False)
        self.assertEqual(offered.course, other.course)
        self.assertNotEqual(offered.delivery, other.delivery)

        def first():
            taken = self.accept(rev)
            self.refusal(other, "You already have a place on this Course.")
            again = replace(offered, request=taken.request)
            self.assertEqual(self.check(again), admission.Repeat(taken.pk, taken.occurred_at))
            for change in (dict(delivery=other.delivery), dict(reading=uuid4()), dict(consent_text="changed")):
                self.refusal(replace(again, **change), "This request was already used. Go back to the Course and start again.")

            return taken

        winner = self.contend(first, lambda: self.book(other), "You already have a place on this Course.")
        self.only_booking(winner)
        # Reverse the run order for a second learner. The first run has a spare place.
        peer = add_member(self.lo)
        second = self.contend(lambda: self.accept(sibling, peer),
                              lambda: delivery_data.DeliveryDataTests.direct(self, rev, peer),
                              "sc_live", direct=True)
        self.assertEqual(list(models.CourseEnrolment.objects.filter(learner=peer).values_list("pk", flat=True)),
                         [second.pk])
        self.assertEqual(second.delivery_id, other.delivery)
        # The two live places end naturally. Neither a withdrawal nor a legacy end is required.
        later, _ = self.led(first=self.day + timedelta(days=4), new=False, cap=None)
        self.assertIsNone(later.delivery.seat_cap)
        advance_to(max(rev.delivery.ends_at, sibling.delivery.ends_at))
        with patch.object(admission, "_held", side_effect=AssertionError("Counted seats without a limit.")):
            for learner, old in ((self.actor, winner), (peer, second)):
                self.assertEqual(admission.sc_taking_state(old.pk, database_now()).status, "ENDED")
                successor = self.accept(later, learner)
                self.assertNotEqual(successor.pk, old.pk)
                self.assertGreaterEqual(successor.occurred_at, old.delivery.ends_at)
        self.assertEqual(models.CourseEnrolment.objects.filter(delivery=later.delivery).count(), 2)
        self.assertFalse(models.CourseEnrolment.objects.filter(ended_at__isnull=False).exists())
        self.assertFalse(models.CourseWithdrawal.objects.exists())

    def test_new_release(self):
        """U8-PLACE06. Another version and mode cannot conceal a live class. Resolve a new self reading."""
        rev, first = self.led(cap=2)
        taken = self.accept(rev)
        doc = reads._publish(publishing._args(self.lo, self.actor))
        saved = revise_collection(**self.common(self.empty.reference),
                                  readings=(Reading(doc.document_key, "REQUIRED"),))
        definition = self.version(self.draft(10))
        receipt = seal_release(**self.seal(previous=first.release, definition_id=definition.pk,
                                            collection=saved.reference, opens_on=self.day))
        self.release = models.CourseRelease.objects.get(reference=receipt.reference)
        run = models.ScheduledCourse.objects.get(starting_release=self.release)
        offered = proposal(self, run, saved.reference)
        self.refusal(offered, "You already have a place on this Course.")
        self.refusal(replace(offered, request=taken.request), "This request was already used. Go back to the Course and start again.")
        # A real renewal changes the decision, without retiring either offer.
        renewed = curriculum.grant(self.lo, self.actor, self.owner, prior=self.teaching)
        self.assertNotEqual(renewed, rev.delivery.starting_release.delivery_grant)
        self.assertNotEqual(renewed, self.release.delivery_grant)
        # The earlier pinned class remains open to other learners.
        peer = add_member(self.lo)
        scope = LearnerScope(peer.credential, peer.identity_id, peer.access_epoch, self.lo.organism_id)
        self.assertEqual(self.check(first, scope).release.reference, first.release)
        # LIMIT 0 empties the query for every caller inside this block.
        with patch.object(admission.scheduling, "_EDITIONS", admission.scheduling._EDITIONS + " LIMIT 0"):
            self.refused_booking(offered, "The Course reading is unavailable. Ask the Circle Coordinator.", scope)
        self.assertFalse(models.CourseEnrolment.objects.filter(learner=peer).exists())
        with patch.object(admission, "database_now", return_value=rev.delivery.ends_at):
            answer = self.check(offered)
            self.assertEqual(answer.editions, ((doc.document_key, 1),))
            self.assertIsNone(answer.shared)
        self.assertFalse(models.DeliveryReading.objects.filter(delivery=run).exists())
        self.release = rev.delivery.starting_release
        seat = self.accept(rev, peer)
        self.assertEqual((seat.learner, seat.accepted_release.reference), (peer, first.release))

    def test_capacity(self):
        """U8-PLACE04 / D13. The last seat has one winner and is released by an effective withdrawal."""
        rev, offered = self.led()
        peer = add_member(self.lo)
        scope = LearnerScope(peer.credential, peer.identity_id, peer.access_epoch, self.lo.organism_id)
        renewed = curriculum.grant(self.lo, self.actor, self.owner, prior=self.teaching)
        self.assertNotEqual(renewed, self.release.delivery_grant)
        self.assertEqual(self.check(offered, scope).member.identity, peer)
        with self.assertRaisesRegex(CourseRefused, "The Course changed. Check the new Release and try again."):
            self.offer()
        row = self.contend(lambda: self.accept(rev), lambda: self.book(offered, scope), "This class is full.")
        with self.refused("sc_full"):
            delivery_data.DeliveryDataTests.direct(self, rev, peer)
        self.only_booking(row)
        self.assertEqual(row.learner, self.actor)
        self.assertFalse(models.CourseEnrolment.objects.filter(request=offered.request).exists())
        self.refusal(offered, "This class is full.", scope)
        with transaction.atomic():
            withdrawal = delivery_data.withdraw(row)
            self.assertEqual(self.check(offered, scope).member.identity, peer)
            self.refusal(replace(offered, request=withdrawal.request), "This request was already used. Go back to the Course and start again.")

        replay = admission.take_place(scope=self.learner, proposal=replace(offered, request=row.request),
                                      method="POST", confirmed=True, csrf_checked=True)
        self.assertEqual(replay, admission.CoursePage(offered.course))
        self.assertEqual(row.consent_text, offered.consent_text)
        with patch.object(admission, "CONSENT", "Later terms"):
            self.assertEqual(self.book(replace(offered, request=row.request)), replay)
            self.refused_booking(replace(offered, request=row.request, consent_text=admission.CONSENT),
                                 "This request was already used. Go back to the Course and start again.")
        self.assertEqual(models.CourseEnrolment.objects.count(), 1)
        self.assertEqual(self.check(offered, scope).member.identity, peer)

        other = curriculum.circle(self.lo, self.actor)
        curriculum.grant(self.lo, self.actor, other, prior=renewed)
        reason = self.refusal(offered, "This Course is unavailable. Check the offer again.", scope)
        self.assertIn("Education delivery grant", reason)
        self.refused_booking(offered, "This Course is unavailable. Check the offer again.", scope)
        self.assertFalse(models.CourseEnrolment.objects.filter(learner=peer).exists())

    def test_unknown(self):
        """U8-PLACE05. Review the owner's unpinned history. Count it once for someone else."""
        rev, offered = self.led(cap=2)
        peer = add_member(self.lo)
        scope = LearnerScope(peer.credential, peer.identity_id, peer.access_epoch, self.lo.organism_id)
        row = self.accept(rev)
        with historical(row):
            warning = self.refusal(offered, "The Course dates need review. Ask the Circle Coordinator.")
            self.assertIn(str(row.pk), warning)
            at = database_now()
            with self.assertNumQueries(1):
                self.assertEqual(admission._held("default", rev.delivery, at), 1)
            self.assertEqual(self.check(offered, scope).run, rev.delivery)
        # Prove the count saw the projected input by changing only its historical exit.
        with historical(row, recorded_at=None, ended_at=at, end_kind="WITHDRAWN"):
            self.assertEqual(admission._held("default", rev.delivery, at), 0)
        self.assertEqual(admission._held("default", rev.delivery, at), 1)
