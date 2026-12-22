"""Witness authenticated scheduling, exact Release choice and atomic teaching copies."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from core import models
from django.db import DatabaseError
from django.test import TransactionTestCase
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import seal_release
from tests import s015_0021_support as support
from tests.test_education_scheduling import SchedulingFixture, dated, menu_offer, peer_offer


class SchedulingTests(SchedulingFixture, TransactionTestCase):
    def test_educator_zone(self):
        """U8-SC-07. The named Educator can make and replay one valid Beta choice."""
        peer, educator, offer = peer_offer(self)
        calendar = replace(offer.plan.calendar, zone="Europe/London")
        with self.assertRaisesRegex(CourseRefused, "Only the appointed", msg="A peer's zone was imposed."):
            self.offer(replace(offer.plan, calendar=calendar))
        own = scheduling.prepare_schedule(scope=educator, plan=replace(offer.plan, calendar=calendar))
        request = uuid4()
        led = self.confirm(own, scope=educator, request=request)
        self.assertEqual(self.confirm(own, scope=educator, request=request), led, "A repeat lost the appointment.")
        menu = menu_offer(self, led.release)
        args = {"scope": educator, "delivery": led.delivery, "request": request, "zone": "Europe/London"}

        def choose(**changes):
            return scheduling.set_class_zone(**(args | changes))

        with self.assertRaisesRegex(CourseRefused, "Only the appointed", msg="The Coordinator chose for a peer."):
            choose(scope=self.scope)
        with self.assertRaisesRegex(CourseRefused, "Course unavailable", msg="A self menu offered a zone."):
            choose(delivery=menu.delivery)
        for zone in ("Not/AZone", "posix/Europe/London", ""):
            with self.subTest(zone=zone), self.assertRaisesRegex(
                CourseRefused, "valid named", msg="An invalid name consumed the one choice."
            ):
                choose(zone=zone)
        self.assertEqual(models.DeliveryZone.objects.count(), 1, "A refusal displaced the original choice.")
        with patch.object(scheduling, "database_now", wraps=support.database_now) as clock:
            first = choose()
            self.assertEqual(clock.call_count, 1, "The zone act needs one Clock cut.")
        self.assertIn("Beta", first.warning, "The non-UTC choice lacked its Beta warning.")
        self.assertEqual(choose(), first, "An identical retry changed the receipt.")
        for bad in (
            replace(educator, epoch=educator.epoch + 1),
            replace(educator, identity=self.actor.identity_id),
            replace(educator, organisation=uuid4()),
        ):
            with self.assertRaises(CourseRefused, msg="A changed security context replayed a zone receipt."):
                choose(scope=bad)
        with (
            patch.object(scheduling, "standing", side_effect=CourseRefused("No standing.")),
            self.assertRaisesRegex(CourseRefused, "No standing", msg="Zone replay skipped host standing."),
        ):
            choose()
        with (
            patch.object(scheduling, "standing", return_value=SimpleNamespace(pk=-1)),
            self.assertRaises(CourseRefused, msg="Zone replay ignored the appointment's membership."),
        ):
            choose()
        with self.assertRaisesRegex(CourseRefused, "different change", msg="Changed replay succeeded."):
            choose(zone="UTC")
        with self.assertRaisesRegex(CourseRefused, "already been chosen", msg="A second choice succeeded."):
            choose(request=uuid4(), zone="UTC")
        row = models.DeliveryZone.objects.get()
        self.assertEqual((row.pk, row.actor, row.enterer, row.occurred_at, row.zone),
                         (first.reference, peer, peer, first.occurred_at, "Europe/London"),
                         "The zone record lost its actor, instant or choice.")

    def test_zone_race(self):
        """U8-SC-08. One dated calendar wins and the waiting writer must review it again."""
        seal_release(**self.seal())
        plan = replace(self.plan, calendar=dated(self.placement, zone="UTC"), seat_cap=2)
        request = uuid4()
        offer = self.offer(plan)
        rival = self.offer(replace(plan, calendar=replace(plan.calendar, zone="Europe/London")))
        receipt, other = self.contended_commands(
            lambda: self.confirm(offer, request=request), lambda: self.confirm(rival, request=request)
        )
        with self.assertRaisesRegex(CourseRefused, "different schedule", msg="Conflicting zones both won."):
            other.result()
        delivery = receipt.delivery
        args = {"scope": self.scope, "delivery": delivery}
        original = scheduling.read_calendar(**args)
        at = original.calendar.opens_on
        first = replace(original.calendar, opens_on=at - timedelta(days=1))
        second = replace(original.calendar, opens_on=at - timedelta(days=2))

        def change(calendar):
            return scheduling.replace_calendar(**args, previous=original, calendar=calendar,
                                               confirmed=True, csrf_checked=True)

        winner, waiter = self.contended_commands(lambda: change(first), lambda: change(second))
        with self.assertRaisesRegex(CourseRefused, "dates have changed", msg="The stale writer displaced UTC."):
            waiter.result()
        self.assertEqual(scheduling.read_calendar(**args), winner, "The winner did not persist.")
        self.assertEqual(winner.calendar, first, "The waiter replaced the opening.")
        self.assertEqual(winner.seat_cap, 2, "An edit changed capacity.")
        self.assertEqual(list(models.ScheduledCourse.objects.values_list("pk", "seat_cap")), [(delivery, 2)],
                         "The race left another run or seat cap.")
        self.assertEqual(self.counts(), (1, 1, 1, 0), "The race duplicated an appointment or teaching copy.")
        self.assertFalse(models.CourseEnrolment.objects.exists(), "Scheduling consumed a learner seat.")
        usage = scheduling.allocation.preview_places(
            self.scope, curriculum=offer.places.curriculum, course=plan.course, action="RELEASE"
        )
        self.assertEqual((offer.places.used, offer.places.proposed, usage.used, usage.proposed),
                         (1, 1, 1, 1), "A losing write charged another Course place.")
        with self.assertRaisesRegex(CourseRefused, "already been chosen", msg="A later zone displaced UTC."):
            scheduling.set_class_zone(**args, request=uuid4(), zone="Europe/London")
        self.assertEqual((models.DeliveryZone.objects.get().zone, offer.warning), ("UTC", ""),
                         "Explicit UTC was lost or received a subscriber warning.")

    def test_implicit_utc(self):
        """U8-SC-12. Default UTC fixes a dated run even without a separate zone receipt."""
        seal_release(**self.seal())
        offer = self.offer()
        self.assertIsNone(offer.plan.calendar.zone, "The fixture must leave UTC implicit.")
        receipt = self.confirm(offer)
        args = {"scope": self.scope, "delivery": receipt.delivery}
        original = scheduling.read_calendar(**args)
        self.assertEqual((original.calendar.zone, offer.warning), ("UTC", ""), "Default UTC was not recorded.")
        for name in ("UTC", "Europe/London"):
            with self.assertRaisesRegex(CourseRefused, "already been chosen", msg="A later choice re-dated UTC."):
                scheduling.set_class_zone(**args, request=uuid4(), zone=name)
        self.assertFalse(models.DeliveryZone.objects.exists(), "Implicit UTC acquired a choice receipt.")
        self.assertEqual(scheduling.read_calendar(**args), original, "A later choice moved a UTC class.")

    def test_utc_alias(self):
        """U8-SC-09. Aliases leave the choice free for explicit UTC on first dating."""
        seal_release(**self.seal())
        request = uuid4()
        calendar = dated(self.placement)

        def choose(zone):
            plan = replace(self.plan, calendar=replace(calendar, zone=zone))
            return self.confirm(self.offer(plan), request=request)

        for name in ("Etc/UTC", "GMT", "Etc/GMT", "Etc/GMT+0", "Etc/Zulu"):
            with self.subTest(zone=name), self.assertRaisesRegex(
                CourseRefused, r"\AThat is UTC\. Choose UTC\.\Z", msg="A UTC alias needs the UTC explanation."
            ):
                choose(name)
        self.assertFalse(models.DeliveryZone.objects.exists(), "An alias used up the one choice.")
        delivery = choose("UTC").delivery
        receipt = scheduling.set_class_zone(scope=self.scope, delivery=delivery, request=request, zone="UTC")
        self.assertEqual((receipt.zone, receipt.warning, models.DeliveryZone.objects.get().pk),
                         ("UTC", "", receipt.reference), "Explicit UTC lost its original receipt.")

    def test_zero_region(self):
        """U8-SC-10. A volunteer alone supplies a real zero-offset region with the Beta warning."""
        peer, educator, base = peer_offer(self)
        zone = "Atlantic/Reykjavik"
        key = uuid4()
        args = {"scope": educator, "course": self.plan.course, "release": base.release,
                    "request": key, "csrf_checked": True}
        interest = scheduling.offer_to_teach(**args, zone=zone)
        with self.assertRaises(CourseRefused, msg="A replay changed the volunteer's choice."):
            scheduling.offer_to_teach(**args, zone="UTC")
        plan = replace(base.plan, interest=interest)
        with self.assertRaisesRegex(CourseRefused, "differs from the teaching offer",
                                    msg="A zone mismatch was treated as a permission failure."):
            self.offer(plan)
        chosen = self.offer(replace(plan, calendar=replace(plan.calendar, zone=zone)))
        delivery = self.confirm(chosen).delivery
        row = models.DeliveryZone.objects.get(appointment__delivery_id=delivery)
        self.assertEqual((row.zone, row.actor, row.enterer), (zone, peer, self.actor),
                         "A Coordinator took credit for the volunteer's choice.")
        self.assertIn("Beta", chosen.warning, "A region must receive the non-UTC choice notice.")
        self.assertEqual(row.appointment.delivery.class_zone, zone, "The zero-offset region was lost.")

    def test_class_errors(self):
        """U8-SC-11. The class command distinguishes bad inputs from a database outage."""
        seal_release(**self.seal())
        delivery = self.confirm(self.offer()).delivery
        for failure in (ValueError, OverflowError, TypeError, DatabaseError):
            technical = failure is DatabaseError
            expected = scheduling.SchedulingUnavailable if technical else CourseRefused
            level = "ERROR" if technical else "WARNING"
            message = "Could not check this class. Please try again." if technical else "Course unavailable."
            with self.subTest(failure=failure):
                with (
                    patch.object(scheduling, "_zone_choice", side_effect=failure("private row marker")),
                    self.assertLogs(scheduling._log, level="WARNING") as logs,
                    self.assertRaises(expected, msg="The class command misclassified a failure.") as caught,
                ):
                    scheduling.set_class_zone(scope=self.scope, delivery=delivery, request=uuid4(), zone="UTC")
                self.assertNotIn("private row marker", " ".join(logs.output), "Raw exception text reached the console.")
                self.assertEqual(str(caught.exception), message, "The class command gave the wrong public message.")
                self.assertEqual(
                    [(entry.levelname, entry.exc_info[0] if entry.exc_info else None) for entry in logs.records],
                    [(level, failure)],
                    "The diagnostic must retain the correct severity and exception information.",
                )
