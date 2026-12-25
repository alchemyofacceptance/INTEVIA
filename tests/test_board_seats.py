"""Trustees take their seats: what the Coordinator and the offered member see, and the journey on a real database."""

from datetime import datetime, timezone
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import reverse

from core import board_seats, models

ORG, OFFER = uuid4(), uuid4()
WHEN = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


class BoardSeatPageTests(SimpleTestCase):
    def test_the_board_says_how_many_trustees_it_has_and_what_it_needs_to_vote(self):
        """Below three trustees the page says the Board can vote once three are seated; from three it stops saying so."""
        self.assertEqual(board_seats.headline(1, 7),
                         "Your Board has 1 of 7 trustees. It can vote once three have taken their seats.")
        self.assertEqual(board_seats.headline(3, 7), "Your Board has 3 of 7 trustees.")

    def test_only_the_coordinator_is_offered_the_form_and_a_person_who_has_not_joined_is_sent_to_the_apply_link(self):
        """The Coordinator picks from the members and is told how someone joins first; another reader sees the count alone."""
        board = {"org": ORG, "headline": board_seats.headline(1, 7), "coordinator": True, "full": False,
                 "people": [{"membership": 4, "name": "Mira Alder"}], "apply_url": "/apply-settings/", "offers": []}
        page = render_to_string("core/components/board_seats.html", {"board": board})
        self.assertIn(">Mira Alder</option>", page)
        self.assertIn(reverse("board_seat_offer_make", args=[ORG]), page)
        self.assertIn("Someone who has not joined yet joins first.", page)
        reader = render_to_string("core/components/board_seats.html",
                                  {"board": {"org": ORG, "headline": board_seats.headline(1, 7)}})
        self.assertIn("Your Board has 1 of 7 trustees.", reader)
        self.assertNotIn("Offer a seat", reader)

    def test_a_person_is_seated_only_after_they_accept(self):
        """An offer still waiting has no seating button; an accepted one offers the Coordinator "Seat this trustee"."""
        def page(accepted):
            row = {"name": "Mira Alder", "offer": OFFER, "offered_at": WHEN, "accepted_at": WHEN if accepted else None}
            return render_to_string("core/components/board_seats.html", {"board": {
                "org": ORG, "headline": "", "coordinator": True, "full": True, "offers": [row]}})
        self.assertNotIn("Seat this trustee", page(False))
        self.assertIn("Not a trustee until they accept and you confirm.", page(False))
        self.assertIn(reverse("board_seat_confirm", args=[ORG, OFFER]), page(True))

    def test_the_home_page_tells_the_person_who_offered_and_that_nothing_happens_unless_they_accept(self):
        """The offered member reads who offered the seat and a link to the offer; after accepting, that confirmation is awaited."""
        offer = {"by": "Rowan Fell", "accepted": False, "url": "/the-offer/"}
        page = render_to_string("core/components/seat_offer_notice.html", {"offer": offer})
        self.assertIn("Rowan Fell has offered you a seat on the Board.", page)
        self.assertIn("You are a trustee only if you accept.", page)
        self.assertIn('href="/the-offer/"', page)
        accepted = render_to_string("core/components/seat_offer_notice.html", {"offer": dict(offer, accepted=True)})
        self.assertIn("once the Organisation Coordinator confirms it", accepted)
        self.assertNotIn("Read the offer", accepted)


class BoardSeatJourneyTests(TransactionTestCase):
    def test_offer_accept_and_confirm_seat_a_second_trustee_by_mains_two_acts(self):
        """The Coordinator offers, the member accepts and the Coordinator confirms; the member then holds the seat by main's own decision. A declined seat can be offered again."""
        from tests import test_law_acts as law

        owner, founder = law.ordinary_birth(board_seats=3)
        member, other = law.add_member(owner), law.add_member(owner)

        def membership(person):
            return models.OrganismMembership.objects.get(living_organism=owner, identity=person)

        self.assertIsNone(board_seats.offer_seat(member, owner, membership(other).pk, no_term=True),
                          "Only the Organisation Coordinator may offer a seat.")
        refused = board_seats.offer_seat(founder, owner, membership(other).pk, no_term=True)
        models.BoardSeatOffer.objects.filter(pk=refused.pk).update(declined_at=refused.offered_at)
        offer = board_seats.offer_seat(founder, owner, membership(member).pk, no_term=True)
        self.assertEqual(offer.seat_id, refused.seat_id, "A declined seat is free to offer again.")
        board = board_seats._board(owner)
        board_seats.accept(member.credential, owner, board, offer)
        (found, request), = board_seats._open_offers(owner, board)
        self.assertEqual(found.pk, offer.pk)
        self.assertEqual(len(board_seats._board(owner)["held"]), 1, "Accepting seats nobody.")
        board_seats.seat(founder.credential, owner, offer, request)
        place = models.CircleParticipation.objects.get(circle=board["circle"], membership=membership(member))
        self.assertEqual((place.seat_id, place.decision.constitutional_route), (offer.seat_id, "APPOINTMENT"))
        self.assertEqual(board_seats._open_offers(owner, board_seats._board(owner)), [])
