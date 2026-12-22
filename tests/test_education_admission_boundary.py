"""Check the grant and the day again on the booking path."""

from datetime import timedelta
from unittest.mock import patch

from django.test import TransactionTestCase

from core import models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import education_admission as admission
from src.intevia.services import education_authority as authority
from src.intevia.services.clock import database_now
from src.intevia.services.education_calendar import opening
from tests import test_education_date_admission as bookings
from tests.test_education_date_taking import TakingFixture


class AdmissionBoundaryTests(TakingFixture, TransactionTestCase):
    led = bookings.AdmissionTests.led
    book = bookings.AdmissionTests.book
    check = bookings.AdmissionTests.check
    refused_booking = bookings.AdmissionTests.refused_booking

    def test_package(self):
        """An operating Circle's Beta grant no longer suffices when the organisation returns to Free."""
        _, offered = self.led()
        state = authority._read(self.lo, database_now())
        grant = state["grants"][str(self.owner.circle_uuid)]
        self.assertTrue(grant["operating"])
        # Project a Beta grant surviving the switch to Free. Only the package changes between checks.
        grant["tier"] = "BETA"
        with patch.object(authority, "_read", return_value=state):
            state["package"] = dict(tier="BETA", entitlement=None)
            self.assertEqual(self.check(offered).run.pk, offered.delivery)
            state["package"] = dict(tier="FREE", entitlement=None)
            self.refused_booking(offered, "This Course is unavailable. Check the offer again.")
        self.assertFalse(models.CourseEnrolment.objects.exists())

    def test_midnight(self):
        """The insert guard rejects yesterday's checked day and the learner can retry today."""
        _, offered = self.led()
        before = self.check(offered).dates
        advance_to(opening(self.day + timedelta(days=1)))
        with patch.object(admission, "_dates", return_value=before):
            self.refused_booking(offered, "We could not check this place. Try again.")
        self.assertFalse(models.CourseEnrolment.objects.exists())
        self.book(offered)
        self.assertEqual(models.CourseEnrolment.objects.get().accepted_on, self.day + timedelta(days=1))
