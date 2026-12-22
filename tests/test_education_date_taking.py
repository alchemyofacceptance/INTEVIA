"""Exercise private Course date commands against actual admissions and the INTEVIA Clock."""

import json
from concurrent.futures import Future, ThreadPoolExecutor, wait
from copy import copy
from dataclasses import replace
from threading import Event
from unittest.mock import patch
from datetime import UTC, timedelta
from uuid import uuid4

from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext

from core import models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services.clock import database_now
from src.intevia.services.education_calendar import opening
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope
from src.intevia.services.education_releases import seal_release
from src.intevia.services import education_taking_dates as dates
from src.intevia.services import education_admission as admission
from src.intevia.services import education_personal_dates as actions
from tests import test_education_delivery_data as data
from tests import test_law_acts as fixtures
from tests.test_education_date_release import AvailabilityFixture


def historical(row, **fields):
    # Change only the selected input to the real PostgreSQL fold and the capacity count.
    # Keep the underlying acceptance, locks, actions and observation writes intact.
    if not fields:
        fields = dict.fromkeys(("recorded_at", "calendar_zone", "accepted_on", "planned_start",
                                "scheduled_last", "duration_days", "original_expected", "outer_day",
                                "multiplier", "policy_source"))
    source = """
        FROM public.core_courseenrolment stored
        CROSS JOIN LATERAL jsonb_populate_record(stored,
            CASE WHEN stored.id=%s THEN %s::jsonb ELSE '{}'::jsonb END)
    """

    def project(execute, sql, params, many, context):
        if sql == dates._READ:
            sql = sql.replace("FROM public.core_courseenrolment e", source + " e")
        elif sql.startswith('SELECT COUNT(*) AS "__count" FROM "core_courseenrolment"'):
            sql = sql.replace('FROM "core_courseenrolment"', source + ' "core_courseenrolment"', 1)
        else:
            return execute(sql, params, many, context)
        return execute(sql, [row.pk, json.dumps(fields, default=str), *params], many, context)

    return connection.execute_wrapper(project)


class TakingFixture(AvailabilityFixture):
    act = data.DeliveryDataTests.act
    accept = data.DeliveryDataTests.accept
    membership = data.DeliveryDataTests.membership
    revision_for = data.DeliveryDataTests.revision_for

    def setUp(self):
        super().setUp()
        self.learner = LearnerScope(self.actor.credential, self.actor.identity_id,
                                    self.actor.access_epoch, self.lo.organism_id)
        self.day = database_now().astimezone(UTC).date()

    def launch(self, days=56, observe=True):
        version = self.version(self.draft(days))
        receipt = seal_release(**self.seal(definition_id=version.pk, opens_on=self.day, available_until=self.day))
        self.release = models.CourseRelease.objects.get(reference=receipt.reference)
        self.offer_row = models.ScheduledCourse.objects.get(starting_release=self.release)
        return self.admit(self.offer_row, observe=observe)

    def admit(self, offered, *, observe, person=None):
        if observe:
            return self.accept(offered, person)
        # Only recovery tests simulate a missing observation. The actual admission still commits.
        with patch.object(admission, "_record_due", return_value=0):
            return self.accept(offered, person)


class TakingTests(TakingFixture, TransactionTestCase):
    def test_pinned(self):
        """U8-TAKE01. Launch pins the sealed version and original policy with no guessed dates."""
        row = self.launch()
        with self.assertNumQueries(1):
            initial, duplicate = dates.taking_states([row.pk, row.pk], row.occurred_at)
        self.assertEqual(initial, duplicate)
        self.assertEqual((initial.expected_on, initial.outer_day, initial.multiplier, initial.moves),
                         (self.day + timedelta(days=56), self.day + timedelta(days=168), 3, 0))
        self.assertEqual(initial.status, "LIVE")
        plan = self.offer_row
        def start(policy, offer=plan):
            return dates.acceptance_dates(offer, self.release, row.occurred_at, policy=policy)

        changed = start(dates.LaunchPolicy(2, "adopted:2"))
        self.assertEqual(changed["outer_day"], self.day + timedelta(days=112))
        self.assertEqual((initial.policy_source, initial.multiplier), ("DEFAULT", 3))
        for policy in (dates.LaunchPolicy(2, "DEFAULT"), dates.LaunchPolicy(0, "adopted"),
                       dates.LaunchPolicy(3, "  "), dates.LaunchPolicy(2_147_483_647, "adopted")):
            with self.assertRaisesRegex(CourseRefused, "need review"):
                start(policy)
        other = copy(plan)
        other.starting_release = copy(self.release)
        other.starting_release.placement_id += 1
        with self.assertLogs(dates.__name__, "WARNING") as log, self.assertRaisesRegex(CourseRefused, "need review"):
            start(dates.DEFAULT_POLICY, other)
        self.assertIn("Release and calendar must agree", log.output[0])
        # A typed projection alters no stored acceptance. Keep the arithmetic correct in every policy case.
        for source, multiplier in (("DEFAULT", 2), (" ", 3), ("adopted:2", 2)):
            with self.subTest(source=source), connection.cursor() as cursor:
                def read():
                    cursor.execute("""
                        SELECT s.status FROM public.core_courseenrolment e
                        CROSS JOIN LATERAL public.sc_taking_state(jsonb_populate_record(e,
                            jsonb_build_object('policy_source', %s::text, 'multiplier', %s::int,
                            'outer_day', e.accepted_on + e.duration_days * %s)), %s) s WHERE e.id=%s
                    """, [source, multiplier, multiplier, row.occurred_at, row.pk])
                    return cursor.fetchone()[0]
                if source == "adopted:2":
                    self.assertEqual(read(), "LIVE")
                else:
                    with self.refused("sc_date_personal"):
                        read()
        self.assertEqual(dates.sc_taking_state(row.pk, database_now()), initial)
        start = models.CourseDateObservation.objects.get(taking=row)
        self.assertEqual((start.endpoint, start.actual_on, start.planned_on, start.absent_reason),
                         ("START", self.day, None, "NO_PLANNED_START"))
        self.assertIsNone(start.variance_days)
        self.assertEqual(start.definition_reference, self.release.definition.lineage_reference)
        with self.assertRaises(CourseRefused):
            dates.sc_taking_state(row.pk, row.occurred_at - timedelta(microseconds=1))
        with self.assertRaises(CourseRefused):
            dates.sc_taking_state(row.pk, row.occurred_at.replace(tzinfo=None))

    def assert_used(self, request):
        proposal = admission.Proposal(self.plan.course, self.release.reference, self.offer_row.pk,
                                      self.owner.circle_uuid, self.release.collection.reference,
                                      admission.CONSENT, request)
        with transaction.atomic(), self.assertLogs(admission.__name__, "WARNING"), self.assertRaisesRegex(
                CourseRefused, "already used. Go back to the Course and start again"):
            admission.check_place(scope=self.learner, proposal=proposal)

    def change_args(self, row, **changes):
        return dict(scope=self.learner, taking=row.pk, request=uuid4(), prior_phase="EXPECTED",
                    prior_day=row.original_expected, csrf_checked=True) | changes

    def test_moves(self):
        """U8-TAKE02. Only the original learner moves a live target, strictly later through its outer day."""
        row = self.launch()
        args = self.change_args(row, chosen_on=row.outer_day)
        advance_to(opening(self.day + timedelta(days=1)))
        first, last = row.original_expected + timedelta(days=1), row.outer_day
        for change, message in (
            (dict(chosen_on=row.original_expected), f"^Choose {first.day} {first:%B %Y} or a later date"),
            (dict(chosen_on=last + timedelta(days=1)), f"^Choose {last.day} {last:%B %Y} or an earlier date"),
            (dict(scope=replace(self.learner, epoch=self.learner.epoch + 1)), "Course unavailable"),
            (dict(csrf_checked=False), "Confirm this Education action"),
        ):
            with self.assertRaisesRegex(CourseRefused, message):
                actions.move_expected(**(args | change))
        saved = actions.move_expected(**args)
        self.assert_used(args["request"])
        self.assertEqual(actions.move_expected(**args), saved)
        self.assertEqual(saved.current.expected_on, row.outer_day)
        self.assertEqual(saved.current.final_on, row.outer_day + timedelta(days=27))
        with self.assertRaisesRegex(CourseRefused, "No date is left to choose"):
            actions.move_expected(**(args | dict(request=uuid4(), prior_day=row.outer_day,
                                                  chosen_on=row.outer_day + timedelta(days=1))))
        with self.assertRaisesRegex(CourseRefused, "already records a different change"):
            actions.move_expected(**(args | dict(chosen_on=row.outer_day - timedelta(days=1))))
        with self.refused("sc_keep_history"):
            models.PersonalExtension.objects.filter(pk=saved.event).update(chosen_on=row.original_expected)
        before = dates.sc_taking_state(row.pk, row.occurred_at)
        self.assertEqual((before.expected_on, before.moves), (row.original_expected, 0))
        self.assertEqual(models.PersonalExtension.objects.count(), 1)
        notice = dates.sc_taking_state(row.pk, opening(row.outer_day + timedelta(days=1)))
        self.assertEqual((notice.phase, notice.earliest_on, notice.latest_on), ("NOTICE", None, None))

    def test_finish(self):
        """U8-TAKE03. A confirmed finish ends access at its instant without a completion or an award."""
        row = self.launch()
        args = self.change_args(row, confirmed=True)
        with self.assertRaises(CourseRefused):
            actions.mark_finished(**(args | dict(confirmed=False)))
        result = actions.mark_finished(**args)
        self.assert_used(args["request"])
        self.assertEqual(actions.mark_finished(**args), result)
        self.assertEqual((result.current.status, result.current.cause, result.current.ends_at),
                         ("ENDED", "FINISHED", result.occurred_at))
        self.assertEqual(dates.sc_taking_state(row.pk, result.occurred_at - timedelta(microseconds=1)).status,
                         "LIVE")
        self.assertEqual(dates.sc_taking_state(row.pk, result.occurred_at).status, "ENDED")
        with self.assertRaisesRegex(CourseRefused, "This Course has ended"):
            actions.mark_finished(**(args | dict(request=uuid4(), prior_phase=result.current.phase,
                                                  prior_day=result.current.prior_day)))
        row.refresh_from_db()
        self.assertIsNone(row.end_kind)
        self.assertIsNone(row.ended_at)
        end = models.CourseDateObservation.objects.get(endpoint="END")
        self.assertEqual((end.variance_days, end.move_count, end.withdrawn), (-56, 0, False))

    def test_final_race(self):
        """U8-TAKE04. Two confirmed final dates wait on the same learner and exactly one wins."""
        row = self.launch(days=7)
        today = row.original_expected + timedelta(days=1)
        advance_to(opening(today))
        state = dates.sc_taking_state(row.pk, database_now())
        self.assertLess(row.outer_day, today + timedelta(days=27))
        self.assertEqual((state.earliest_on, state.latest_on), (today, row.outer_day))
        args = self.change_args(row, prior_phase="NOTICE", chosen_on=today)
        with self.assertRaisesRegex(CourseRefused, "or an earlier date"):
            actions.choose_final(**(args | dict(chosen_on=row.outer_day + timedelta(days=1),
                                                 shortening_confirmed=True)))
        with self.assertRaisesRegex(CourseRefused, "sooner"):
            actions.choose_final(**args)
        with self.assertRaisesRegex(CourseRefused, "only before notice starts"):
            actions.move_expected(**self.change_args(row, prior_phase="NOTICE", chosen_on=today))
        args.update(shortening_confirmed=True)
        other = args | dict(request=uuid4(), chosen_on=today + timedelta(days=1))
        first = {k: v for k, v in args.items() if k != "csrf_checked"}
        winner, waiting = self.contended_commands(
            lambda: actions._apply(models.PersonalFinalDate, **first, alias="default"),
            lambda: actions.choose_final(**other),
        )
        with self.assertRaisesRegex(CourseRefused, "changed"):
            waiting.result()
        self.assertEqual(actions.choose_final(**args), winner)
        self.assert_used(args["request"])
        self.assertEqual((winner.current.phase, winner.current.moves, winner.current.final_on), ("FIXED", 1, today))
        self.assertEqual(models.PersonalFinalDate.objects.count(), 1)
        self.assertEqual(dates.sc_taking_state(row.pk, opening(today + timedelta(days=1))).status, "ENDED")

    def test_two_learners(self):
        """U8-TAKE05. A peer on the same offer acts before the first commit and cannot use the first taking."""
        row = self.launch()
        peer = fixtures.add_member(self.lo)
        scope = LearnerScope(peer.credential, peer.identity_id, peer.access_epoch, self.lo.organism_id)
        other = self.admit(self.offer_row, observe=True, person=peer)
        args = self.change_args(row, chosen_on=row.outer_day)
        for reference in (row.pk, uuid4()):
            with self.assertRaisesRegex(CourseRefused, r"^Course unavailable\.$"):
                actions.move_expected(**(args | dict(taking=reference, scope=scope)))
        # C1 keeps the membership anchor on rejoin. Model a different returned
        # anchor explicitly, without writing an impossible duplicate membership.
        replacement = copy(row.membership)
        replacement.pk = other.membership_id
        with patch.object(actions, "standing", return_value=replacement):
            with self.assertRaisesRegex(CourseRefused, r"^Course unavailable\.$"):
                actions.move_expected(**args)
        with self.refused("sc_date_actor"):
            models.PersonalExtension.objects.create(
                taking=row, actor=self.actor, membership=other.membership, request=uuid4(),
                decision_on=self.day, prior_phase="EXPECTED", prior_day=row.original_expected,
                chosen_on=row.outer_day)

        def concurrent():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '4s'")
                return actions.move_expected(**(args | dict(scope=scope, taking=other.pk)))
            finally:
                connections.close_all()

        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(actions.observe_education_action(scope=self.learner, csrf_checked=True), 0)
        for query in queries:
            self.assertNotRegex(query["sql"], r"(?i)FOR (NO KEY UPDATE|UPDATE|SHARE|KEY SHARE)|s015_lock_organisms")

        first = {k: v for k, v in args.items() if k != "csrf_checked"}
        with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
            mine = actions._apply(models.PersonalExtension, **first, alias="default", shortening_confirmed=False)
            theirs = pool.submit(concurrent).result(timeout=8)
            self.assertNotEqual(mine.event, theirs.event)
            self.assertEqual(theirs.current.taking, other.pk)
        self.assertEqual(set(models.PersonalExtension.objects.values_list("taking_id", flat=True)), {row.pk, other.pk})

    def cross(self, boundary):
        # Move the test clock only before opening transactions. Let it tick over while blocked.
        self.assertLess(database_now(), boundary, "The action did not start before midnight.")
        tick = Event()
        for _ in range(240):
            if database_now() >= boundary:
                return
            tick.wait(0.05)
        self.fail("The database clock did not reach midnight.")

    def test_wait_into_notice(self):
        """U8-TAKE06. An extension blocked on its learner until notice must redisplay the new dates."""
        row = self.launch(7)
        args = self.change_args(row, chosen_on=row.outer_day)
        held, release = Future(), Event()
        worker = Future()

        def hold():
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid() FROM core_identity WHERE id=%s FOR NO KEY UPDATE",
                                   [self.actor.pk])
                    held.set_result(cursor.fetchone()[0])
                    self.assertTrue(release.wait(20))
            finally:
                connections.close_all()

        def move():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker.set_result(cursor.fetchone()[0])
                return actions.move_expected(**args)
            finally:
                connections.close_all()

        boundary = opening(row.original_expected + timedelta(days=1))
        advance_to(boundary - timedelta(seconds=8))
        with ThreadPoolExecutor(max_workers=2) as pool:
            blocker = pool.submit(hold)
            try:
                owner = held.result(timeout=5)
                waiter = pool.submit(move)
                pid = worker.result(timeout=5)
                with connection.cursor() as cursor:
                    for _ in range(250):
                        cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [owner, pid])
                        if cursor.fetchone()[0]:
                            break
                        if waiter.done():
                            waiter.result()
                            self.fail("The move did not wait for the learner.")
                        wait([waiter], timeout=0.02)
                    else:
                        self.fail("The learner lock was never reached.")
                self.cross(boundary)
            finally:
                release.set()
            blocker.result(timeout=5)
            with self.assertRaisesRegex(CourseRefused, "Course dates have changed"):
                waiter.result(timeout=5)
        self.assertFalse(models.PersonalExtension.objects.exists())

    def test_midnight(self):
        """U8-TAKE07. Midnight after validation reaches the insert guard and returns a dated refusal."""
        row = self.launch()
        boundary = opening(self.day + timedelta(days=2))
        advance_to(boundary - timedelta(seconds=8))
        ready, resume = Event(), Event()

        def pause(execute, sql, params, many, context):
            if sql.startswith('INSERT INTO "core_personalextension"'):
                ready.set()
                self.assertTrue(resume.wait(16))
            return execute(sql, params, many, context)

        def move():
            try:
                with connection.execute_wrapper(pause):
                    actions.move_expected(**self.change_args(row, chosen_on=row.outer_day))
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool, self.assertLogs(actions.__name__, "WARNING") as log:
            waiter = pool.submit(move)
            try:
                self.assertTrue(ready.wait(8))
                self.cross(boundary)
            finally:
                resume.set()
            with self.assertRaisesRegex(CourseRefused, "Course dates have changed"):
                waiter.result(timeout=5)
        self.assertIn("sc_date_midnight", " ".join(log.output))
        self.assertFalse(models.PersonalExtension.objects.exists())

    def test_withdrawals(self):
        """U8-TAKE08. No backdating, repeated key or second withdrawal survives contention."""
        row = self.launch()
        values = dict(taking=row, actor=self.actor, membership=row.membership, cause="LEARNER",
                      decision_on=self.day, prior_phase="EXPECTED", prior_day=row.original_expected)
        create = models.CourseWithdrawal.objects.create
        with self.refused("sc_date_clock"):
            create(**values, request=uuid4(), occurred_at=row.occurred_at, recorded_at=row.occurred_at)
        with self.refused("sc_date_request"):
            create(**values, request=row.request)
        key = uuid4()
        winner, waiting = self.contended_commands(lambda: create(**values, request=key),
                                                   lambda: create(**values, request=uuid4()))
        with self.assertRaises(IntegrityError) as lost:
            waiting.result(timeout=5)
        self.assertEqual(lost.exception.__cause__.diag.constraint_name, "sc_date_stale")
        with self.refused("sc_date_request"):
            create(**values, request=key)
        winner.refresh_from_db()
        self.assertEqual(winner.recorded_at, winner.occurred_at)
        self.assertGreater(winner.occurred_at, row.occurred_at)
        self.assertEqual(models.CourseWithdrawal.objects.count(), 1)
        self.assertEqual(dates.sc_taking_state(row.pk, winner.occurred_at).status, "WITHDRAWN")
