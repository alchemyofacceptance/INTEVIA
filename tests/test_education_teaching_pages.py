"""Teaching pages: a Circle schedules a class, offers to teach and changes dates before opening."""

from datetime import UTC, timedelta
from uuid import uuid4

from core import models
from core.education_pages import address
from django.test import TransactionTestCase
from src.intevia.services import education_scheduling as scheduling
from tests import s015_0021_support as support
from tests import test_education_scheduling as base
from tests.test_uc1_office_page import signed_in


class TeachingPageTests(base.SchedulingFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.release = base.release_plan(self, self.plan, self.empty.reference, self.save.reference)
        self.client = signed_in(self.actor)
        self.where = dict(course=self.placement.course.course_id, circle=self.owner.circle_uuid,
                          group=self.placement.introduced_in.curriculum.curriculum_uuid,
                          release=self.release.reference)
        self.item = models.CourseRelease.objects.get(reference=self.release.reference).items.get().pk
        self.day = support.database_now().astimezone(UTC).date() + timedelta(days=30)

    def url(self, task, **more):
        return address(self.lo.organism_id, task, **(self.where | more))

    def calendar(self, day, **more):
        return {"opens_on": day - timedelta(days=1), "starts_on": day, "ends_on": day,
                f"class_{self.item}_start_day": day, f"class_{self.item}_start_time": "10:00",
                f"class_{self.item}_end_day": day, f"class_{self.item}_end_time": "11:00"} | more

    def send(self, url, action, ticket, **fields):
        return self.client.post(url, dict(do=action, ticket=ticket, **fields))

    def schedule(self, places="12"):
        url = self.url("schedule", educator=self.actor.identity_id, zone="UTC")
        fields = self.calendar(self.day, seat_cap=places, cohort="Spring evening class")
        review = self.send(url, "save", self.client.get(url).context["ticket"], **fields)
        self.assertContains(review, "Check the class schedule")
        self.assertContains(review, 'type="hidden" name="opens_on"')
        self.assertFalse(models.ScheduledCourse.objects.exists(), "A review must not schedule the class.")
        return self.send(url, "confirm", review.context["ticket"], **fields)

    def test_schedule_a_class(self):
        """U8B-T-01. The Educator reviews the class, confirms it and sees it under Teaching and classes."""
        self.assertContains(self.client.get(self.url("teaching")), "No. An Educator leads each class.")
        self.assertEqual(self.schedule().status_code, 303)
        run = models.ScheduledCourse.objects.get()
        self.assertEqual((run.seat_cap, run.cohort_ref, run.starts_on), (12, "Spring evening class", self.day))
        self.assertContains(self.client.get(self.url("teaching")), "Spring evening class")

    def test_a_class_of_one_has_one_place(self):
        """Direction 232. Teaching and classes reads "1 place" for a class of one, not "1 places"."""
        self.schedule(places="1")
        page = self.client.get(self.url("teaching"))
        self.assertContains(page, "1 place")
        self.assertNotContains(page, "1 places")

    def test_offer_and_take_back(self):
        """U8B-T-02. A Circle member offers to teach, sees the offer, and takes it back."""
        url = self.url("offer")
        self.assertEqual(self.send(url, "save", self.client.get(url).context["ticket"], zone="UTC").status_code, 303)
        self.assertContains(self.client.get(self.url("teaching")), "Take back my offer")
        url = self.url("withdraw-offer")
        self.assertEqual(self.send(url, "save", self.client.get(url).context["ticket"]).status_code, 303)
        self.assertFalse(models.CourseTeachingInterest.objects.filter(closed_at__isnull=True).exists())
        self.assertContains(self.client.get(self.url("teaching")), "Offer to teach")

    def test_change_dates_before_opening(self):
        """U8B-T-03. The appointed Educator moves the class to a later day before enrolment opens. Its places stay."""
        self.schedule()
        run = models.ScheduledCourse.objects.get()
        url, later = self.url("edit-class", delivery=run.pk), self.day + timedelta(days=7)
        fields = self.calendar(later, seat_cap="12", zone="UTC")
        review = self.send(url, "save", self.client.get(url).context["ticket"], **fields)
        self.assertContains(review, "Check the class")
        self.assertEqual(self.send(url, "confirm", review.context["ticket"], **fields).status_code, 303)
        run.refresh_from_db()
        self.assertEqual((run.starts_on, run.seat_cap), (later, 12))
        self.assertContains(self.client.get(self.url("class", delivery=run.pk)), "Edit this class")
