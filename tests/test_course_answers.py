"""What learners said: the answers to the evaluation question, for those who teach the Course, with no learner named."""
from dataclasses import replace
from uuid import uuid4

from django.test import RequestFactory, TransactionTestCase
from django.urls import resolve, reverse

from core import models
from src.intevia.services import circle_commands
from src.intevia.services import education_curriculum_commands as commands
from src.intevia.services import education_my_courses as reads
from src.intevia.services import education_personal_dates as actions
from tests import test_education_circle_authority as circles
from tests import test_education_curriculum as curriculum
from tests import test_education_date_taking as taking
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


class CourseAnswersTests(taking.TakingFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.row = self.launch()
        state = reads.my_takings(self.actor)[0].state
        actions.mark_finished(scope=self.learner, taking=self.row.pk, request=uuid4(), prior_phase=state.phase,
                              prior_day=state.prior_day, confirmed=True, csrf_checked=True)
        reads.save_answer(reads.my_takings(self.actor)[0], "The first example helped.", shown=self.owner.circle_uuid)

    def page(self, person):
        request = RequestFactory().get(reverse("course_answers", args=[self.row.accepted_release.reference]))
        request.user, request.intevia_identity = person.credential, person
        request.resolver_match = resolve(request.path_info)
        response = request.resolver_match.func(request, **request.resolver_match.kwargs)
        return response.status_code, response.content.decode()

    def test_a_member_of_the_owning_circle_reads_the_answer_without_a_name(self):
        """Someone in the Circle that owns the Course reads the answer and its day; the learner's name and enrolment are not on the page."""
        inside = reads.people("default", self.lo, self.owner, reads.database_now(), self.actor)
        self.assertTrue(inside, "This test needs the fixture's learner to be in the Circle that owns the Course.")
        status, shown = self.page(self.actor)
        self.assertEqual(status, 200)
        self.assertIn("The first example helped.", shown)
        self.assertIn("No learner is named here.", shown)
        answers = shown[shown.index('id="answers"'):]
        self.assertNotIn(str(self.row.pk), shown)
        self.assertNotIn(self.actor.display_name or "\x00", answers)

    def test_a_member_who_does_not_teach_the_course_cannot_read_the_answers(self):
        """An ordinary member, neither in the owning Circle nor an Educator of the Course, gets the plain private refusal."""
        with self.assertLogs("core.my_courses", "WARNING"):
            status, shown = self.page(add_member(self.lo))
        self.assertEqual(status, 404)
        self.assertNotIn("The first example helped.", shown)


class WhoReadsIsToldTests(taking.TakingFixture, TransactionTestCase):
    def test_the_learner_is_told_who_reads_before_they_write_and_those_people_can(self):
        """Direction 202. Before writing, the learner reads that the teachers and every member of the owning Circle, by its name, can read the answer. A member of that Circle who teaches nothing then reads it."""
        row = self.launch()
        state = reads.my_takings(self.actor)[0].state
        actions.mark_finished(scope=self.learner, taking=row.pk, request=uuid4(), prior_phase=state.phase,
                              prior_day=state.prior_day, confirmed=True, csrf_checked=True)
        card = reads.my_takings(self.actor)[0]
        circle = reads.readers(card).name
        self.assertTrue(circle)
        page = signed_in(self.actor).get(reverse("my_course_evaluation", args=[row.pk]))
        for line in ("The people who teach this Course can read your answer.",
                     f"So can every member of {circle}, the Circle that owns this Course.",
                     "If the Course moves to another Circle, its members can read your answer too.",
                     "Your name is not shown. In a small class, your words alone may point to you.",
                     "You don’t have to answer. You can come back to this later."):
            self.assertContains(page, line)
        reads.save_answer(card, "The second week was too fast.", shown=self.owner.circle_uuid)
        self.assertTrue(reads.people("default", self.lo, self.owner, reads.database_now(), self.actor))
        found = reads.course_answers(self.actor, row.accepted_release.reference)
        self.assertEqual([answer for _, answer in found["answers"]], ["The second week was too fast."])


class TheCourseMovesTests(taking.TakingFixture, TransactionTestCase):
    leave = circles.CircleAuthorityTests.leave

    def send(self, client, address, page, words):
        """Press the page's own Submit button: every field its form holds, with these words."""
        fields = {n["attrs"]["name"]: n["attrs"].get("value", "") for n in Markup(page.content.decode()).select("input", type="hidden")
                  if n["attrs"].get("name")}
        return client.post(address, fields | {"answer": words})

    def test_an_answer_is_kept_only_for_the_circle_the_learner_was_shown(self):
        """Direction 206. The Course moves to another Circle while the learner's page is open. Their press keeps nothing: the page comes back with their words and names the Circle that would read them now. The next press is kept."""
        row = self.launch()
        state = reads.my_takings(self.actor)[0].state
        actions.mark_finished(scope=self.learner, taking=row.pk, request=uuid4(), prior_phase=state.phase,
                              prior_day=state.prior_day, confirmed=True, csrf_checked=True)
        client, address = signed_in(self.actor), reverse("my_course_evaluation", args=[row.pk])
        page = client.get(address)

        successor = replace(self.scope, circle=uuid4())
        circle_commands.form(credential=self.actor.credential, organism_uuid=self.lo.organism_id, circle_uuid=successor.circle,
                             kind="GENERIC", purpose="Teach reading", name="Reading Room", short_label="Reading",
                             request_uuid=uuid4())
        self.leave()
        curriculum.transfer_permission(self, successor)
        anchor = row.accepted_release.placement.introduced_in.curriculum
        now = commands.management_state(scope=self.scope, curriculum=anchor.curriculum_uuid)[0]
        commands.succeed(scope=self.scope, curriculum=anchor.curriculum_uuid, expected=now, request=uuid4(),
                         new_circle=successor.circle, reason="Continue teaching")

        back = self.send(client, address, page, "The second week was too fast.")
        self.assertFalse(models.CourseFeedback.objects.exists(), "Nothing is kept for readers the learner was not shown.")
        self.assertEqual(back.status_code, 400)
        for words in ("Your answer was not saved. Your words are below.", "This Course now belongs to Reading Room.",
                      "So can every member of Reading Room, the Circle that owns this Course.", "The second week was too fast."):
            self.assertContains(back, words, status_code=400)
        self.assertEqual(self.send(client, address, back, "The second week was too fast.").status_code, 302)
        self.assertEqual(models.CourseFeedback.objects.get().answer, "The second week was too fast.")
