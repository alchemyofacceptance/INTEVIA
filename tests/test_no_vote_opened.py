"""Direction 517. A legacy Board may first answer No while a question is waiting, or after voting began."""
from uuid import UUID, uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation, board_seats, models, outside_meeting, service_project_review, voting_rules
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import cq, cq_reads, first_laws
from tests import test_board_confirmation, test_board_vote_subject, test_service_review_vote
from tests.test_election_rule_beside import a_chair_from_clause_nine
from tests.test_election_rule_form import ANSWERS
from tests.test_uc1_office_page import signed_in


def answer(case, lo, founder, value="NO"):
    page = outside_meeting.link(lo.organism_id)
    client = signed_in(founder)
    clauses = voting_rules.clauses_to_name(lo)
    seen = client.get(page + "?change=1").context["seen"]
    case.assertEqual(client.post(page, dict(seen=seen, answer=value, clause=clauses[0].pk if clauses else "9")).status_code, 302)


def finish(case, journey):
    for _ in range(2):
        state = cq.phase(**journey)
        if state["phase"] == "RESULT":
            break
        case.assertIn(state["phase"], ("PREPARATION", "CLARITY"))
        advance_to(state["response_deadline"] if state["phase"] == "CLARITY" else state["deadline"])
        cq.catch_up(credential=journey["credential"])
    result = cq_reads.vote_status(**journey)
    case.assertIsNone(result["ballot"])
    case.assertEqual(result["result"]["count"]["kind"], "NO_DECISION_MEETING_ONLY")


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class WaitingQuestions(TransactionTestCase):
    def test_policy_keeps_both_texts_and_distinguishes_no_ballot_from_defeat(self):
        """The old press reaches its Topic. Changed words stay visible. No link promises a vote that cannot open."""
        lo, people, board = a_chair_from_clause_nine()
        org, person = lo.organism_id, people[0]
        outside_meeting.records(org).delete()
        client = signed_in(person)
        page = reverse("policy_add", args=[org])
        key = uuid4()
        words = dict(title="Reserves", wording="Keep three months.", family="MANAGEMENT",
                     key=key, road="TO_THE_BOARD", do="record")
        sent = client.post(page, words)
        self.assertEqual(sent.status_code, 303)
        thread = UUID(sent["Location"].split("#")[0].rstrip("/").rsplit("/", 1)[-1])
        journey = dict(credential=person.credential, organism_uuid=org, circle_uuid=board.circle_uuid, thread_uuid=thread)
        law = reverse("law_proposed", args=[org, first_laws.reference("POLICY", key)])
        answer(self, lo, person)
        self.assertEqual(client.post(page, words)["Location"], sent["Location"])
        for phase in ("PREPARATION", "CLARITY"):
            state = cq.phase(**journey)
            self.assertEqual(state["phase"], phase)
            changed = client.post(page, words | {"wording": "Keep six months."})
            with self.subTest(phase=phase):
                for text in ("Keep three months.", "Keep six months.", "See the question"):
                    self.assertContains(changed, text, status_code=409)
                self.assertNotContains(changed, "Go to the Board's vote", status_code=409)
                self.assertContains(changed, outside_meeting.MEETING_ONLY, count=1, status_code=409)
                self.assertNotContains(client.get(law), "The Board is deciding.")
            if phase == "PREPARATION":
                advance_to(state["deadline"])
                cq.catch_up(credential=person.credential)
                client = signed_in(person)
        finish(self, journey)
        for value in ("NO", "YES"):
            if value == "YES":
                answer(self, lo, person, value)
            shown = signed_in(person).get(law)
            self.assertContains(shown, "No vote opened")
            self.assertContains(shown, "See the question")
            self.assertNotContains(shown, "See the vote")
            self.assertEqual("Put it to the Board's vote again" in shown.content.decode(), value == "YES")

    def test_an_election_rule_waiting_for_adoption_is_not_a_ballot(self):
        """The trustees can still read the question about the Chair's rule."""
        lo, people, _ = a_chair_from_clause_nine()
        org, person = lo.organism_id, people[0]
        outside_meeting.records(org).delete()
        client = signed_in(person)
        url = reverse("election_rules", args=[org])
        fields = {**ANSWERS, "key": uuid4(), "offices": "CHAIR"}
        check = client.post(url, fields | {"do": "check"})
        self.assertEqual(client.post(url, fields | {"do": "vote", "shown": check.context["shown"]}).status_code, 303)
        answer(self, lo, person)
        shown = client.get(reverse("board_offices", args=[org]))
        self.assertNotContains(shown, "The Board is voting on the election rule")
        self.assertContains(shown, "See the question")

    def test_no_vote_did_not_defeat_a_seat_proposal(self):
        """The seat is unchanged because no vote opened."""
        test_board_vote_subject.BoardVoteSubjectTests.setUp(self)
        org = self.owner.organism_id
        outside_meeting.records(org).delete()
        thread = board_seats.ask_board(self.founder.credential, self.founder, self.owner, self.board,
                                       "fill", self.member.pk, no_term=True)
        answer(self, self.owner, self.founder)
        finish(self, dict(credential=self.founder.credential, organism_uuid=org,
                          circle_uuid=self.board["circle"].circle_uuid, thread_uuid=thread))
        words = " ".join(board_seats.outcome(org, thread))
        self.assertIn("No vote opened", words)
        self.assertNotIn("The vote did not carry", words)
        self.assertNotIn("This vote is about", words)

    def test_confirmation_links_follow_the_actual_phase(self):
        """The document links to the question before and after the no-ballot result."""
        fixture = test_board_confirmation.BoardConfirmsTests()
        org, binding, journey, _, people, thread = fixture.asked(open_the_vote=False)
        lo = models.LivingOrganism.objects.get(organism_id=org)
        outside_meeting.records(org).delete()
        answer(self, lo, people[0])
        page = reverse("organisation_law_version", args=[org, binding, 1])
        self.assertContains(signed_in(people[0]).get(page), "See the question")
        finish(self, journey)
        shown = signed_in(people[0]).get(page)
        self.assertContains(shown, "See the question")
        self.assertContains(shown, "No vote opened")

    def test_a_ballot_already_open_stays_a_vote(self):
        """A first No cannot take away a ballot or change what its result means."""
        fixture = test_board_confirmation.BoardConfirmsTests()
        org, binding, journey, ballot, people, _ = fixture.asked()
        lo = models.LivingOrganism.objects.get(organism_id=org)
        outside_meeting.records(org).delete()
        answer(self, lo, people[0])
        self.assertEqual(cq.phase(**journey)["phase"], "VOTING")
        self.assertEqual(board_confirmation.status(org, binding, lambda: False)["link"], "See the Board's vote")
        fixture.qualification(journey, ballot, people)
        self.assertIn("Confirmed by the Board", board_confirmation.status(org, binding, lambda: False)["line"])


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class ReviewQuestions(test_service_review_vote.VoteFixture, TransactionTestCase):
    def test_review_never_promises_a_vote_while_the_answer_blocks_it(self):
        """The instructions and the progress note must agree with the closing section."""
        outside_meeting.records(self.lo.organism_id).delete()
        self.check_every_article()
        chair = signed_in(self.chair)
        self.assertEqual(chair.post(self.send).status_code, 302)
        answer(self, self.lo, self.founder)
        shown = chair.get(self.own)
        for promise in ("the Board confirms the whole in one vote", "The Board votes on every correction",
                        "With the Board for its vote", "See the Board's vote"):
            with self.subTest(promise=promise):
                self.assertNotContains(shown, promise)
        self.assertContains(shown, "See the question")
        self.assertContains(shown, "No vote can open in Discussion")
        finish(self, self.place | {"thread_uuid": service_project_review._thread(self.project, 1)})
        self.assertContains(signed_in(self.chair).get(self.own), "No vote opened")
