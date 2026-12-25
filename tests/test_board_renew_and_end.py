"""A term that ends: the Coordinator renews it, and the earlier end stays on the record."""

from datetime import timedelta

from django.test import TransactionTestCase

from core import board_seats, models
from src.intevia.services.clock import database_now
from tests import test_board_chooses as chooses


class RenewAndNoticeTests(TransactionTestCase):
    def setUp(self):
        self.owner, self.founder, _, _, self.journey, self.result = (
            chooses.BoardChoosesTests.open_board_with_a_carried_decision(self))
        self.board = board_seats._board(self.owner)
        self.today = database_now().date()

    def test_once_the_board_can_vote_a_term_is_renewed_only_on_its_decision_and_the_earlier_end_is_kept(self):
        """A renewal naming no decision is refused; with the Board's decision the new end stands and the old one is still on the record."""
        seat, member = next(held for held in self.board["held"]
                            if held[1] == models.OrganismMembership.objects.get(
                                living_organism=self.owner, identity=self.founder).pk)
        first, later = self.today + timedelta(days=30), self.today + timedelta(days=1125)
        board_seats.record_term(self.founder, self.owner, self.board, member, seat, first, False)
        self.assertIsNone(board_seats.renew_term(self.founder, self.owner, self.board, member, seat, later, False))
        chooses.about(self.owner, self.founder, self.journey, "renew", member, term_ends_on=later)
        made = board_seats.renew_term(self.founder, self.owner, self.board, member, seat, later, False,
                                      decision=str(self.result["post_uuid"]))
        self.assertEqual((made.renewal, made.board_result_uuid), (True, self.result["post_uuid"]))
        rows = board_seats._terms(self.owner, self.board)[(seat, member)]
        self.assertEqual([row.ends_on for row in rows], [later, first])
        self.assertEqual(board_seats.term_words(rows, self.today)["text"], "Term ends " + board_seats._day(later))
