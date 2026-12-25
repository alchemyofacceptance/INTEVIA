"""Direction 129, box 3: asking the Board from a seat, the one vote shown alone, and what the result says of the seat."""

from datetime import date, datetime, timezone
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import resolve, reverse

from core import board_seats, models
from src.intevia.services import cq
from src.intevia.services.clock import database_now
from tests import cq_settings_support as ballots
from tests import test_board_chooses as chooses

ORG = uuid4()
VOTE = {"result": uuid4(), "member": 7, "name": "Sam Reed", "decided_at": datetime(2027, 1, 3, tzinfo=timezone.utc),
        "term": "The term ends on 30 June 2030.", "last_day": date(2027, 1, 31), "url": "/the-vote/"}


class AskTheBoardPagesTests(SimpleTestCase):
    def end_page(self, **context):
        address = reverse("board_seat_end", args=[ORG, 7])
        request = RequestFactory().get(address)
        request.user = AnonymousUser()
        request.resolver_match = resolve(address)
        return render_to_string("core/board_seat_end.html", dict({
            "organisation": {"short_label": "Alder Beck"}, "back": "/board/", "name": "Kit Vale", "today": "2026-12-24",
            "holder": False, "coordinator": True, "open_board": True, "offices": [], "term_over": False,
            "term": {"text": "Term ends 22 December 2029"}}, **context), request=request)

    def test_a_trustees_row_and_a_free_seat_each_offer_to_ask_the_board(self):
        """TAR-1: box 3 asks. On an open Board the row asks the Board to renew or end the seat, and a free seat asks it to choose a trustee."""
        page = render_to_string("core/components/board_seats.html", {"board": {
            "org": ORG, "headline": "Your Board has 3 of 4 trustees.", "lines": [], "coordinator": True, "full": False,
            "by_vote": board_seats.BY_VOTE, "ask": board_seats.ASK["fill"], "apply_url": "/apply/",
            "people": [{"membership": 9, "name": "Sam Reed"}],
            "trustees": [{"name": "Kit Vale", "term": {"text": "Term ends 22 December 2029"}, "url": "/term/",
                          "renew_url": "/term/?renew=yes", "renew_label": board_seats.ASK["renew"],
                          "end_url": "/end/", "end_label": board_seats.ASK["end"]}]}})
        for words in ("Ask the Board to renew this seat", "Ask the Board to end this seat",
                      "Ask the Board to choose a trustee"):
            self.assertIn(words, page)
        self.assertNotIn("Which decision chose this person?", page)

    def test_the_vote_that_chose_a_person_is_shown_alone_with_its_own_button(self):
        """TAR-1: box 3 one vote. A carried vote about a person shows beside their name, with the one press that offers them the seat."""
        page = render_to_string("core/components/board_seats.html", {"board": {
            "org": ORG, "headline": "", "lines": [], "coordinator": True, "full": True, "ready": [VOTE]}})
        self.assertIn("The Board chose Sam Reed", page)
        self.assertIn("Offer the seat to Sam Reed", page)
        self.assertIn(f'name="decision" value="{VOTE["result"]}"', page)
        self.assertNotIn("<select", page)

    def test_ending_on_the_boards_decision_shows_that_vote_and_asks_for_no_choice(self):
        """TAR-1: box 3 end. With the Board's vote carried the page names it, its day and one button; without it, it offers to ask the Board."""
        decided = self.end_page(ready=VOTE)
        self.assertIn("End this seat: the Board decided", decided)
        self.assertIn("31 January 2027", decided)
        self.assertNotIn("<select", decided)
        asking = self.end_page(ask=board_seats.ASK["end"])
        self.assertIn("Ask the Board to end this seat", asking)
        self.assertNotIn("End this seat: the Board decided", asking)


class SeatOutcomeTests(TransactionTestCase):
    def test_the_votes_page_says_what_it_is_about_and_what_happened_to_the_seat(self):
        """TAR-1: box 3 result. Before the vote closes, once it carries, and once the seat is ended, the Topic says each in turn."""
        owner, founder, _, _, _, _ = chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        board = board_seats._board(owner)
        today = database_now().date()
        mine = models.OrganismMembership.objects.get(living_organism=owner, identity=founder).pk
        trustee = next(member for _, member in board["held"] if member != mine)
        people = [place.membership.identity for place in models.CircleParticipation.objects.filter(
            circle=board["circle"]).select_related("membership__identity")]
        thread = board_seats.ask_board(founder.credential, founder, owner, board, "end", trustee, last_day=today)
        about, waiting = board_seats.outcome(owner.organism_id, thread)
        self.assertIn("ending", about)
        self.assertEqual(waiting, "The seat changes only if this vote carries.")
        journey = dict(credential=founder.credential, organism_uuid=owner.organism_id,
                       circle_uuid=board["circle"].circle_uuid, thread_uuid=thread)
        result = ballots.settle(journey, ballots.open_motion(journey, cq.phase(**journey)["version"], people), people)
        self.assertIn("The seat has not ended yet.", board_seats.outcome(owner.organism_id, thread)[1])
        board_seats.end_seat(founder.credential, owner, board, trustee, "decision", today, result=result["post_uuid"])
        self.assertIn("On this vote the seat's end was recorded", board_seats.outcome(owner.organism_id, thread)[1])
        self.assertIsNone(board_seats.outcome(owner.organism_id, uuid4()))
