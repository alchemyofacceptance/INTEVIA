"""Courses put right after the final review (direction 213)."""

from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.db import transaction
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import reverse

from core import education_display, models
from core.education_pages import address
from src.intevia.services import circle_commands
from src.intevia.services import education_admission as admission
from src.intevia.services import education_curriculum_commands as commands
from src.intevia.services import education_my_courses as reads
from src.intevia.services import education_personal_dates as actions
from src.intevia.services.education_circle_authority import CourseRefused
from tests import test_education_admission_readings as readings
from tests import test_education_circle_authority as circles
from tests import test_education_curriculum as curriculum
from tests import test_education_date_admission as bookings
from tests import test_education_enrolment_pages as enrolment
from tests.test_education_date_taking import TakingFixture
from tests.test_education_document_archive import DocumentArchiveFixture
from tests.test_uc1_office_page import signed_in


class EnrolmentPageTests(TakingFixture, TransactionTestCase):
    led = bookings.AdmissionTests.led
    page, enrol = enrolment.EnrolmentPageTests.page, enrolment.EnrolmentPageTests.enrol

    def setUp(self):
        super().setUp()
        self.client, self.org = signed_in(self.actor), self.lo.organism_id

    def test_open_it_from_your_courses_leads_to_my_courses(self):
        """Somebody with a place comes back to the page. Its button opens My Courses, where the Course is."""
        _, offered = self.led(cap=2)
        self.enrol(offered)
        with self.assertLogs(admission.__name__, "WARNING"):
            page = self.client.get(self.page(offered))
        self.assertContains(page, "Open it from your Courses.")
        mine = reverse("f0-you") + "?tab=education"
        self.assertContains(page, f'href="{mine}"')
        self.assertContains(self.client.get(mine), self.release.definition.course_name)


class ReadingNotShownTests(DocumentArchiveFixture, TransactionTestCase):
    offer, personal = readings.AdmissionReadingTests.offer, readings.AdmissionReadingTests.personal

    def test_a_document_that_cannot_be_opened_is_said_and_never_left_out(self):
        """The Course has one document to read, and the learner cannot open it now. The page says that one is not shown."""
        page = address(self.lo.organism_id, "enrol", offer=self.personal().delivery)
        client = signed_in(self.actor)
        self.assertNotContains(client.get(page), "not shown")
        with patch("core.education_enrolment.library.read_document", return_value=None):
            self.assertContains(client.get(page), "One document is not shown")


class WhoReadsWhileACourseMovesTests(TakingFixture, TransactionTestCase):
    leave = circles.CircleAuthorityTests.leave

    def test_nobody_is_named_and_nothing_is_kept_while_a_new_owner_is_being_recorded(self):
        """The Course is being moved and the move is not finished. No Circle is named as reading the answer, and none is kept."""
        row = self.launch()
        state = reads.my_takings(self.actor)[0].state
        actions.mark_finished(scope=self.learner, taking=row.pk, request=uuid4(), prior_phase=state.phase,
                              prior_day=state.prior_day, confirmed=True, csrf_checked=True)
        card = reads.my_takings(self.actor)[0]
        successor = replace(self.scope, circle=uuid4())
        circle_commands.form(credential=self.actor.credential, organism_uuid=self.lo.organism_id, circle_uuid=successor.circle,
                             kind="GENERIC", purpose="Teach reading", name="Reading Room", short_label="Reading",
                             request_uuid=uuid4())
        self.leave()
        curriculum.transfer_permission(self, successor)
        anchor = row.accepted_release.placement.introduced_in.curriculum
        now = commands.management_state(scope=self.scope, curriculum=anchor.curriculum_uuid)[0]
        with transaction.atomic():
            commands.succeed(scope=self.scope, curriculum=anchor.curriculum_uuid, expected=now, request=uuid4(),
                             new_circle=successor.circle, reason="Continue teaching")
            with self.subTest("told"), self.assertRaises(CourseRefused):
                reads.readers(card)
            with self.subTest("kept"), self.assertRaises(reads.ReadersNotShown):
                reads.save_answer(card, "Too fast.", shown=successor.circle)
        self.assertEqual(reads.readers(card).name, "Reading Room")
        self.assertFalse(models.CourseFeedback.objects.exists())


class MeasureCardTests(SimpleTestCase):
    def test_a_very_large_share_is_said_in_words_that_fit_the_ring(self):
        """Use a hundred times over the allowance reads "over 999%" in the ring; the exact figures stand beside it."""
        row = education_display.measure("Course text", 123456000, 1000000, byte_count=True)
        self.assertEqual((row["percent"], row["value"]), ("over 999%", "123.46"))
        self.assertEqual(education_display.measure("Course text", 9990000, 1000000, byte_count=True)["percent"], "999%")

    def test_the_note_stands_below_the_ring_and_not_beside_it(self):
        """The note is outside the block that shares its row with the ring, so it has the card's whole width."""
        drawn = render_to_string("core/components/education_measures.html", {"figures": [
            {"title": "Articles checked", "value": "12", "cap": "14", "tone": "pending", "note": "2 still to check",
             "percent": "86%", "arc": "86"}]})
        self.assertLess(drawn.index("ring-centre"), drawn.index("2 still to check"))
        self.assertIn('<div class="measure-note"><aside', drawn)
