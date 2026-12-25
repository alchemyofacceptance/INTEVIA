"""Enrolment pages: a member finds a Course, reviews it and enrols by pressing a button."""

from datetime import timedelta

from core import models
from core.education_pages import address
from django.test import TransactionTestCase
from django.urls import reverse
from src.intevia.services import education_admission as admission
from tests import test_education_date_admission as bookings
from tests.test_education_date_taking import TakingFixture
from tests.test_uc1_office_page import signed_in


class EnrolmentPageTests(TakingFixture, TransactionTestCase):
    led = bookings.AdmissionTests.led

    def setUp(self):
        super().setUp()
        self.client = signed_in(self.actor)
        self.org = self.lo.organism_id

    def page(self, offered):
        return address(self.org, "enrol", offer=offered.delivery)

    def enrol(self, offered):
        url = self.page(offered)
        review = self.client.get(url)
        self.assertContains(review, admission.CONSENT)
        self.assertContains(review, "Custom course evaluations come in INTEVIA v1.1.")
        return self.client.post(url, dict(do="save", ticket=review.context["ticket"]))

    def test_find_and_enrol(self):
        """U8B-E-01. A member finds the class, reviews it and enrols by pressing one button."""
        _, offered = self.led()
        name = self.release.definition.course_name
        self.assertContains(self.client.get(address(self.org, "join")), name)
        self.assertEqual(self.enrol(offered).status_code, 303)
        row = models.CourseEnrolment.objects.get()
        self.assertEqual((row.learner, row.consent_text), (self.actor, "This Course ends with one evaluation question."))

    def test_before_opening(self):
        """U8B-E-02. Before the opening day the page says when enrolment opens and offers no Enrol button."""
        _, offered = self.led(first=self.day + timedelta(days=3), opens=self.day + timedelta(days=1))
        with self.assertLogs(admission.__name__, "WARNING"):
            page = self.client.get(self.page(offered))
        self.assertContains(page, "Enrolment opens on")
        self.assertNotContains(page, "Enrol on this Course")

    def test_second_visit(self):
        """U8B-E-03. Someone who already has a place is told so and cannot enrol twice."""
        _, offered = self.led(cap=2)
        self.enrol(offered)
        with self.assertLogs(admission.__name__, "WARNING"):
            page = self.client.get(self.page(offered))
        self.assertContains(page, "You already have a place on this Course")
        self.assertEqual(models.CourseEnrolment.objects.count(), 1)

    def test_the_reading_changed_while_the_page_was_open(self):
        """Direction 202. The Educator changes the reading list after the learner opened the page. The press enrols nobody: the page comes back with one notice and the list as it is now. The next press enrols on that list."""
        revision, offered = self.led(cap=2)
        url = self.page(offered)
        review = self.client.get(url)
        newer = self.revision_for(revision.delivery, predecessor=revision, size=0)
        with self.assertLogs(admission.__name__, "WARNING"):
            back = self.client.post(url, dict(do="save", ticket=review.context["ticket"]))
        self.assertContains(back, "The reading for this Course changed while you were on this page.")
        self.assertContains(back, "Please check it, then enrol.")
        self.assertNotContains(back, "Nothing was saved")
        self.assertEqual(models.CourseEnrolment.objects.count(), 0, "Nobody is enrolled on a list the page did not show.")
        self.assertEqual(self.client.post(url, dict(do="save", ticket=back.context["ticket"])).status_code, 303)
        self.assertEqual(models.CourseEnrolment.objects.get().reading_revision_id, newer.pk)

    def test_a_second_press_after_a_place_was_given_opens_that_place(self):
        """Direction 202. The learner enrols, the reading then changes, and the same page is pressed again. It opens the place that stands and never says that nothing was saved."""
        revision, offered = self.led(cap=2)
        url = self.page(offered)
        review = self.client.get(url)
        press = dict(do="save", ticket=review.context["ticket"])
        self.assertEqual(self.client.post(url, press).status_code, 303)
        place = models.CourseEnrolment.objects.get()
        self.revision_for(revision.delivery, predecessor=revision, size=0)
        again = self.client.post(url, press)
        self.assertEqual((again.status_code, again["Location"]), (303, reverse("my_course", args=[place.pk])))
        self.assertEqual(models.CourseEnrolment.objects.count(), 1)

    def test_the_list_of_courses_says_how_many_places_the_class_has(self):
        """Direction 202. A class of one reads "1 place in this class", not "1 places"."""
        self.led(cap=1)
        listing = self.client.get(address(self.org, "join"))
        self.assertContains(listing, "1 place in this class")
        self.assertNotContains(listing, "1 places")
