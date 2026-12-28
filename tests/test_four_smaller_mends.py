"""Four smaller mends on the road to an open Board (direction 334, box 3; owed rows C1-2226, C1-2229, C1-2230, C1-2231)."""
from unittest import mock
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import board_offices, board_seats, election_rule, models
from tests.test_the_clerk_opens_the_board import Clerk, text
from tests.test_the_coordinator_asks_the_board import newcomer
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import board_with_a_confirmed_constitution, switch_voting_on, yes_to_every_suggestion

ADD, SWITCH = "Add this office", "Switch voting on"
OFFICERS = "14.2 The trustees shall elect from among their number a Chair and a Treasurer."


def names(lo):
    return [row["code"] for row in election_rule.offices(lo.organism_id)]


def board_page(clerk):
    return text(clerk.client.get(reverse("circle_page", args=[clerk.lo.organism_id, clerk.board.circle_uuid])))


@override_settings(ALLOWED_HOSTS=["testserver"])
class FourSmallerMendsTests(TransactionTestCase):
    def test_no_office_is_offered_once_voting_is_on_and_the_page_says_why(self):
        """C1-2226. With voting off the press adds it. With voting on there is no button, and an old page's press gets words."""
        clerk = Clerk(voting=False)
        page = reverse("board_offices", args=[clerk.lo.organism_id])
        shown = text(clerk.client.get(page))
        self.assertIn(ADD, shown)
        self.assertNotIn("Voting is on", shown)
        press = lambda code: clerk.client.post(page, {"office": code, "clause": "12.3", "key": str(uuid4())})
        self.assertEqual((press("CHAIR").status_code, names(clerk.lo)), (303, ["CHAIR"]))
        switch_voting_on(clerk.client, clerk.lo)
        shown = text(clerk.client.get(page))
        self.assertNotIn(ADD, shown)
        self.assertIn(board_offices.VOTING_ON, shown)
        self.assertNotIn(board_offices.NOT_ADDED, shown)
        for old in (press("SECRETARY"), clerk.client.post(page, {"do": "found", "yes_SECRETARY": "yes", "found_key": str(uuid4())})):
            self.assertEqual(old.status_code, 409)
            self.assertIn(board_offices.NOT_ADDED, text(old))
            self.assertIn(board_offices.VOTING_ON, text(old))
        # Voting goes on between the page's own look and main's: main refuses, and the page still answers in words.
        with mock.patch.object(board_offices, "voting_on", return_value=False):
            late = press("SECRETARY")
        self.assertEqual((late.status_code, names(clerk.lo)), (409, ["CHAIR"]))
        self.assertIn(board_offices.VOTING_ON, text(late))
        reader = text(signed_in(clerk.trustees[0]).get(page))
        self.assertIn("Only an Organisation Coordinator can add an office.", reader)

    def test_the_switch_names_the_offices_that_are_not_added_and_does_not_stop(self):
        """C1-2226. Two offices in the constitution: both are named, then the one left, then none. The press works throughout."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        models.ConstitutionClause.objects.create(reading=models.ConstitutionImport.objects.get(living_organism=lo), position=2, number="14",
                                                 heading="Officers", words=OFFICERS, checked=True)
        yes_to_every_suggestion(lo, people[0])
        client, page = signed_in(people[0]), reverse("circle_page", args=[lo.organism_id, board.circle_uuid])
        shown = client.get(page)
        self.assertIn("Your constitution names offices that are not added yet: Chair, Treasurer.", text(shown))
        self.assertIn("Once voting is on, no office can be added.", text(shown))
        self.assertContains(shown, reverse("board_offices", args=[lo.organism_id]))
        board_offices.add_office(people[0].credential, lo.organism_id, uuid4(), "CHAIR", "14.2", "1")
        shown = client.get(page)
        self.assertIn("Your constitution names an office that is not added yet: Treasurer.", text(shown))
        self.assertIn(SWITCH, text(shown))
        switch_voting_on(client, lo, shown)
        after = text(client.get(page))
        self.assertNotIn(SWITCH, after)
        self.assertNotIn("not added yet", after)

    def test_a_board_of_three_reads_how_many_are_asked(self):
        """C1-2230. Main's own sentence, for the trustees seated now. One seated meanwhile does not undo the press."""
        clerk = Clerk(voting=False)
        said = "With your 3 trustees, 3 must take part. Your rule alone gives 2. INTEVIA asks for at least three people to take part, so it uses 3."
        first = clerk.client.get(reverse("circle_page", args=[clerk.lo.organism_id, clerk.board.circle_uuid]))
        self.assertIn(said, text(first))
        place = newcomer(clerk)
        clerk.client.post(reverse("board_seat_offer_make", args=[clerk.lo.organism_id]), {"member": place, "no_term": "yes"})
        offer = models.BoardSeatOffer.objects.get(membership_id=place)
        member = signed_in(models.OrganismMembership.objects.get(pk=place).identity)
        member.post(reverse("board_seat_offer", args=[clerk.lo.organism_id, offer.offer_uuid]), {"answer": "accept"})
        clerk.client.post(reverse("board_seat_confirm", args=[clerk.lo.organism_id, offer.offer_uuid]))
        self.assertIn("With your 4 trustees, 3 must take part.", board_page(clerk))
        switch_voting_on(clerk.client, clerk.lo, first)
        self.assertIn("Enough trustees are seated and voting is on.", board_page(clerk))

    def test_opening_with_voting_off_says_that_the_board_was_not_opened(self):
        """C1-2231. From an old page: the words say what did not happen, why, and what to do. The Board stays closed."""
        clerk = Clerk(voting=False)
        said = text(clerk.press())
        self.assertIn("The Board was not opened, because voting is off. Switch voting on from the Board's page, then open the Board. "
                      "Nothing has changed.", said)
        self.assertNotIn("operative voting", said)
        self.assertEqual(board_seats._board(clerk.lo)["circle"].state, clerk.board.state)
        self.assertIn(SWITCH, board_page(clerk))


class TheWordsForNoTests(SimpleTestCase):
    def test_no_seat_and_no_vote_on_the_board(self):
        """C1-2229. The person is still a member, whose vote counts when the members vote."""
        said = render_to_string("core/founding/on_that_board.html", {"answer": "no", "name": "Riverside Trust", "seats": "five", "can_vote_at": "three"})
        self.assertIn("<strong>No:</strong> You hold no seat, and no vote on the Board. You offer", said)
