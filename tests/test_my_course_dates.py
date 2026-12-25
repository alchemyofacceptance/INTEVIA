"""My dates, leaving and finishing: the learner's own requests, sent to the dates commands from their Course page."""
from datetime import timedelta
from uuid import uuid4

from django.test import RequestFactory, TransactionTestCase
from django.urls import resolve, reverse

from src.intevia.services import education_my_courses as reads
from tests import test_education_date_taking as taking
from tests.test_law_acts import add_member


class MyCourseDatesTests(taking.TakingFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.row = self.launch()

    def state(self):
        card, = reads.my_takings(self.actor)
        return card.status, card.state

    def send(self, action, person=None, **fields):
        person, state = person or self.actor, self.state()[1]
        data = dict(request=str(uuid4()), phase=state.phase, day=state.prior_day.isoformat(), **fields)
        request = RequestFactory().post(reverse("my_course_change", args=[self.row.pk, action]), data)
        request.user, request.intevia_identity, request._dont_enforce_csrf_checks = person.credential, person, True
        request.resolver_match = resolve(request.path_info)
        response = request.resolver_match.func(request, **request.resolver_match.kwargs)
        return response.status_code, response.content.decode()

    def test_the_learner_moves_their_expected_end(self):
        """Choosing a later day within the allowed days moves the expected end to that day."""
        chosen = self.state()[1].earliest_on + timedelta(days=6)
        self.assertEqual(self.send("move", chosen_on=chosen.isoformat())[0], 302)
        self.assertEqual(self.state()[1].expected_on, chosen)

    def test_a_day_outside_the_allowed_days_is_refused_and_nothing_changes(self):
        """A day after the latest allowed day is refused in plain words, and the expected end stays."""
        before = self.state()[1]
        with self.assertLogs(level="WARNING"):
            status, shown = self.send("move", chosen_on=(before.latest_on + timedelta(days=1)).isoformat())
        self.assertEqual(status, 400)
        self.assertIn("or an earlier date.", shown)
        self.assertEqual(self.state()[1].expected_on, before.expected_on)

    def test_withdrawing_needs_the_learners_own_yes(self):
        """Without the ticked box nothing changes; with it the learner is withdrawn and their page says so."""
        with self.assertLogs(level="WARNING"):
            status, shown = self.send("withdraw")
        self.assertEqual((status, self.state()[0]), (400, "Live"))
        self.assertIn("Tick the box to confirm.", shown)
        self.assertEqual(self.send("withdraw", confirm="yes")[0], 302)
        self.assertEqual(self.state()[0], "Withdrawn")

    def test_marking_finished_ends_the_course_and_leaves_nothing_to_change(self):
        """After Mark finished the enrolment has ended and the learner is offered no more changes."""
        self.assertEqual(self.send("finish", confirm="yes")[0], 302)
        status, state = self.state()
        self.assertEqual((status, state.cause), ("Ended", "FINISHED"))
        card, = reads.my_takings(self.actor)
        self.assertEqual(reads.choices(card), {})

    def test_a_colleague_cannot_change_someone_elses_course(self):
        """A colleague who sends a withdrawal for this Course gets the plain refusal, and the learner stays enrolled."""
        with self.assertLogs("core.my_courses", "WARNING"):
            status, _ = self.send("withdraw", person=add_member(self.lo), confirm="yes")
        self.assertEqual((status, self.state()[0]), (404, "Live"))
