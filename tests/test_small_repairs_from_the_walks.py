"""Direction 232: small things that stopped or misled the Human Governor as he walked INTEVIA."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, organisation_leave
from core.education_pages import address
from src.intevia.services import circle_commands, education_admission as admission
from src.intevia.services.circle_participation import CircleAccessRefused
from tests import test_circle_join_screen as joining, test_education_date_admission as bookings
from tests.test_education_date_taking import TakingFixture
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class LeavingWithARequestTests(TransactionTestCase):
    OPEN = "This person left the organisation. Their request stands open in the record, and nobody needs to answer it."

    def setUp(self):
        self.fx = fx = joining.JoinScreenTests()
        fx.open_circle()
        self.leave_url = reverse("organisation_leave", args=[fx.lo.organism_id])
        fx.ask()
        self.request = models.CircleJoinRequest.objects.get(circle=fx.circle)

    def leave(self):
        shown = self.fx.member.get(self.leave_url)
        answer = self.fx.member.post(self.leave_url, {"word": "LEAVE", "command": shown.context["command"]}, follow=True)
        self.assertContains(answer, "You have left ")
        return models.OrganismMembershipTransition.objects.get(
            membership=self.request.membership, resulting_state="ENDED")

    def closed_page(self, words="Closed. This person left the organisation."):
        page = self.fx.coordinator.get(self.fx.url)
        self.assertContains(page, words)
        self.assertContains(page, "No requests are waiting.")
        self.assertNotContains(page, ">Accept</button>")
        self.assertNotContains(page, "A second line.")

    def test_the_card_of_a_waiting_request_is_teal(self):
        """TAR-1: direction 232. A waiting request stands in a notice, INTEVIA's teal, with both answers in it."""
        page = self.fx.coordinator.get(self.fx.url).content.decode()
        card = page.split('<article class="notice" aria-labelledby="applicant-1">')[1].split("</article>")[0]
        self.assertIn(">Accept</button>", card)
        self.assertIn("csrfmiddlewaretoken", card)

    def test_a_request_closes_when_the_person_leaves(self):
        """TAR-1: direction 232. Leaving takes back a waiting request, the record says by its own identifier that the leaving closed it, and the Circle's page says so without the person's reason."""
        ending = self.leave()
        answer = models.CircleAdmissionDecision.objects.get(request=self.request)
        self.assertEqual((answer.outcome, answer.deciding_identity_id, answer.decision_uuid),
                         ("WITHDRAWN", self.fx.person.pk,
                          circle_commands.departure_answer(ending.event_uuid, self.request.request_uuid)))
        self.request.refresh_from_db()
        self.assertEqual(self.request.join_message, joining.MESSAGE, "The record keeps what was asked.")
        self.closed_page()

    def test_a_request_left_behind_by_an_earlier_departure_is_no_longer_waiting(self):
        """TAR-1: direction 232. A request whose person left before this repair has no answer in the record, and the Circle's page still shows it as closed."""
        with patch.object(circle_commands, "close_departing_requests"):
            self.leave()
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=self.request).exists())
        self.closed_page(self.OPEN)

    def test_a_request_that_cannot_be_closed_never_keeps_a_person_in(self):
        """TAR-1: direction 232. If the engine refuses to close a request, its cause is logged and the person still leaves."""
        with patch.object(circle_commands, "_application_answer", side_effect=CircleAccessRefused("refused")), \
                self.assertLogs(circle_commands.__name__, "WARNING") as log:
            self.leave()
        self.assertIn(str(self.request.request_uuid), log.output[0])
        self.closed_page(self.OPEN)

    def test_a_rule_in_the_database_never_keeps_a_person_in(self):
        """TAR-1: direction 246. The database's own refusal is caught too. The log says which rule refused and quotes nothing of the person."""
        def refuse(*args, **kwargs):
            with connection.cursor() as cursor:
                cursor.execute("DO $$ BEGIN RAISE EXCEPTION 'U4J_ANSWER' USING ERRCODE='23514', DETAIL='a private detail'; END $$")

        with patch.object(circle_commands, "_application_answer", side_effect=refuse), \
                self.assertLogs(circle_commands.__name__, "WARNING") as log:
            self.leave()
        self.assertIn("IntegrityError 23514 U4J_ANSWER", log.output[0])
        self.assertNotIn("private", log.output[0])
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=self.request).exists())
        self.closed_page(self.OPEN)

    def test_a_person_who_returns_reads_that_the_old_request_cannot_be_accepted(self):
        """TAR-1: direction 246. A request left open by an earlier departure is theirs to take back, and then they can ask again."""
        from src.intevia.services.organism_application_service import OrganismApplicationService
        from src.intevia.services.organism_authority import S015Authority
        from src.intevia.services.clock import database_now
        from tests import s015_0021_support as support, test_c1_rejoin as rejoin

        person = support.register_test_learner(username="returning-" + uuid4().hex)
        flow = rejoin.RejoinTests()
        flow.lo, flow.coordinator, flow.applicant = self.fx.lo, self.fx.holder, person
        flow.service = OrganismApplicationService(
            authority=S015Authority(provider=rejoin._C1FixtureAuthority()), clock=database_now)
        flow._accept(flow._submit(flow._submission()))
        self.fx.person, self.fx.member = person, signed_in(person)
        self.fx.ask()
        self.request = models.CircleJoinRequest.objects.get(membership__identity=person)
        with patch.object(circle_commands, "close_departing_requests"):
            self.leave()
        flow._accept(flow._submit(flow._submission()))
        page = self.fx.member.get(self.fx.url)
        self.assertContains(page, "You asked to join before you left the organisation.")
        self.assertNotContains(page, "will consider your request")
        self.fx.post(self.fx.member, self.fx.token(self.fx.member, "Withdraw request"))
        self.assertContains(self.fx.member.get(self.fx.url), "Ask to join")

    def test_a_circle_that_is_not_active_promises_no_answer(self):
        """TAR-1: direction 246. An applicant to a closed Circle is not told that a Coordinator will consider the request."""
        place = models.CircleParticipation.objects.get(circle=self.fx.circle, membership__identity=self.fx.holder)
        circle_commands.leave(credential=self.fx.holder.credential, organism_uuid=self.fx.lo.organism_id,
                              circle_uuid=self.fx.circle.circle_uuid, participation_uuid=place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        self.fx.circle.refresh_from_db()
        self.assertEqual(self.fx.circle.state, "CLOSED")
        page = self.fx.member.get(self.fx.url)
        self.assertContains(page, "This Circle is not active, so nobody can answer your request.")
        self.assertNotContains(page, "will consider your request")

    def test_a_request_taken_back_by_the_person_stays_unseen(self):
        """TAR-1: direction 232. A person who took a request back and then left is not shown as closed by leaving."""
        self.fx.post(self.fx.member, self.fx.token(self.fx.member, "Withdraw request"))
        self.leave()
        self.assertNotContains(self.fx.coordinator.get(self.fx.url), "This person left the organisation.")

    def test_leave_this_organisation_is_a_red_button(self):
        """TAR-1: direction 232. You offers leaving as a red button to the leaving page."""
        page = self.fx.member.get(reverse("my_membership", args=[self.fx.lo.organism_id]))
        self.assertContains(page, f'<a class="button danger" href="{self.leave_url}">Leave this organisation</a>', html=True)

    def test_a_stale_leaving_page_says_that_the_person_has_not_left(self):
        """TAR-1: direction 232. When offices changed under an open leaving page, the refusal says once what happened and that the person has not left."""
        shown = self.fx.coordinator.get(self.leave_url)
        circle_commands.form(credential=self.fx.holder.credential, organism_uuid=self.fx.lo.organism_id,
                             circle_uuid=uuid4(), kind="GENERIC", purpose="Growing", name="Orchard",
                             short_label="Orchard", request_uuid=uuid4())
        with self.assertLogs(organisation_leave.__name__, "WARNING"):
            answer = self.fx.coordinator.post(self.leave_url, {"word": "LEAVE", "command": shown.context["command"]})
        self.assertContains(answer, "Your membership or offices changed while this page was open, so you have not left. "
                                    "Read the page again, then confirm.", status_code=409)
        self.assertNotContains(answer, "Nothing has changed", status_code=409)


class ClassTests(TakingFixture, TransactionTestCase):
    led = bookings.AdmissionTests.led
    book = bookings.AdmissionTests.book

    def test_a_full_class_says_so_in_the_list_of_courses(self):
        """TAR-1: direction 232. A class with one place offers it until it is taken, and then the list says that the class is full."""
        _, offered = self.led(cap=1)
        reader, listing = signed_in(add_member(self.lo)), address(self.lo.organism_id, "join")
        self.assertContains(reader.get(listing), "1 place in this class")
        self.book(offered)
        page = reader.get(listing)
        self.assertContains(page, "This class is full")
        self.assertNotContains(page, "1 place in this class")

    def test_the_learners_page_shows_each_class_and_when_the_course_starts(self):
        """TAR-1: direction 232. Before the first day the learner's page says when the Course starts, and it shows each class with its day, its times and its time zone."""
        first = self.day + timedelta(days=1)
        _, offered = self.led(first=first)
        self.book(offered)
        row = models.CourseEnrolment.objects.get()
        learner, url = signed_in(self.actor), reverse("my_course", args=[row.pk])
        page = learner.get(url)
        self.assertContains(page, f"You have a place on this Course. It starts on {first:%A} {first.day} {first:%B %Y}.")
        self.assertNotContains(page, "You are taking this Course.")
        found = page.context["classes"]
        self.assertEqual(len(found), row.delivery.classes.count())
        self.assertTrue(found)
        for shown, stored in zip(found, row.delivery.classes.order_by("item__position"), strict=True):
            self.assertEqual((shown["start"], shown["end"]), (stored.starts_at, stored.ends_at))
            start = shown["start"]
            self.assertContains(page, f"{start:%A} {start.day} {start:%B %Y, %H:%M}")
            self.assertContains(page, f"Class times use {shown['zone']}")
        self.assertContains(learner.get(reverse("f0-you") + "?tab=education"), "Not started yet")

    def test_a_course_that_has_started_is_live(self):
        """TAR-1: direction 232. From its first day the learner's page says that they are taking the Course."""
        _, offered = self.led()
        self.book(offered)
        page = signed_in(self.actor).get(reverse("my_course", args=[models.CourseEnrolment.objects.get().pk]))
        self.assertContains(page, "You are taking this Course.")
        self.assertNotContains(page, "Not started yet")
