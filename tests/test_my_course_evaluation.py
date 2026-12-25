"""The one evaluation question: asked when a Course has ended, answered once, and never changed."""
from uuid import uuid4

from django.test import RequestFactory, TransactionTestCase
from django.urls import resolve, reverse

from core import models
from src.intevia.services import education_my_courses as reads
from src.intevia.services import education_personal_dates as actions
from tests import test_education_date_taking as taking
from tests.test_law_acts import add_member


class MyCourseEvaluationTests(taking.TakingFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.row = self.launch()

    def open(self, name, person=None, answer=None):
        person, factory, address = person or self.actor, RequestFactory(), reverse(name, args=[self.row.pk])
        # The page's own form sends the Circle it named as able to read the answer.
        request = factory.get(address) if answer is None else factory.post(
            address, {"answer": answer, "readers": str(self.owner.circle_uuid)})
        request.user, request.intevia_identity, request._dont_enforce_csrf_checks = person.credential, person, True
        request.resolver_match = resolve(request.path_info)
        response = request.resolver_match.func(request, **request.resolver_match.kwargs)
        return response.status_code, response.content.decode()

    def finish(self):
        state = reads.my_takings(self.actor)[0].state
        actions.mark_finished(scope=self.learner, taking=self.row.pk, request=uuid4(), prior_phase=state.phase,
                              prior_day=state.prior_day, confirmed=True, csrf_checked=True)

    def test_the_question_waits_until_the_course_has_ended(self):
        """While the Course is live the learner is not asked, and an answer sent early is refused and not kept."""
        self.assertNotIn("Answer the question", self.open("my_course")[1])
        with self.assertLogs("core.my_courses", "WARNING"):
            status, shown = self.open("my_course_evaluation", answer="Too early.")
        self.assertEqual(status, 400)
        self.assertIn("You can answer once your Course has ended.", shown)
        self.assertFalse(models.CourseFeedback.objects.exists())

    def test_the_warning_stands_beside_submit(self):
        """A learner who has finished sees the question with the plain warning that an answer can't be edited later."""
        self.finish()
        self.assertIn("Answer the question", self.open("my_course")[1])
        shown = self.open("my_course_evaluation")[1]
        for words in (reads.QUESTION, "Once you submit your answer, you can’t edit it later.", "Submit my answer"):
            self.assertIn(words, shown)

    def test_an_answer_is_kept_once_and_shown_back_unchanged(self):
        """The first answer is kept and shown on the Course page; a second answer is refused and the first one stays."""
        self.finish()
        self.assertEqual(self.open("my_course_evaluation", answer="  The first example helped.  ")[0], 302)
        self.assertIn("The first example helped.", self.open("my_course")[1])
        with self.assertLogs("core.my_courses", "WARNING"):
            status, shown = self.open("my_course_evaluation", answer="Another answer.")
        self.assertEqual(status, 400)
        self.assertIn("You have already submitted your answer.", shown)
        self.assertEqual(list(models.CourseFeedback.objects.values_list("answer", flat=True)), ["The first example helped."])

    def test_a_learner_who_withdrew_is_not_asked(self):
        """Withdrawing is not finishing: the learner who withdrew sees no evaluation question."""
        actions.withdraw(scope=self.learner, taking=self.row.pk, request=uuid4(), confirmed=True, csrf_checked=True)
        self.assertNotIn("One question about this Course", self.open("my_course")[1])

    def test_a_colleague_cannot_answer_for_someone_else(self):
        """A colleague who sends an answer for this learner's Course gets the plain refusal, and nothing is kept."""
        self.finish()
        with self.assertLogs("core.my_courses", "WARNING"):
            status, _ = self.open("my_course_evaluation", person=add_member(self.lo), answer="Not mine to give.")
        self.assertEqual((status, models.CourseFeedback.objects.count()), (404, 0))
