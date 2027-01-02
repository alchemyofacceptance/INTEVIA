from unittest.mock import patch

from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core import models
from core.education_pages import address
from src.intevia.services import topic_subjects
from tests.test_education_date_taking import TakingFixture
from tests.test_law_acts import add_member
from tests.test_object_discussion import prepare
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class CourseDiscussionTests(TakingFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.taking = self.launch()
        self.org = self.lo.organism_id
        self.key = self.placement.course.course_id
        self.room = [self.org, self.owner.circle_uuid]
        self.params = dict(circle=self.owner.circle_uuid, group=self.placement.introduced_in.curriculum.curriculum_uuid,
                           course=self.key)
        self.client = signed_in(self.actor)
        self.course = address(self.org, "course", **self.params)
        self.page = address(self.org, "release", **self.params, release=self.release.reference)
        self.personal = reverse("my_course", args=[self.taking.pk])

    def test_shared_topic(self):
        """The release, educator and learner pages share one Topic whose link points to the release alone."""
        self.assertContains(self.client.get(self.page), "Nobody has started a Topic about this Course yet.")
        action, data = prepare(self.client, self.personal, self.room, "Which field guide?")
        response = self.client.post(action, data)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.post(action, data).status_code, 303)
        row = models.TopicSubject.objects.get(key=self.key)
        self.assertEqual((row.kind, row.version), ("course", self.release.number))
        url = response["Location"].split("#")[0]
        topic = self.client.get(url)
        self.assertContains(topic, f'About: <a href="{escape(self.page)}">Independent study</a>')
        self.assertNotContains(topic, str(self.taking.pk))
        for address_ in (self.course, self.page, self.personal):
            self.assertContains(self.client.get(address_), "Which field guide?")
        with patch.object(topic_subjects, "course_home", return_value=None):
            self.assertNotContains(self.client.get(url), "discussion-about")
            self.assertEqual(self.client.post(action, data).status_code, 404)

    def test_outside_learner(self):
        """Enrolment alone reveals no discussion heading, count, title, start link or post."""
        action, data = prepare(self.client, self.page, self.room, "Who saw the owl?")
        response = self.client.post(action, data)
        self.assertEqual(response.status_code, 303)
        peer = add_member(self.lo)
        other = self.admit(self.offer_row, observe=True, person=peer)
        client = signed_in(peer)
        page = client.get(reverse("my_course", args=[other.pk]))
        self.assertContains(page, "Independent study")
        for words in ('id="discussion"', "Who saw the owl?", "No replies yet", "Start a Topic about this Course", data["markdown"]):
            self.assertNotContains(page, words)
        self.assertEqual(client.get(response["Location"].split("#")[0]).status_code, 404)
        self.assertEqual(client.get(self.client.get(self.page).context["talk"]["start"]).status_code, 404)

    def test_working_course(self):
        """The Circle can start from its working Course and a failed Topic list leaves the Course readable."""
        action, data = prepare(self.client, self.course, self.room, "Can we add a map?")
        response = self.client.post(action, data)
        self.assertEqual(response.status_code, 303)
        self.assertContains(self.client.get(response["Location"].split("#")[0]), escape(self.course))
        self.assertContains(self.client.get(self.page), "Can we add a map?")
        with patch.object(topic_subjects, "topics", side_effect=DatabaseError):
            page = self.client.get(self.personal)
            self.assertContains(page, "Independent study")
            self.assertContains(page, "The discussion about this Course could not be read just now.")
