"""A trustee leaves the Board: by their own notice, at a recorded term's end, or by the Board's carried decision."""

from datetime import timedelta

from django.test import TransactionTestCase

from core import board_seats, models
from src.intevia.services import cq
from src.intevia.services.clock import database_now
from tests import test_board_chooses as chooses


class BoardSeatEndsTests(TransactionTestCase):
    def setUp(self):
        self.owner, self.founder, _, _, self.journey, self.result = (
            chooses.BoardChoosesTests.open_board_with_a_carried_decision(self))
        self.board = board_seats._board(self.owner)
        self.today = database_now().date()
        mine = models.OrganismMembership.objects.get(living_organism=self.owner, identity=self.founder).pk
        # The trustee seated last leaves. The first one seated coordinates the Board in this sample, and stays.
        first, last = models.CircleParticipation.objects.filter(circle=self.board["circle"]).exclude(
            membership_id=mine).order_by("pk")
        self.seat, self.member = last.seat_id, last.membership_id
        self.holder, self.other = last.membership.identity, first.membership.identity

    def held(self):
        return board_seats._board(self.owner)["held"]

    def test_a_trustee_gives_their_own_notice_and_the_seat_ends_that_day_though_the_board_is_then_short(self):
        """Nobody else can give it. The trustee's notice for today ends the seat at once, below the smallest Board too."""
        with self.assertRaises(cq.CQRefused):
            board_seats.end_seat(self.other.credential, self.owner, self.board, self.member, "notice", self.today)
        self.assertIn("needs at least 3", board_seats.below_smallest(self.owner, self.board))
        answer = board_seats.end_seat(self.holder.credential, self.owner, self.board, self.member, "notice", self.today)
        self.assertEqual(answer["effect"], "DATED")
        self.assertNotIn((self.seat, self.member), self.held())
        self.assertEqual(len(self.held()), 2)

    def test_a_notice_for_a_later_day_keeps_the_seat_until_then_and_no_past_day_is_taken(self):
        """Yesterday is refused. A last day next week is recorded, and the trustee still holds the seat today."""
        with self.assertRaises(cq.CQRefused):
            board_seats.end_seat(self.holder.credential, self.owner, self.board, self.member, "notice",
                                 self.today - timedelta(days=1))
        later = self.today + timedelta(days=7)
        board_seats.end_seat(self.holder.credential, self.owner, self.board, self.member, "notice", later)
        self.assertIn((self.seat, self.member), self.held())
        ending = models.CircleParticipationEnd.objects.get(participation__membership_id=self.member,
                                                           participation__circle=self.board["circle"])
        self.assertEqual(ending.effective_at.date(), later + timedelta(days=1))

    def test_the_coordinator_ends_a_seat_only_once_its_recorded_term_has_ended(self):
        """With the term still running the database refuses. With a term that ended today, the seat ends, and only the Coordinator can do it."""
        board_seats.record_term(self.founder, self.owner, self.board, self.member, self.seat,
                                self.today + timedelta(days=30), False)
        with self.assertRaises(cq.CQRefused):
            board_seats.end_seat(self.founder.credential, self.owner, self.board, self.member, "term", self.today)
        board_seats.record_term(self.founder, self.owner, self.board, self.member, self.seat, self.today, False)
        with self.assertRaises(cq.CQRefused):
            board_seats.end_seat(self.other.credential, self.owner, self.board, self.member, "term", self.today)
        board_seats.end_seat(self.founder.credential, self.owner, self.board, self.member, "term", self.today)
        self.assertNotIn((self.seat, self.member), self.held())

    def test_the_coordinator_ends_a_seat_on_the_boards_carried_decision_and_on_nothing_else(self):
        """A decision that is not the Board's is refused. Its own carried decision ends the seat, and the record names it."""
        with self.assertRaises(cq.CQRefused):
            board_seats.end_seat(self.founder.credential, self.owner, self.board, self.member, "decision", self.today,
                                 result=self.journey["thread_uuid"])
        chooses.about(self.owner, self.founder, self.journey, "end", self.member, last_day=self.today)
        listed, = board_seats.decisions(self.owner, self.board, self.founder)
        answer = board_seats.end_seat(self.founder.credential, self.owner, self.board, self.member, "decision",
                                      self.today, result=listed["result"])
        self.assertNotIn((self.seat, self.member), self.held())
        act, = board_seats._rows("""SELECT facts->>'reason' AS reason, facts->>'result' AS result,
            authority_source->>'kind' AS kind FROM public.core_cqact WHERE act_uuid=%s""", [answer["act"]])
        self.assertEqual((act["reason"], act["result"], act["kind"]), ("decision", str(listed["result"]), "OFFICE"))
