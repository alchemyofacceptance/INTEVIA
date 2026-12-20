"""Witness authenticated scheduling, exact Release choice and atomic teaching copies."""

from dataclasses import replace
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
from tests.test_education_scheduling import SchedulingFixture, menu_offer, peer_offer


class SchedulingTests(SchedulingFixture, TransactionTestCase):
    def test_educator_zone(self):
        """U8-SC-07. The named Educator can make and replay one valid Beta choice."""
        peer, educator, offer = peer_offer(self)
        led = self.confirm(offer)
        menu = self.confirm(menu_offer(self, led.release))
        args = {"scope": educator, "delivery": led.delivery, "request": uuid4(), "zone": "Europe/London"}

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
        self.assertFalse(models.DeliveryZone.objects.exists(), "A refusal displaced implicit UTC.")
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
        """U8-SC-08. Explicit UTC wins once even against a waiting non-UTC choice."""
        seal_release(**self.seal())
        delivery = self.confirm(self.offer()).delivery

        def choose(zone):
            return scheduling.set_class_zone(scope=self.scope, delivery=delivery, request=uuid4(), zone=zone)

        first, other = self.contended_commands(lambda: choose("UTC"), lambda: choose("Europe/London"))
        with self.assertRaisesRegex(CourseRefused, "already been chosen", msg="The waiter displaced UTC."):
            other.result()
        self.assertEqual((first.zone, first.warning, models.DeliveryZone.objects.get().pk),
                         ("UTC", "", first.reference), "Explicit UTC was lost or received a subscriber warning.")

    def test_utc_alias(self):
        """U8-SC-09. UTC aliases leave the single choice available for explicit UTC without a warning."""
        seal_release(**self.seal())
        delivery = self.confirm(self.offer()).delivery
        request = uuid4()

        def choose(zone):
            return scheduling.set_class_zone(scope=self.scope, delivery=delivery, request=request, zone=zone)

        for name in ("Etc/UTC", "GMT", "Etc/GMT", "Etc/GMT+0", "Etc/Zulu"):
            with self.subTest(zone=name), self.assertRaisesRegex(
                CourseRefused, r"\AThat is UTC\. Choose UTC\.\Z", msg="A UTC alias needs the UTC explanation."
            ):
                choose(name)
        self.assertFalse(models.DeliveryZone.objects.exists(), "An alias used up the one choice.")
        receipt = choose("UTC")
        self.assertEqual(
            (receipt.zone, receipt.warning, models.DeliveryZone.objects.get().pk),
            ("UTC", "", receipt.reference),
            "The same request must still be able to choose UTC without a warning.",
        )

    def test_zero_region(self):
        """U8-SC-10. A real regional zone with zero offset today retains its identity and warning."""
        seal_release(**self.seal())
        delivery = self.confirm(self.offer()).delivery
        zone = "Atlantic/Reykjavik"
        result = scheduling.set_class_zone(scope=self.scope, delivery=delivery, request=uuid4(), zone=zone)
        self.assertEqual(
            (result.zone, models.DeliveryZone.objects.get(pk=result.reference).zone),
            (zone, zone),
            "Both the command and the trigger must accept the regional name.",
        )
        self.assertIn("Beta", result.warning, "A region must receive the non-UTC choice notice.")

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
                    patch.object(scheduling, "_zone_choice", side_effect=failure),
                    self.assertLogs(scheduling._log, level="WARNING") as logs,
                    self.assertRaises(expected, msg="The class command misclassified a failure.") as caught,
                ):
                    scheduling.set_class_zone(scope=self.scope, delivery=delivery, request=uuid4(), zone="UTC")
                self.assertEqual(str(caught.exception), message, "The class command gave the wrong public message.")
                self.assertEqual(
                    [(entry.levelname, entry.exc_info[0] if entry.exc_info else None) for entry in logs.records],
                    [(level, failure)],
                    "The diagnostic must retain the correct severity and exception information.",
                )
