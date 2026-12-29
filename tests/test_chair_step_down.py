"""A Chair relinquishes only the appointment; the vote's existing authority carries on."""
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import cq, cq_reads, discussion
from tests import test_board_clarity_questions as questions, test_cq_clarity as clarity
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class ChairStepDownTests(TransactionTestCase):
    seated = questions.BoardClarityQuestionsTests.seated
    topic = questions.BoardClarityQuestionsTests.topic
    start = questions.BoardClarityQuestionsTests.start
    question = questions.BoardClarityQuestionsTests.question
    confirm = questions.BoardClarityQuestionsTests.confirm
    answer = questions.BoardClarityQuestionsTests.answer
    results = questions.BoardClarityQuestionsTests.results
    close = questions.BoardClarityQuestionsTests.close
    facts = questions.BoardClarityQuestionsTests.facts

    def setup_board(self, clarity_on=True):
        self.lo, self.scope, self.people, self.board = self.seated(size=3, chair=True, changes={"clarity_stage": clarity_on})
        self.chair = self.people[1]
        self.assignment = models.ContextualRoleAssignment.objects.get(
            membership__identity=self.chair, membership__living_organism=self.lo, role_definition__code="CHAIR")
        self.office = self.assignment.role_definition.role_uuid
        self.office_url = reverse("office_page", args=(self.lo.organism_id, self.office))
        self.url = reverse("chair_step_down", args=(self.lo.organism_id, self.office, self.assignment.assignment_uuid))
        self.client = signed_in(self.chair)

    def token(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Step down as Chair")
        return response.context["command"]

    def end(self, command):
        page = self.client.post(self.url, {"command": command})
        self.assertContains(page, "Your appointment as Chair has ended.")
        return page

    def ends(self):
        return models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=self.assignment, action="END")

    def test_only_holder_steps_down_once_and_stays_seated(self):
        """The signed old form cannot end a second appointment; a replay records no second END."""
        self.setup_board(clarity_on=False)
        self.assertContains(self.client.get(self.office_url), self.url)
        another = signed_in(self.people[2])
        self.assertNotContains(another.get(self.office_url), self.url)
        self.assertEqual(another.get(self.url).status_code, 404)
        first, stale = self.token(), self.token()
        self.assertEqual(another.post(self.url, {"command": first}).status_code, 404)
        self.end(first)
        self.end(first)
        self.assertEqual(self.ends().count(), 1)
        self.assertContains(self.client.post(self.url, {"command": stale}), "appointment has changed", status_code=409)
        self.assertNotContains(self.client.get(self.office_url), self.url)
        self.assertTrue(discussion._rows("SELECT public.disc_board_place_ok(%s,%s,%s,public.intevia_clock_statement()) AS seated",
                                       [self.lo.pk, self.board.pk, self.chair.pk])[0]["seated"])
        self.assertEqual(models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.chair).state, "ACTIVE")

    def test_open_vote_is_not_reopened_or_recounted_by_step_down(self):
        """The existing ballot stays fixed; the former Chair still answers as trustee."""
        self.setup_board(clarity_on=False)
        journey, version, _, _ = self.start(self.scope)
        ballot = cq_reads.vote_status(**journey)["ballot"]
        proof = self.facts(ballot)
        self.end(self.token())
        self.assertEqual(cq_reads.vote_status(**journey)["ballot"], ballot)
        self.assertEqual(self.facts(ballot), proof)
        self.answer(journey, ballot, self.people, ["QUALIFIED"] * 3)
        outcome = self.close(journey, ballot)["count"]
        self.assertEqual((outcome["kind"], outcome["board_total"], outcome["qualified"]), ("QUALIFIED", 3, 3))

    def test_open_question_and_extension_pass_to_acting_chair(self):
        """An open question survives the ending; the seated Organisation Coordinator can extend."""
        self.setup_board()
        journey, version, _, window = self.start(self.scope)
        self.question(journey, version, self.people[2])
        self.confirm(journey, version, self.people[1])
        self.end(self.token())
        self.assertEqual(cq.phase(**journey)["phase"], "CLARITY")
        with clarity.elapsed_clarity(window, response_due=False):
            extension = cq.extend_clarity(**journey, request_uuid=uuid4())
        self.assertEqual(cq.phase(**journey)["phase"], "CLARITY")
        self.assertTrue(extension)
        row, = discussion._rows("SELECT authority_source FROM public.core_cqact WHERE act_uuid=%s", [extension])
        self.assertEqual(row["authority_source"]["as"], "ORGANISATION_COORDINATOR_STANDING_IN")


class ChairStepDownFormTests(SimpleTestCase):
    def test_token_binds_actor_appointment_and_access_epoch(self):
        """A different signed-in identity or appointment cannot use the same confirmation."""
        from types import SimpleNamespace
        from django.http import QueryDict
        from core import chair_appointment as chair
        actor = SimpleNamespace(pk=1, access_epoch=2)
        org, office, appointment, head = (uuid4() for _ in range(4))
        token = chair._token(actor, org, office, appointment, head)
        request = SimpleNamespace(POST=QueryDict("command=" + token))
        self.assertEqual(chair._checked(request, actor, org, office, appointment)["head"], str(head))
        self.assertIsNone(chair._checked(request, SimpleNamespace(pk=2, access_epoch=2), org, office, appointment))
        self.assertIsNone(chair._checked(request, actor, org, office, uuid4()))
        self.assertIsNone(chair._checked(request, SimpleNamespace(pk=1, access_epoch=3), org, office, appointment))
