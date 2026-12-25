"""The Course I am taking: the exact text accepted, its Sessions in order, and the reading signed up for."""
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, TransactionTestCase
from django.urls import resolve, reverse

from core import models
from src.intevia.services import education_my_courses as reads
from tests import test_education_date_taking as taking
from tests.test_law_acts import add_member


class MyCourseReadingTests(taking.TakingFixture, TransactionTestCase):
    def page(self, person, name, *args):
        request = RequestFactory().get(reverse(name, args=args))
        request.user, request.intevia_identity = person.credential, person
        request.resolver_match = resolve(request.path_info)
        response = request.resolver_match.func(request, **request.resolver_match.kwargs)
        return response.status_code, response.content.decode()

    def titles(self, row):
        items = models.CourseReleaseItem.objects.filter(release=row.accepted_release).order_by("position")
        return [item.version.body.title for item in items]

    def test_the_learner_reads_what_they_accepted_with_its_sessions_in_order(self):
        """The page shows the sentence accepted at enrolment and every Session of the accepted release, in its order."""
        row = self.launch()
        status, shown = self.page(self.actor, "my_course", row.pk)
        self.assertEqual(status, 200)
        self.assertIn(row.consent_text, shown)
        places = [shown.index(f">{title}</a>") for title in self.titles(row)]
        self.assertTrue(places and places == sorted(places))

    def test_a_session_opens_for_its_learner_and_for_nobody_else(self):
        """The learner opens Session 1 of their Course; a colleague, and a Session that is not there, get the plain refusal."""
        row = self.launch()
        status, shown = self.page(self.actor, "my_course_session", row.pk, 1)
        self.assertEqual(status, 200)
        self.assertIn(self.titles(row)[0], shown)
        with self.assertLogs("core.my_courses", "WARNING"):
            refused = [self.page(add_member(self.lo), "my_course_session", row.pk, 1),
                       self.page(self.actor, "my_course_session", row.pk, 99), self.page(self.actor, "my_course_session", uuid4(), 1)]
        self.assertEqual([status for status, _ in refused], [404, 404, 404])

    def test_the_reading_is_the_list_signed_up_for(self):
        """The page lists the reading fixed at enrolment, one card each; a document the Library refuses is named as unavailable."""
        row = self.launch()
        card, = reads.my_takings(self.actor)
        fixed = models.DeliveryReadingItem.objects.filter(revision=row.reading_revision).count()
        self.assertEqual(len(reads.signed_reading(card, self.actor.credential)), fixed)
        with patch.object(reads.library, "read_document", return_value=None):
            _, shown = self.page(self.actor, "my_course", row.pk)
        self.assertEqual(shown.count("Document unavailable"), fixed)
        self.assertEqual("This Course has no reading list." in shown, fixed == 0)

    def test_text_that_cannot_be_shown_leaves_the_record_open(self):
        """When the Course text cannot be shown the learner still sees their enrolment, its state and what they accepted."""
        row = self.launch()
        with patch.object(reads, "course_text", return_value=None):
            status, shown = self.page(self.actor, "my_course", row.pk)
        self.assertEqual(status, 200)
        for words in ("Course text unavailable", "You are taking this Course.", row.consent_text):
            self.assertIn(words, shown)
