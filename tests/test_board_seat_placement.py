"""Direction 136, box 1: with fewer than three trustees the Organisation Coordinator places a person, and the record says why."""

from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import resolve, reverse

from core import board_seats, models
from src.intevia.services.clock import database_now
from tests import test_board_chooses as chooses
from tests import test_uc1_office_page as pages


class PlacementTests(TransactionTestCase):
    def setUp(self):
        """An open Board of three. The candidate is a member with no seat."""
        self.owner, self.founder, self.candidate, self.member, _, _ = (
            chooses.BoardChoosesTests.open_board_with_a_carried_decision(self))
        self.address = reverse("board_seat_offer_make", args=[self.owner.organism_id])

    def falls_to_two(self):
        board = board_seats._board(self.owner)
        mine = models.OrganismMembership.objects.get(living_organism=self.owner, identity=self.founder).pk
        leaver = models.CircleParticipation.objects.filter(circle=board["circle"]).exclude(
            membership_id=mine).select_related("membership__identity").order_by("pk").last()
        board_seats.end_seat(leaver.membership.identity.credential, self.owner, board, leaver.membership_id, "notice",
                             database_now().date())

    def test_with_two_trustees_the_coordinator_places_a_person_who_accepts_and_is_seated(self):
        """TAR-1: VY3. The Coordinator presses "Offer a seat" with a term and nothing else; the person accepts, is seated, and the record says it was a placement and why."""
        self.falls_to_two()
        pages.signed_in(self.founder).post(self.address, {"member": self.member.pk, "no_term": "yes"})
        offer = models.BoardSeatOffer.objects.get(membership=self.member)
        self.assertEqual((offer.placed_with, offer.board_result_uuid, offer.members_chose_on), (2, None, None))
        board = board_seats._board(self.owner)
        board_seats.accept(self.candidate.credential, self.owner, board, offer)
        (_, request), = board_seats._open_offers(self.owner, board)
        board_seats.seat(self.founder.credential, self.owner, offer, request)
        self.assertEqual(len(board_seats._board(self.owner)["held"]), 3)
        said, = board_seats._chosen(self.owner, board_seats._board(self.owner))
        self.assertEqual((said["by"], said["why"]), ("Placed by the Organisation Coordinator on",
                                                     "The Board had 2 trustees and could not vote."))

    def test_with_three_trustees_the_same_press_offers_nobody_a_seat(self):
        """TAR-1: direction 136 boundary. With three seated the Coordinator alone places nobody: the page asks for the Board's decision."""
        pages.signed_in(self.founder).post(self.address, {"member": self.member.pk, "no_term": "yes"})
        self.assertFalse(models.BoardSeatOffer.objects.filter(membership=self.member).exists())
        self.assertIsNone(board_seats.offer_seat(self.founder, self.owner, self.member.pk, no_term=True))


class EndingButtonsTests(SimpleTestCase):
    def test_ending_a_seat_at_its_terms_end_is_a_red_button_after_renew(self):
        """TAR-1: direction 136. "End this seat: the term has ended" is main's red button, last in its row."""
        address = reverse("board_seat_end", args=[uuid4(), 7])
        request = RequestFactory().get(address)
        request.user = AnonymousUser()
        request.resolver_match = resolve(address)
        page = render_to_string("core/board_seat_end.html", {
            "organisation": {"short_label": "Alder Beck"}, "back": "/board/", "name": "Kit Vale", "today": "2026-12-24",
            "holder": False, "coordinator": True, "open_board": False, "offices": [], "term_over": True,
            "renew_url": "/renew/", "term": {"text": "Term ended on 20 December 2026"}}, request=request)
        red = page.index('class="button danger"')
        self.assertLess(page.index("Renew the term"), red)
        self.assertIn("End this seat: the term has ended", page[red:red + 120])
