"""Once the Board can vote, it chooses its next trustee: the offer needs the Board's decision, and the seat remembers it."""

from datetime import date
from uuid import uuid4

from django.test import TransactionTestCase
from django.urls import reverse

from core import board_seats, models
from src.intevia.services import circle_commands, cq
from tests import cq_authority_support as boards
from tests import cq_settings_support as ballots
from tests import test_cq_clarity as clarity
from tests import test_law_acts as laws

TITLE = "Appoint a trustee: Sam Reed"


def about(owner, founder, journey, act, member, **more):
    """Say what the sample's carried vote was about, as "Ask the Board" does when it starts one (migration 0194)."""
    board = board_seats._board(owner)
    held = {holder: seat for seat, holder in board["held"]}
    seat = held.get(member) or next(seat for seat in board["seats"] if seat not in held.values())
    return models.BoardVoteSubject.objects.create(
        thread_uuid=journey["thread_uuid"], living_organism=owner, act=act, seat_rule_uuid=board["rule"].rule_uuid,
        seat_id=seat, membership_id=member, words="Sam Reed joins the Board.", started_by=founder, **more)


class BoardChoosesTests(TransactionTestCase):
    def open_board_with_a_carried_decision(self):
        owner, founder = laws.ordinary_birth(board_seats=4)
        circle = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        people = [boards.seat_trustee(owner, founder, circle, number) for number in (1, 2)] + [founder]
        scope = dict(credential=founder.credential, organism_uuid=owner.organism_id)
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, changes={"enabled": True, "clarity_stage": False},
                           request_uuid=uuid4())
        local = dict(scope, circle_uuid=circle.circle_uuid)
        circle_commands.activate(**local, request_uuid=uuid4())
        boards.appoint_board_coordinator(owner, circle, founder, people[0])
        journey, _, opening = clarity.CQClarityTests.topic(self, local, title=TITLE, markdown="Sam Reed joins the Board.")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        ballot = ballots.open_motion(journey, opening["version"], people)
        result = ballots.settle(journey, ballot, people)
        candidate = laws.add_member(owner)
        member = models.OrganismMembership.objects.get(living_organism=owner, identity=candidate)
        return owner, founder, candidate, member, journey, result

    def test_once_the_board_can_vote_a_seat_is_offered_only_on_its_carried_decision(self):
        """With the Board open, an offer naming no decision is refused; the carried decision is listed by its title and the seat remembers it."""
        owner, founder, candidate, member, journey, result = self.open_board_with_a_carried_decision()
        self.assertIsNone(board_seats.offer_seat(founder, owner, member.pk, no_term=True),
                          "The Coordinator alone must not choose a trustee once the Board can vote.")
        board = board_seats._board(owner)
        about(owner, founder, journey, "fill", member.pk, no_term=True)
        listed, = board_seats.decisions(owner, board, founder)
        self.assertEqual((listed["title"], listed["result"]), (TITLE, result["post_uuid"]))
        offer = board_seats.offer_seat(founder, owner, member.pk, decision=str(listed["result"]), until_next_meeting=True, no_term=True)
        words = board_seats.chosen_words(owner.organism_id, board["circle"].circle_uuid, offer)
        self.assertEqual((words["by"], words["until"]), ("Chosen by the Board on", True))
        self.assertEqual(words["url"], reverse("discussion_result", args=[
            owner.organism_id, board["circle"].circle_uuid, journey["thread_uuid"], result["post_uuid"]]))
        board_seats.accept(candidate.credential, owner, board, offer)
        (_, request), = board_seats._open_offers(owner, board)
        board_seats.seat(founder.credential, owner, offer, request)
        seated, = board_seats._chosen(owner, board_seats._board(owner))
        self.assertEqual(seated["by"], "Chosen by the Board on")

    def test_where_the_members_chose_the_date_of_their_meeting_stands_in_place_of_a_board_decision(self):
        """With the Board open, an offer carrying the members' meeting date is taken, and the record says the members chose."""
        owner, founder, _, member, _, _ = self.open_board_with_a_carried_decision()
        offer = board_seats.offer_seat(founder, owner, member.pk, members_chose_on=date(2026, 12, 12), no_term=True)
        board = board_seats._board(owner)
        words = board_seats.chosen_words(owner.organism_id, board["circle"].circle_uuid, offer)
        self.assertEqual((words["by"], words["on"], words["url"]), ("Chosen by the members on", date(2026, 12, 12), None))

    def test_an_open_board_takes_no_seat_request_that_no_offer_with_a_decision_stands_behind(self):
        """With the Board open, a member asking for a seat with no offer naming the Board's decision is still refused by main."""
        from django.db import IntegrityError

        from src.intevia.services import organism_governance_service as governance
        from src.intevia.services.clock import database_now

        owner, _, candidate, _, _, _ = self.open_board_with_a_carried_decision()
        board = board_seats._board(owner)
        free = next(seat for seat in board["seats"] if seat not in {held for held, _ in board["held"]})
        with self.assertRaises(IntegrityError) as refused:
            board_seats._service().request_governance_seat(governance.RequestGovernanceSeatCommand(
                credential=candidate.credential, living_organism_uuid=owner.organism_id,
                circle_uuid=board["circle"].circle_uuid, seat_rule_uuid=board["rule"].rule_uuid, seat_id=free,
                effective_at=database_now(), request_reference="no-offer:" + str(owner.organism_id),
                idempotency_key="no-offer:" + str(owner.organism_id)))
        self.assertIn("SBG_CIRCLEJOINREQUEST_CIRCLE_INVALID", str(refused.exception))
