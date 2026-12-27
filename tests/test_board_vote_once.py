"""Direction 140, box 2: one vote, one change. A result is used once, a declined seat needs a new vote, and the database holds both."""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.test import TransactionTestCase

from core import board_seats, models
from src.intevia.services.clock import database_now
from tests import test_board_vote_subject as subjects


class BoardVoteOnceTests(TransactionTestCase):
    def setUp(self):
        subjects.BoardVoteSubjectTests.setUp(self)

    def carried(self, act, member, **said):
        return subjects.BoardVoteSubjectTests.carried(self, act, member, **said)

    def test_a_declined_seat_needs_a_new_vote(self):
        """TAR-1, direction 140, box 2: the reported fault was a second seat offer after a decline. The repeat returns no offer, the outcome says to ask the Board again, and the database refuses a second offer for that result."""
        result = self.carried("fill", self.member.pk, no_term=True)
        offer = board_seats.offer_seat(self.founder, self.owner, self.member.pk, decision=str(result))
        models.BoardSeatOffer.objects.filter(pk=offer.pk).update(declined_at=database_now())
        self.assertIsNone(board_seats.offer_seat(self.founder, self.owner, self.member.pk, decision=str(result)))
        self.assertIn("ask the Board again", board_seats.outcome(self.owner.organism_id, offer.board_thread_uuid)[-1])
        with self.assertRaises(IntegrityError), transaction.atomic():
            models.BoardSeatOffer.objects.create(
                living_organism=self.owner, membership_id=self.member.pk, seat_rule_uuid=offer.seat_rule_uuid,
                seat_id=offer.seat_id, offered_at=database_now(), offered_by=self.founder, board_result_uuid=result)
        self.assertEqual(models.BoardSeatOffer.objects.filter(board_result_uuid=result).count(), 1)

    def test_one_vote_renews_one_term_and_the_recorded_term_is_the_one_said(self):
        """TAR-1, direction 140, box 2: the reported faults were concurrent renewals writing two terms and an empty form date causing failure. The tested repeat makes no second term, the database refuses another, and the sentence uses the date recorded by the vote."""
        ends = self.today + timedelta(days=700)
        result = self.carried("renew", self.trustee, term_ends_on=ends)
        made = board_seats.renew_term(self.founder, self.owner, self.board, self.trustee, self.seat, None, False,
                                      decision=str(result))
        self.assertEqual((made.ends_on, made.board_result_uuid), (ends, result))
        self.assertEqual(board_seats.term_said(made), f"it ends on {board_seats._day(ends)}.")
        self.assertIsNone(board_seats.renew_term(self.founder, self.owner, self.board, self.trustee, self.seat, None,
                                                 False, decision=str(result)))
        with self.assertRaises(IntegrityError), transaction.atomic():
            board_seats.record_term(self.founder, self.owner, self.board, self.trustee, self.seat, ends, False,
                                    renewal=True, board_result_uuid=result)
        self.assertEqual(models.BoardSeatTerm.objects.filter(board_result_uuid=result).count(), 1)
