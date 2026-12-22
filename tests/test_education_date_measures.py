"""Exercise civil date evidence independently of access and of the reporting route."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase

from core import models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import education_personal_dates as actions
from src.intevia.services import education_taking_dates as dates
from src.intevia.services.clock import database_now
from src.intevia.services.education_calendar import opening
from src.intevia.services.education_circle_authority import CourseRefused, lock_scope
from src.intevia.services.education_releases import revise_collection, seal_release
from src.intevia.services.education_sessions import record_session
from src.intevia.services import education_curriculum_commands as courses
from tests.test_education_date_taking import TakingFixture, historical
from tests.test_education_delivery_data import withdraw
from tests.test_law_acts import add_member
from tests.test_education_scheduling import dated


class MeasureTests(TakingFixture, TransactionTestCase):
    def schedule_class(self, first, last, *, cap=None):
        receipt = seal_release(**self.seal())
        self.release = models.CourseRelease.objects.get(reference=receipt.reference)
        calendar = replace(dated(self.placement, first), opens_on=self.day, ends_on=last)
        run = self.confirm(self.offer(replace(self.plan, calendar=calendar, seat_cap=cap)))
        return models.DeliveryReading.objects.get(delivery_id=run.delivery)

    def catch_up(self):
        return actions.observe_education_action(scope=self.learner, csrf_checked=True)

    def test_delayed(self):
        """U8-MEASURE01. Expiry wins exact ties even when recording fails and has to resume later."""
        row = self.launch(7, observe=False)
        last = row.original_expected + timedelta(days=27)
        end = opening(last + timedelta(days=1))
        self.check_end_ties(row, end)
        advance_to(end + timedelta(days=9))
        before, after = (dates.sc_taking_state(row.pk, cut) for cut in (end - timedelta(microseconds=1), end))
        self.assertEqual((before.status, before.phase, before.latest_on), ("LIVE", "NOTICE", None))
        self.assertEqual((after.status, after.cause, after.end_observed), ("ENDED", "NOTICE", False))
        self.assertFalse(models.CourseDateObservation.objects.exists())
        save = models.CourseDateObservation.save

        def interrupted(observation, *args, **kwargs):
            save(observation, *args, **kwargs)
            if observation.endpoint == "END":
                self.assertEqual(models.CourseDateObservation.objects.filter(taking=row).count(), 2)
                raise RuntimeError("Observation interrupted")

        with patch.object(models.CourseDateObservation, "save", interrupted):
            with self.assertRaisesRegex(RuntimeError, "Observation interrupted"):
                self.catch_up()
        self.assertFalse(models.CourseDateObservation.objects.exists())
        with self.assertRaisesRegex(CourseRefused, "Course unavailable"):
            actions.mark_finished(scope=self.learner, taking=uuid4(), request=uuid4(), prior_phase="NOTICE",
                                  prior_day=row.original_expected, csrf_checked=True, confirmed=True)
        self.assertEqual(self.catch_up(), 0)
        self.assertEqual(models.CourseDateObservation.objects.count(), 2)
        saved = models.CourseDateObservation.objects.get(endpoint="END")
        self.assertEqual((saved.effective_at, saved.actual_on, saved.variance_days, saved.move_count),
                         (end, last, 27, 0))
        self.assertEqual(saved.cause, "NOTICE")
        self.assertGreater(saved.recorded_at, end)
        self.assertEqual(dates.sc_taking_state(row.pk, end), after)
        self.assertTrue(dates.sc_taking_state(row.pk, database_now()).end_observed)

    def test_no_start(self):
        """U8-MEASURE02. A stamped exit preserves teaching. At an exact start tie the fold counts none."""
        rev = self.schedule_class(self.day, self.day + timedelta(days=1))
        with transaction.atomic():
            lock_scope(self.learner, learner=True)
            row = self.admit(rev, observe=False)
            # Recovery needs a real exit with its observations still outstanding.
            with patch.object(actions, "_record_due", return_value=0):
                event = withdraw(row)
        event.refresh_from_db()
        self.assertGreater(event.occurred_at, row.occurred_at)
        advance_to(opening(self.day + timedelta(days=4)))
        self.assertEqual(self.catch_up(), 2)
        terminal = models.CourseDateObservation.objects.get(taking=row, endpoint="END")
        self.assertEqual((terminal.effective_at, terminal.cause, terminal.withdrawn, terminal.teaching_started),
                         (event.occurred_at, "LEARNER", True, True))
        self.assertEqual(terminal.actual_on, self.day)
        self.assertEqual(self.catch_up(), 0)
        # An ordinary second insert cannot set its own clock. Project the acceptance at
        # the real exit instant, retaining that actual withdrawal in the state query.
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT s.* FROM public.core_courseenrolment e
                CROSS JOIN LATERAL public.sc_taking_state(jsonb_populate_record(e,
                    jsonb_build_object('occurred_at', %s::timestamptz, 'recorded_at', %s::timestamptz)), %s) s
                WHERE e.id=%s
            """, [event.occurred_at, event.occurred_at, database_now(), row.pk])
            fields = dict(zip((column.name for column in cursor.description), cursor.fetchone()))
        zero = replace(dates.sc_taking_state(row.pk, database_now()), **fields)
        self.assertEqual((zero.status, zero.actual_start, zero.actual_end), ("WITHDRAWN", None, None))
        evidence = dates.measurements(zero)
        self.assertEqual(list(evidence), ["END"])
        self.assertEqual(evidence["END"]["absent_reason"], "BEFORE_TEACHING")
        self.assertFalse(evidence["END"]["teaching_started"])
        self.assertIsNone(evidence["END"]["variance_days"])
        self.assertIsNone(evidence["END"]["move_count"])

    def test_advance_projection(self):
        """U8-MEASURE03 / D11. An advance withdrawal frees the place and records no teaching time."""
        first = self.day + timedelta(days=5)
        rev = self.schedule_class(first, first + timedelta(days=3), cap=1)
        at = database_now()
        start = opening(first)
        # Keep the exact tie and either side alongside the real, stamped withdrawal below.
        for exit_at in (start - timedelta(days=1), start, start + timedelta(seconds=1)):
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT status, actual_start, actual_end, cause, last_day
                    FROM public.sc_taking_state(jsonb_populate_record(NULL::public.core_courseenrolment,
                        jsonb_build_object('id', %s::uuid, 'delivery_id', %s::uuid,
                          'accepted_release_id', %s::bigint, 'occurred_at', %s::timestamptz,
                          'recorded_at', %s::timestamptz, 'accepted_on', %s::date, 'calendar_zone', 'UTC',
                          'planned_start', %s::date, 'scheduled_last', %s::date,
                          'ended_at', %s::timestamptz, 'end_kind', 'WITHDRAWN')), %s)
                """, [uuid4(), rev.delivery_id, self.release.pk, at, at, self.day, first,
                      rev.delivery.ends_on, exit_at, start + timedelta(days=9)])
                self.assertEqual(cursor.fetchone(), ("WITHDRAWN", start if exit_at > start else None,
                                                      first if exit_at > start else None, "WITHDRAWN",
                                                      exit_at.date()))
        self.assertFalse(models.CourseEnrolment.objects.exists())

        peer = add_member(self.lo)
        row = self.accept(rev)
        original = models.CourseEnrolment.objects.values().get(pk=row.pk)
        self.assertLess(row.occurred_at, start)
        pending = dates.sc_taking_state(row.pk, database_now())
        self.assertEqual((pending.status, pending.actual_start), ("LIVE", None))
        self.assertFalse(models.CourseDateObservation.objects.exists())
        with self.assertRaisesRegex(CourseRefused, r"^This class is full\.$"):
            self.accept(rev, peer)
        # Keep the delayed-observation control independent of the freed seat.
        with patch.object(actions, "_record_due", return_value=0):
            event = withdraw(row)
        event.refresh_from_db()
        self.assertLess(event.occurred_at, start)
        # No Clock move or observation sweep between withdrawal and reuse.
        successor = self.accept(rev, peer)
        self.assertEqual((successor.learner, successor.delivery_id), (peer, row.delivery_id))
        self.assertLess(successor.occurred_at, start)
        self.assertFalse(models.CourseDateObservation.objects.exists())
        advance_to(start + timedelta(days=1))
        self.assertEqual(self.catch_up(), 1)
        self.assertEqual(self.catch_up(), 0)
        state = dates.sc_taking_state(row.pk, database_now())
        self.assertEqual((state.status, state.actual_start, state.actual_end), ("WITHDRAWN", None, None))
        terminal = models.CourseDateObservation.objects.get(taking=row)
        self.assertEqual((terminal.endpoint, terminal.effective_at, terminal.absent_reason, terminal.actual_on,
                          terminal.variance_days, terminal.teaching_started, terminal.withdrawn),
                         ("END", event.occurred_at, "BEFORE_TEACHING", None, None, False, True))
        self.assertEqual(dates.sc_taking_state(successor.pk, database_now()).actual_start, start)
        self.assertEqual(models.CourseEnrolment.objects.values().get(pk=row.pk), original)

    def test_late_class(self):
        """U8-MEASURE04. A late learner keeps the scheduled plan and an absent estimate stays absent."""
        rev = self.schedule_class(self.day, self.day + timedelta(days=5))
        advance_to(opening(self.day + timedelta(days=2)))
        with transaction.atomic():
            lock_scope(self.learner, learner=True)
            row = self.admit(rev, observe=True)
        start = models.CourseDateObservation.objects.get(taking=row)
        self.assertEqual((start.planned_on, start.variance_days, start.effective_at), (self.day, 2, row.occurred_at))
        with self.assertRaisesRegex(CourseRefused, r"^Course unavailable\.$"):
            actions.mark_finished(scope=self.learner, taking=row.pk, request=uuid4(), prior_phase="CLASS",
                                  prior_day=row.scheduled_last, csrf_checked=True, confirmed=True)
        advance_to(opening(self.day + timedelta(days=9)))
        self.assertEqual(self.catch_up(), 1)
        end = models.CourseDateObservation.objects.get(taking=row, endpoint="END")
        self.assertEqual((end.actual_on, end.cause, end.absent_reason), (row.scheduled_last, "SCHEDULED", "NO_ESTIMATE"))
        self.assertIsNone(end.variance_days)

    def test_equal_choice(self):
        """U8-MEASURE05. A final day equal to the notice deadline consumes the choice and freezes one more move."""
        row = self.launch()
        common = dict(scope=self.learner, taking=row.pk, csrf_checked=True)
        expected = row.original_expected
        for length in (1, 4):
            next_day = expected + timedelta(days=length)
            moved = actions.move_expected(**common, request=uuid4(), prior_phase="EXPECTED",
                                          prior_day=expected, chosen_on=next_day)
            expected = next_day
        today = expected + timedelta(days=10)
        advance_to(opening(today))
        state = dates.sc_taking_state(row.pk, database_now())
        self.assertEqual((state.latest_on, state.moves), (today + timedelta(days=27), 2))
        args = dict(common, request=uuid4(), prior_day=expected, prior_phase="NOTICE", chosen_on=state.final_on)
        with self.assertRaisesRegex(CourseRefused, "or an earlier date"):
            actions.choose_final(**(args | dict(chosen_on=state.latest_on + timedelta(days=1))))
        receipt = actions.choose_final(**args)
        self.assertEqual(actions.choose_final(**args), receipt)
        with self.assertRaisesRegex(CourseRefused, "only during notice, once"):
            actions.choose_final(**(args | dict(request=uuid4(), prior_phase="FIXED",
                                                 prior_day=receipt.current.final_on)))
        advance_to(receipt.current.ends_at)
        self.catch_up()
        end = models.CourseDateObservation.objects.get(endpoint="END")
        self.assertEqual((end.move_count, end.planned_on, end.variance_days, end.cause),
                         (3, row.original_expected, 32, "FIXED"))
        self.assertEqual(dates.sc_taking_state(row.pk, moved.occurred_at).moves, 2)
        self.assertEqual(actions.choose_final(**args).current.frozen_moves, 3)

    def check_end_ties(self, row, end):
        with connection.cursor() as cursor:
            # Use the terminal input of the same UNION as stored acts. No historical act is written.
            for cause, status in (("FINISHED", "ENDED"), ("LEARNER", "WITHDRAWN")):
                for offset in (-1, 0, 1):
                    event = end + timedelta(microseconds=offset)
                    cursor.execute("""
                        SELECT s.status, s.cause, s.boundary, s.ends_at FROM public.core_courseenrolment e
                        CROSS JOIN LATERAL public.sc_taking_state(jsonb_populate_record(e, jsonb_build_object(
                            'ended_at', %s::timestamptz, 'end_kind', %s::text)), %s) s WHERE e.id=%s
                    """, [event, cause, end + timedelta(days=1), row.pk])
                    self.assertEqual(cursor.fetchone(), (status, cause, "INSTANT", event) if offset < 0 else
                                     ("ENDED", "NOTICE", "DATED", end))
        advance_to(end)
        for model, extra in ((models.PersonalFinish, {}), (models.CourseWithdrawal, {"cause": "LEARNER"})):
            with self.refused("sc_date_stale"):
                model.objects.create(taking=row, actor=self.actor, membership=row.membership, request=uuid4(),
                                     decision_on=end.date(), prior_phase="NOTICE", prior_day=row.original_expected,
                                     **extra)

    def another_offer(self):
        saved = courses.save_course(scope=self.scope, request=uuid4(), course=uuid4(),
                                    source=self.draft(14)["source"], reason="Another Course")
        self.placement = models.CoursePlacement.objects.get(course__course_id=saved.course)
        self.identity = uuid4()
        self.save = record_session(**self.command())
        self.empty = revise_collection(**self.common(), readings=())
        receipt = seal_release(**self.seal(definition_id=self.placement.course.current_version_id,
                                           opens_on=self.day, available_until=self.day))
        self.release = models.CourseRelease.objects.get(reference=receipt.reference)
        return models.ScheduledCourse.objects.get(starting_release=self.release)

    def test_isolated_plan(self):
        """U8-MEASURE07. A corrupt policy on another Course cannot prevent observation or a healthy move."""
        good = self.launch(observe=False)
        offer = self.another_offer()
        bad = self.admit(offer, observe=False)
        self.assertEqual((bad.policy_source, bad.multiplier), ("DEFAULT", 3))
        with historical(bad, multiplier=2, outer_day=bad.accepted_on + timedelta(days=2 * bad.duration_days)):
            with self.refused("sc_date_request"):
                models.PersonalFinish.objects.create(taking=good, actor=self.actor, membership=good.membership,
                                                     request=bad.request, prior_phase="EXPECTED",
                                                     prior_day=good.original_expected, decision_on=self.day)
            with self.assertLogs(actions.__name__, "WARNING") as log:
                self.assertEqual(self.catch_up(), 1)
            self.assertIn(str(bad.pk), " ".join(log.output))
            self.assertEqual(models.CourseDateObservation.objects.get().taking_id, good.pk)
            args = dict(scope=self.learner, taking=good.pk, prior_phase="EXPECTED", prior_day=good.original_expected,
                        chosen_on=good.outer_day, csrf_checked=True, request=uuid4())
            with self.assertRaisesRegex(CourseRefused, "already records a different change"):
                actions.move_expected(**(args | dict(request=bad.request)))
            self.assertEqual(actions.move_expected(**args).current.expected_on, good.outer_day)
            with self.assertLogs(actions.__name__, "WARNING") as log, self.assertRaisesRegex(CourseRefused, "need review"):
                actions.move_expected(**(args | dict(taking=bad.pk, request=uuid4(), prior_day=bad.original_expected)))
            self.assertIn(str(bad.pk), " ".join(log.output))
            self.assertFalse(models.CourseDateObservation.objects.filter(taking=bad).exists())
            self.assertFalse(models.PersonalExtension.objects.filter(taking=bad).exists())

    def test_observation_conflict(self):
        """U8-MEASURE09. A conflicting start is reported by reference without blocking a sound Course."""
        good = self.launch()
        offer = self.another_offer()
        second = self.admit(offer, observe=False)
        with historical(second, multiplier=2, policy_source="adopted:2",
                        outer_day=second.accepted_on + timedelta(days=2 * second.duration_days)):
            state = dates.sc_taking_state(second.pk, database_now())
            self.assertEqual((state.multiplier, state.policy_source), (2, "adopted:2"))
            self.assertEqual(dates.sc_taking_state(good.pk, database_now()).multiplier, 3)
            fields = dates.measurements(state)["START"]
            fields["definition_reference"] = "conflicting evidence"
            models.CourseDateObservation.objects.create(taking=second, endpoint="START", recorded_at=database_now(), **fields)
            advance_to(state.ends_at)
            with self.assertLogs(actions.__name__, "WARNING") as log:
                result = actions.move_expected(scope=self.learner, taking=good.pk, request=uuid4(),
                                               prior_phase="EXPECTED", prior_day=good.original_expected,
                                               chosen_on=good.outer_day, csrf_checked=True)
            self.assertEqual(result.current.expected_on, good.outer_day)
            self.assertIn(str(second.pk), " ".join(log.output))
            self.assertIn("observation differs", " ".join(log.output))
            self.assertEqual(list(models.CourseDateObservation.objects.filter(taking=second).values_list(
                "definition_reference", flat=True)), ["conflicting evidence"])
            with self.assertRaisesRegex(CourseRefused, "observation differs"):
                actions.mark_finished(scope=self.learner, taking=second.pk, request=uuid4(), confirmed=True,
                                      prior_phase="ENDED", prior_day=second.original_expected, csrf_checked=True)

    def test_legacy(self):
        """U8-MEASURE08. No dates inferred on an unpinned historical input. A past completion remains history."""
        rev = self.schedule_class(self.day, self.day + timedelta(days=1))
        row = self.admit(rev, observe=False)
        with historical(row):
            with self.assertLogs(dates.__name__, "WARNING") as log, self.assertRaisesRegex(CourseRefused, "need review"):
                dates.sc_taking_state(row.pk, database_now())
            self.assertIn("sc_date_plan", " ".join(log.output))
            with self.assertLogs(actions.__name__, "WARNING") as log, self.assertRaisesRegex(CourseRefused, "need review"):
                actions.mark_finished(scope=self.learner, taking=row.pk, request=uuid4(), confirmed=True,
                                      prior_phase="CLASS", prior_day=rev.delivery.ends_on, csrf_checked=True)
            self.assertIn(str(row.pk), " ".join(log.output))
            ended = database_now()
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT s.status, s.phase, s.cause, s.ends_at, s.actual_start, s.actual_end, s.expected_on
                    FROM public.core_courseenrolment e CROSS JOIN LATERAL public.sc_taking_state(
                        jsonb_populate_record(e, jsonb_build_object('recorded_at', NULL, 'ended_at', %s::timestamptz,
                                                                  'end_kind', 'COMPLETED')), %s) s WHERE e.id=%s
                """, [ended, ended, row.pk])
                self.assertEqual(cursor.fetchone(), ("ENDED", "HISTORY", "COMPLETED", ended, None, None, None))
            self.assertEqual(self.catch_up(), 0)
            self.assertFalse(models.CourseDateObservation.objects.exists())
        row.refresh_from_db()
        self.assertIsNotNone(row.recorded_at)
        self.assertIsNone(row.end_kind)
