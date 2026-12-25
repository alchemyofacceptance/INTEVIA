"""My Courses: a person's own takings, read for them alone, on a real Course calendar."""
from datetime import date
import re
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from src.intevia.services import education_my_courses as reads
from src.intevia.services import education_personal_dates as actions
from src.intevia.services.education_circle_authority import CourseRefused
from tests import test_education_date_taking as taking
from tests.test_law_acts import add_member


class MyCoursesTests(taking.TakingFixture, TransactionTestCase):
    def page(self, key, person):
        request = RequestFactory().get(reverse("my_course", args=[key]))
        request.user, request.intevia_identity = person.credential, person
        request.resolver_match = resolve(request.path_info)
        return request.resolver_match.func(request, **request.resolver_match.kwargs)

    def test_a_person_sees_their_own_courses_and_nobody_elses_without_locks(self):
        """The learner's list holds their live Course under its organisation; a colleague's list is empty; no row is locked."""
        row = self.launch()
        with CaptureQueriesContext(connection) as asked:
            card, = reads.my_takings(self.actor)
        self.assertFalse([q["sql"] for q in asked if re.search(r"FOR\s+(NO\s+KEY\s+)?(UPDATE|SHARE)", q["sql"], re.I)])
        self.assertEqual((card.taking, card.status, card.title), (row.pk, "Live", row.accepted_release.definition.course_name))
        group, = reads.grouped([card])
        self.assertEqual((group["count"], group["label"] == reads.UNCONFIRMED), (1, False))
        self.assertEqual(reads.my_takings(add_member(self.lo)), [])

    def test_a_faulty_record_is_one_card_and_the_others_stay(self):
        """When one enrolment cannot be read, it shows as a card that can't be shown and the person's other Courses stay."""
        first = self.launch()
        actions.withdraw(scope=self.learner, taking=first.pk, request=uuid4(), confirmed=True, csrf_checked=True)
        second = self.accept(self.offer_row)
        real = reads.sc_taking_state

        def one(key, at, alias="default"):
            if key == first.pk:
                raise CourseRefused("The Course dates need review.")
            return real(key, at, alias=alias)

        with patch.object(reads, "taking_states", side_effect=CourseRefused("x")), patch.object(reads, "sc_taking_state", one), \
                self.assertLogs(reads.__name__, "WARNING"):
            cards = reads.my_takings(self.actor)
        self.assertEqual({card.taking: card.status for card in cards}, {second.pk: "Live", first.pk: "Can’t be shown"})
        self.assertEqual(reads.grouped(cards)[-1]["label"], reads.UNCONFIRMED)

    def test_an_ended_enrolment_says_when_and_never_who_or_why(self):
        """The learner sees that an enrolment ended and its last day, and nothing of who decided or the reason."""
        row = SimpleNamespace(pk=uuid4(), accepted_release=SimpleNamespace(number=2, definition=SimpleNamespace(course_name="AI in the Home")))
        state = SimpleNamespace(status="ENDED", phase="ENDED", cause="STOPPED_BY_THE_CIRCLE", mode="SELF_DELIVERED", last_day=date(2027, 1, 3))
        card = reads._card(row, state, "Riverside Learning")
        shown = render_to_string("core/components/my_course_state.html", {"card": card})
        self.assertIn("This enrolment has ended.", shown)
        self.assertIn("Last day enrolled · 3 January 2027", shown)
        self.assertNotIn("STOPPED", shown + card.detail + card.when)

    def test_one_course_opens_for_its_learner_alone(self):
        """The learner opens their own Course; a colleague, or a wrong address, gets the same plain refusal."""
        row = self.launch()
        opened = self.page(row.pk, self.actor)
        self.assertEqual(opened.status_code, 200)
        self.assertIn(row.accepted_release.definition.course_name, opened.content.decode())
        with self.assertLogs("core.my_courses", "WARNING"):
            refused = [self.page(row.pk, add_member(self.lo)), self.page(uuid4(), self.actor)]
        for response in refused:
            self.assertEqual(response.status_code, 404)
            self.assertIn("We can’t open this enrolment.", response.content.decode())
