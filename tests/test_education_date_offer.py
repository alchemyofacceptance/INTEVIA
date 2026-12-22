"""Check one-run teaching interest and the self-led offer bound to a release."""

from dataclasses import replace
from datetime import date, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import SimpleTestCase, TransactionTestCase

from core import models
from src.intevia.services import circle_commands
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services import education_admission as admission
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope
from src.intevia.services.education_delivery_mode import availability
from src.intevia.services.education_releases import seal_release
from tests import test_education_curriculum as curriculum
from tests import test_education_reading_list as reading_lists
from tests.circle_reason_support import REASON
from tests.test_education_date_release import AvailabilityFixture
from tests.test_education_scheduling import dated


class CourseDateTests(AvailabilityFixture, TransactionTestCase):
    def test_d03(self):
        """U8-DATES-D03. A volunteer's retractable interest can appoint them once but gives no scheduling power."""
        volunteer = reading_lists.ReadingListTests.colleague(self)
        peer = reading_lists.ReadingListTests.colleague(self)
        release = seal_release(**self.seal())
        target = {"course": self.plan.course, "release": release.reference}
        offer = dict(target, scope=volunteer, csrf_checked=True)
        key = uuid4()
        first = scheduling.offer_to_teach(**offer, request=key)
        self.assertEqual(scheduling.offer_to_teach(**offer, request=key), first,
                         "A repeat created a second expression of interest.")
        another = uuid4()
        self.assertEqual(scheduling.offer_to_teach(**offer, request=another), first,
                         "A second key created a competing offer.")
        self.assertFalse(scheduling.teaching_interests(**target, scope=peer),
                         "A peer saw another volunteer's interest.")
        self.assertEqual(scheduling.teaching_interests(**target, scope=volunteer)[0].reference, first,
                         "The volunteer cannot see their interest.")
        plan = replace(self.plan, educator=volunteer.identity, interest=first, calendar=dated(self.placement))
        with self.assertRaises(CourseRefused, msg="An expression of interest conferred scheduling power."):
            scheduling.prepare_schedule(scope=volunteer, plan=replace(plan, interest=None))
        pending = self.offer(plan)
        scheduling.retract_interest(**offer, reference=first)
        with self.assertRaisesRegex(CourseRefused, "no longer current", msg="A second key reopened the offer."):
            scheduling.offer_to_teach(**offer, request=another)
        with self.assertRaises(CourseRefused, msg="An already retracted offer was used."):
            self.confirm(pending)
        curriculum.co_coordinator(self.scope, peer)
        second = scheduling.offer_to_teach(**offer, request=uuid4())
        accepted_key = uuid4()
        self.assertEqual(scheduling.offer_to_teach(**offer, request=accepted_key), second,
                         "A second request lost the active offer.")
        other = scheduling.teaching_interests(**target, scope=peer)
        self.assertEqual([item.reference for item in other], [second], "The second Coordinator saw stale interest.")
        plan = replace(plan, interest=second)
        one = self.offer(plan)
        two = scheduling.prepare_schedule(scope=peer, plan=plan)
        request = uuid4()
        result, waiter = self.contended_commands(lambda: self.confirm(one, request=request),
                                                lambda: self.confirm(two, scope=peer))
        with self.assertRaisesRegex(CourseRefused, "no longer current", msg="The same offer won twice."):
            waiter.result()
        self.assertEqual(self.confirm(one, request=request), result, "The winning request did not replay.")
        with self.assertRaisesRegex(CourseRefused, "no longer current", msg="An accepted offer reopened."):
            scheduling.offer_to_teach(**offer, request=accepted_key)
        entry = models.CourseTeachingInterest.objects.get(pk=second)
        self.assertEqual((entry.appointment.delivery_id, entry.appointment.educator.identity_id,
                          entry.release.definition.detail.educator), (result.delivery, volunteer.identity, self.actor),
                         "Consumption changed the nominee or lost the appointment.")
        self.assertFalse(scheduling.teaching_interests(**target, scope=self.scope), "Used interest still appears.")
        self.assertEqual(self.counts(), (1, 1, 1, 0), "Contention created more than one run.")

    def test_d06(self):
        """U8-DATES-D06. A rejoiner may replace or withdraw a prior offer without inheriting it."""
        volunteer = reading_lists.ReadingListTests.colleague(self)
        target = {"course": self.plan.course, "release": seal_release(**self.seal()).reference}
        args = dict(target, scope=volunteer, csrf_checked=True)
        key = uuid4()
        ref = scheduling.offer_to_teach(**args, request=key)
        record = models.CourseTeachingInterest.objects.get(pk=ref)
        ctx = {"organism_uuid": self.lo.organism_id, "circle_uuid": self.owner.circle_uuid}
        circle_commands.leave(**ctx, credential=volunteer.credential, participation_uuid=record.participation,
                              confirmed=True, request_uuid=uuid4())
        with self.assertRaises(CourseRefused, msg="A former participant retained access."):
            scheduling.retract_interest(**args, reference=ref)
        join = circle_commands.request_place(
            **ctx, credential=volunteer.credential, membership_uuid=record.membership.membership_uuid,
            request_uuid=uuid4(), consent="Participate in this Circle", join_message=REASON)
        circle_commands.admit(**ctx, credential=self.actor.credential, request_uuid=join.request_uuid)
        self.assertFalse(scheduling.teaching_interests(**target, scope=self.scope),
                         "A new participation inherited a stale offer.")
        with self.assertRaises(CourseRefused, msg="Rejoining revived an earlier request."):
            scheduling.offer_to_teach(**args, request=key)
        with self.assertRaises(CourseRefused, msg="A Coordinator retracted someone else's offer."):
            scheduling.retract_interest(**target, scope=self.scope, csrf_checked=True, reference=ref)
        with transaction.atomic():
            fresh_key = uuid4()
            fresh = scheduling.offer_to_teach(**args, request=fresh_key)
            record.refresh_from_db()
            replacement = models.CourseTeachingInterest.objects.get(pk=fresh)
            self.assertIsNotNone(record.closed_at, "The new offer left a stale interest open.")
            self.assertNotEqual(replacement.participation, record.participation,
                                "The new offer inherited the earlier participation.")
            self.assertIsNone(replacement.closed_at, "The replacement was already closed.")
            for request, expected in ((key, ref), (fresh_key, fresh)):
                self.assertEqual(models.CourseTeachingRequest.objects.get(request=request).interest_id, expected,
                                 "Supersession rebound an existing request.")
            self.assertEqual([x.reference for x in scheduling.teaching_interests(**target, scope=self.scope)],
                             [fresh], "A stale offer leaked into the current list.")
            transaction.set_rollback(True)
        self.assertEqual(scheduling.retract_interest(**args, reference=ref), ref,
                         "A returning member could not withdraw their own stale offer.")
        record.refresh_from_db()
        self.assertIsNotNone(record.closed_at, "Withdrawal left the old participation open.")

    def test_d07(self):
        """U8-DATES-D07. Lost authority blocks the offer, withdrawal or disclosure after a wait or query."""
        args = {"scope": self.scope, "course": self.plan.course, "release": seal_release(**self.seal()).reference,
                "request": uuid4(), "csrf_checked": True}
        authority = scheduling._authority
        events = []

        def trace(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "core_courseteachinginterest" in sql and "FOR UPDATE" in sql:
                events.append("locked")
            if "INSERT INTO" in sql and "core_courseteaching" in sql:
                events.append("inserted")
            if 'UPDATE "core_courseteachinginterest"' in sql:
                events.append("updated")
            if 'FROM "core_courseteachinginterest"' in sql and "ORDER BY" in sql and "FOR UPDATE" not in sql:
                events.append("listed")
            return result

        def changed(*values):
            result = authority(*values)
            if boundary in events:
                raise CourseRefused("Authority changed after " + boundary)
            return result

        for boundary in ("locked", "inserted"):
            events.clear()
            with (
                connection.execute_wrapper(trace),
                patch.object(scheduling, "_authority", side_effect=changed),
                self.assertRaisesRegex(CourseRefused, "Authority changed after " + boundary,
                                       msg="A stale offer was committed."),
            ):
                scheduling.offer_to_teach(**args)
            if boundary == "locked":
                self.assertNotIn("inserted", events, "The writer used its pre-lock authority.")
            self.assertFalse(models.CourseTeachingInterest.objects.exists(), "A refused offer survived.")
            self.assertFalse(models.CourseTeachingRequest.objects.exists(), "A refused request survived.")

        ref = scheduling.offer_to_teach(**args)
        target = {key: args[key] for key in ("scope", "course", "release")}
        for boundary in ("updated", "listed"):
            events.clear()
            with (
                connection.execute_wrapper(trace),
                patch.object(scheduling, "_authority", side_effect=changed),
                self.assertRaisesRegex(CourseRefused, "Authority changed after " + boundary,
                                       msg="The final authority check was lost."),
            ):
                if boundary == "updated":
                    scheduling.retract_interest(**target, reference=ref, csrf_checked=True)
                else:
                    scheduling.teaching_interests(**target)
            self.assertIsNone(models.CourseTeachingInterest.objects.get(pk=ref).closed_at,
                              "A refused withdrawal closed the offer.")

    def test_d04(self):
        """U8-DATES-D04. A self-led release opens for taking without any scheduled teaching."""
        opening = date(2027, 1, 1)
        last = date(2027, 2, 1)
        unestimated = self.draft(None)
        missing = self.version(unestimated)
        with self.assertRaisesRegex(CourseRefused, "different Course change", msg="An append retry added days."):
            self.version(unestimated | {"source": replace(unestimated["source"], estimated_duration_days=21)})
        with (
            self.assertLogs("src.intevia.services.education_delivery_mode", "WARNING") as refused,
            self.assertRaises(CourseRefused, msg="Self-led publication inferred a missing estimate."),
        ):
            seal_release(**self.seal(definition_id=missing.pk, opens_on=opening))
        self.assertIn("Course release refused", refused.output[0], "The cause lost the release operation.")
        version = self.version(self.draft(21))
        args = self.seal(definition_id=version.pk, opens_on=opening, available_until=last)
        for start, end in ((None, None), (last, opening)):
            with self.assertRaises(CourseRefused, msg="Invalid self availability was published."):
                seal_release(**dict(args, opens_on=start, available_until=end))
        for gap in (0, 20):
            with self.assertRaisesRegex(CourseRefused, "fits the calendar",
                                        msg="The last permitted start overflowed."):
                seal_release(**dict(args, available_until=date.max - timedelta(days=gap)))
        # Exercise both sides of the exact boundary without repeating the release transaction.
        edge = date.max - timedelta(days=21)
        for start, end in ((opening, edge), (edge, None), (date.max, None)):
            with self.assertRaisesRegex(CourseRefused, "fits the calendar",
                                        msg="The last day must leave space for an exclusive boundary."):
                availability(version.detail, start, end)
        safe = date.max - timedelta(days=22)
        for start, end in ((opening, safe), (safe, None)):
            self.assertEqual(availability(version.detail, start, end),
                             (21, start.isoformat(), end.isoformat() if end else None),
                             "The last safe start was changed or refused.")
        self.assertFalse(models.CourseRelease.objects.exists(), "A failed release left visible material.")
        def cannot_start(offer):
            learner = LearnerScope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                                   self.lo.organism_id)
            check = admission.Proposal(self.plan.course, offer.starting_release.reference, offer.pk,
                                       self.owner.circle_uuid, offer.starting_release.collection.reference,
                                       admission.CONSENT, uuid4())
            with transaction.atomic(), self.assertLogs(admission.__name__, "WARNING"), self.assertRaises(
                    CourseRefused) as error:
                admission.check_place(scope=learner, proposal=check)
            self.assertNotIn("not opened", str(error.exception))
            self.assertNotIn("has closed", str(error.exception))

        with transaction.atomic():
            pending = seal_release(**args)
            cannot_start(models.ScheduledCourse.objects.get(starting_release__reference=pending.reference))
            self.assertTrue(models.ScheduledCourse.objects.filter(
                starting_release__reference=pending.reference, opens_on=opening).exists(),
                "The self menu was deferred beyond the release transaction.")
            self.assertIsNone(scheduling.current_availability(self.placement, pending.reference),
                              "An unfinished seal became available.")
            transaction.set_rollback(True)
        self.assertFalse(models.CourseRelease.objects.exists(), "The abandoned release survived.")
        self.assertEqual(self.counts(), (0, 0, 0, 0), "The abandoned menu survived.")
        receipt = seal_release(**args)
        self.assertEqual(seal_release(**args), receipt, "The exact self release could not be repeated.")
        with self.assertRaises(CourseRefused, msg="A changed closing date replayed the old release."):
            seal_release(**dict(args, available_until=None))
        menu = scheduling.current_availability(self.placement, receipt.reference)
        self.assertIsNotNone(menu, "Publication did not create an offer.")
        load = models.CourseVersionDetail.from_db

        def changed_estimate(*fields):
            detail = load(*fields)
            detail.estimated_duration_days = days
            return detail

        for days in (-1, 0, None):
            with (
                patch.object(models.CourseVersionDetail, "from_db", side_effect=changed_estimate),
                self.assertRaisesRegex(CourseRefused, "dates need review", msg="A bad estimate reached the menu."),
            ):
                scheduling.current_availability(self.placement, receipt.reference)

        read = models.ScheduledCourse.from_db

        def changed_dates(*fields):
            row = read(*fields)
            row.opens_on, row.available_until = start, end
            return row

        overflow = date.max - timedelta(days=21)
        for start, end in ((last, opening), (opening, date.max), (opening, overflow), (overflow, None),
                           (date.max, None)):
            with (
                patch.object(models.ScheduledCourse, "from_db", side_effect=changed_dates),
                self.assertLogs(scheduling.__name__, "WARNING") as warning,
                self.assertRaisesRegex(CourseRefused, "dates need review", msg="Impossible stored dates were inferred."),
            ):
                scheduling.current_availability(self.placement, receipt.reference)
            self.assertIn("Preserve the record for Governor review.", warning.output[0],
                          "A bad stored calendar had no review warning.")
        self.assertEqual((menu.opens_on, menu.available_until, menu.calendar_zone, menu.starts_at,
                          menu.ends_at, menu.release_policy), (opening, last, "UTC", None, None, "PINNED"),
                         "Availability was stored as a teaching window or lost its release.")
        with self.assertRaises(CourseRefused, msg="Self availability allowed a separate schedule."):
            self.offer(self.menu)
        second = seal_release(**dict(args, opens_on=date(2027, 3, 1), available_until=None,
                                     request=uuid4(), previous=receipt.reference))
        self.assertIsNone(scheduling.current_availability(self.placement, receipt.reference),
                          "A later opening left the old offer available.")
        cannot_start(menu)
        fresh = scheduling.current_availability(self.placement, second.reference)
        self.assertIsNone(fresh.available_until, "An unbounded menu inherited the previous closing day.")
        menu.refresh_from_db()
        self.assertEqual(menu.available_until, last, "Supersession rewrote the earlier terms.")
        self.assertEqual(self.counts(), (2, 0, 0, 0), "A self release created teaching records.")

    def test_active_request_release(self):
        """U8-INT01. Reusing a live key across releases names the conflict and changes no interest."""
        first = seal_release(**self.seal()).reference
        key = uuid4()
        args = dict(scope=self.scope, course=self.plan.course, csrf_checked=True, request=key)
        old_key = uuid4()
        target = dict(scope=self.scope, course=self.plan.course, csrf_checked=True, release=first)
        old = scheduling.offer_to_teach(**target, request=old_key, zone="Europe/London")
        scheduling.retract_interest(**target, reference=old)
        original = scheduling.offer_to_teach(**args, release=first, zone="UTC")
        for retry, cause in (
            (old_key, "This offer is no longer current."),
            (key, "This request names a different time zone."),
            (uuid4(), "Withdraw your current offer before choosing another time zone."),
        ):
            with self.assertRaises(CourseRefused) as failure:
                scheduling.offer_to_teach(**target, request=retry, zone="Europe/London")
            self.assertEqual(str(failure.exception), cause, "The reply suggested the wrong recovery.")
        self.assertEqual(scheduling.offer_to_teach(**args, release=first, zone="UTC"), original,
                         "Retry no longer reached the live offer.")
        second = seal_release(**self.seal(previous=first)).reference
        with self.assertRaisesRegex(CourseRefused, r"^This request names a different release\.$",
                                    msg="The active key was accepted or reported as closed."):
            scheduling.offer_to_teach(**args, release=second)
        with self.assertRaisesRegex(CourseRefused, r"^This request names a different release\.$"):
            scheduling.offer_to_teach(**(target | {"release": second}), request=old_key, zone="Europe/London")
        self.assertEqual(models.CourseTeachingRequest.objects.count(), 2, "A failed retry bound a new request.")
        self.assertEqual(models.CourseTeachingInterest.objects.get(closed_at=None).pk, original,
                         "A competing interest was created.")
        bound = models.CourseTeachingRequest.objects.select_related("interest").get(request=key)
        self.assertEqual((bound.interest_id, bound.interest.closed_at), (original, None),
                         "The refusal displaced or closed the first interest.")


class SchedulingErrorTests(SimpleTestCase):
    def test_unmapped_failure(self):
        """U8-INT02. An unlisted scheduling action keeps a safe refusal and a traceable cause."""
        with patch.object(scheduling, "_schedule", side_effect=DatabaseError("private detail")), \
                self.assertLogs(scheduling.__name__, "ERROR") as logged, \
                self.assertRaisesRegex(scheduling.SchedulingUnavailable, "complete this Course operation") as user:
            scheduling._run("unmapped")
        self.assertRegex(logged.output[0], r"unmapped failed \[[a-f0-9-]{36}\] DatabaseError",
                         "The database error lost its correlation.")
        self.assertNotIn("private detail", str(user.exception), "Private text reached the user.")
        self.assertNotIn("private detail", logged.output[0], "The database payload appeared in a refusal.")
