"""A seat once the Board is open: the Board's decision seats a person, a withdrawn offer does not, and a seat a trustee left is filled again."""

from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from core import board_seats, home_answers, models
from src.intevia.services.clock import database_now
from src.intevia.services.organism_authority import S015AuthorityDenied
from tests import test_board_chooses as chooses
from tests import test_law_acts as laws


class SeatOnceOpenTests(TransactionTestCase):
    def setUp(self):
        self.owner, self.founder, self.candidate, self.member, journey, _ = (
            chooses.BoardChoosesTests.open_board_with_a_carried_decision(self))
        self.board = board_seats._board(self.owner)
        # The sample's carried vote chose the candidate, and nobody else (migration 0194).
        chooses.about(self.owner, self.founder, journey, "fill", self.member.pk, no_term=True)
        self.decision = str(board_seats.decisions(self.owner, self.board, self.founder)[0]["result"])

    def offered_and_accepted(self, person, membership, by_members=False):
        chosen = {"members_chose_on": database_now().date()} if by_members else {"decision": self.decision}
        offer = board_seats.offer_seat(self.founder, self.owner, membership.pk, no_term=True, **chosen)
        board = board_seats._board(self.owner)
        board_seats.accept(person.credential, self.owner, board, offer)
        request = next(request for made, request in board_seats._open_offers(self.owner, board) if made.pk == offer.pk)
        return offer, request

    def test_an_offer_withdrawn_after_the_person_accepted_seats_nobody_and_the_words_say_what_to_do(self):
        """The Coordinator's Home says that a person accepted, until the offer no longer stands: the press is then refused, in words about the Board's decision."""
        offer, request = self.offered_and_accepted(self.candidate, self.member)
        def waits(person):
            with transaction.atomic():
                return len(home_answers._accepted(person, database_now()))
        self.assertEqual((waits(self.founder), waits(self.candidate)), (1, 0))
        offer.declined_at = database_now()
        offer.save(update_fields=["declined_at"])
        self.assertEqual(waits(self.founder), 0)
        with self.assertRaises(S015AuthorityDenied) as refused:
            board_seats.seat(self.founder.credential, self.owner, offer, request)
        self.assertIn("Once the Board has opened", str(refused.exception))
        self.assertNotIn("later release", str(refused.exception))
        self.assertEqual(len(board_seats._board(self.owner)["held"]), 3)

    def test_a_seat_a_trustee_left_is_filled_again_on_the_boards_decision(self):
        """A fourth trustee is seated, another gives notice and leaves today, and the seat they left is filled by a new person."""
        offer, request = self.offered_and_accepted(self.candidate, self.member)
        board_seats.seat(self.founder.credential, self.owner, offer, request)
        mine = models.OrganismMembership.objects.get(living_organism=self.owner, identity=self.founder).pk
        # The trustee seated last before the Board opened leaves. The first one coordinates the Board, and stays.
        leaver = models.CircleParticipation.objects.filter(circle=self.board["circle"]).exclude(
            membership_id__in=[mine, self.member.pk]).order_by("pk").last()
        board = board_seats._board(self.owner)
        board_seats.end_seat(leaver.membership.identity.credential, self.owner, board, leaver.membership_id, "notice",
                             database_now().date())
        self.assertNotIn((leaver.seat_id, leaver.membership_id), board_seats._board(self.owner)["held"])
        newcomer = laws.add_member(self.owner)
        joined = models.OrganismMembership.objects.get(living_organism=self.owner, identity=newcomer)
        # The Board's vote chose the candidate and is used. The newcomer is the members' choice.
        offer, request = self.offered_and_accepted(newcomer, joined, by_members=True)
        self.assertEqual(offer.seat_id, leaver.seat_id)
        board_seats.seat(self.founder.credential, self.owner, offer, request)
        self.assertIn((leaver.seat_id, joined.pk), board_seats._board(self.owner)["held"])

    def test_a_trustee_who_left_is_not_seated_again_on_the_old_offer(self):
        """Direction 132, point 2. An offer seats a person once: after they leave, the same offer takes no new request and seats nobody."""
        offer, request = self.offered_and_accepted(self.candidate, self.member)
        board_seats.seat(self.founder.credential, self.owner, offer, request)
        board = board_seats._board(self.owner)
        board_seats.end_seat(self.candidate.credential, self.owner, board, self.member.pk, "notice", database_now().date())
        self.assertNotIn(self.member.pk, {member for _, member in board_seats._board(self.owner)["held"]})
        before = models.CircleJoinRequest.objects.filter(membership=self.member).count()
        # A fresh consent on the spent offer, through main's own writer. Whether it is refused by an exception
        # or by a refusal receipt, no request may be recorded and nobody may be seated.
        fresh, board = str(uuid4()), board_seats._board(self.owner)
        try:
            with transaction.atomic():
                board_seats._service().request_governance_seat(board_seats.boards.RequestGovernanceSeatCommand(
                    credential=self.candidate.credential, living_organism_uuid=self.owner.organism_id,
                    circle_uuid=board["circle"].circle_uuid, seat_rule_uuid=offer.seat_rule_uuid,
                    seat_id=offer.seat_id, effective_at=database_now(),
                    request_reference="board-seat:" + fresh, idempotency_key=fresh))
        except Exception as refused:  # noqa: BLE001 - any refusal will do; the two counts below are the claim
            self.assertTrue(str(refused) or type(refused).__name__)
        self.assertEqual(models.CircleJoinRequest.objects.filter(membership=self.member).count(), before)
        self.assertNotIn(self.member.pk, {member for _, member in board_seats._board(self.owner)["held"]})
