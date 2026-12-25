"""Migration 0194: a Board's vote about a seat names the seat and the person, and only that vote changes that seat."""

from datetime import timedelta

from django.test import TransactionTestCase

from core import board_seats, models
from src.intevia.services import cq
from src.intevia.services.clock import database_now
from tests import cq_settings_support as ballots
from tests import test_board_chooses as chooses


class BoardVoteSubjectTests(TransactionTestCase):
    def setUp(self):
        """An open Board of three with one seat free, and one carried vote that is about no seat."""
        self.owner, self.founder, self.candidate, self.member, self.other_vote, self.other_result = (
            chooses.BoardChoosesTests.open_board_with_a_carried_decision(self))
        self.board = board_seats._board(self.owner)
        self.today = database_now().date()
        self.people = [place.membership.identity for place in models.CircleParticipation.objects.filter(
            circle=self.board["circle"]).select_related("membership__identity")]
        mine = models.OrganismMembership.objects.get(living_organism=self.owner, identity=self.founder).pk
        self.seat, self.trustee = next(held for held in self.board["held"] if held[1] != mine)

    def carried(self, act, member, **said):
        """The Coordinator asks the Board, every trustee says yes, and the vote's result is returned."""
        thread = board_seats.ask_board(self.founder.credential, self.founder, self.owner, self.board, act, member, **said)
        journey = dict(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                       circle_uuid=self.board["circle"].circle_uuid, thread_uuid=thread)
        ballot = ballots.open_motion(journey, cq.phase(**journey)["version"], self.people)
        return ballots.settle(journey, ballot, self.people)["post_uuid"]

    def test_the_vote_names_the_person_and_the_seat_and_seats_that_person_only(self):
        """TAR-1: 0194 fill. The words are written from the subject; the carried vote offers the seat to that person and to nobody else."""
        result = self.carried("fill", self.member.pk, no_term=True)
        subject = models.BoardVoteSubject.objects.get(act="fill")
        self.assertIn("The Board chooses", subject.words)
        self.assertIn(f"seat {self.board['seats'].index(subject.seat_id) + 1} of 4", subject.words)
        self.assertIn(board_seats._names({self.member.pk})[self.member.pk], subject.words)
        other = models.OrganismMembership.objects.get(living_organism=self.owner,
                                                      identity=chooses.laws.add_member(self.owner))
        self.assertIsNone(board_seats.offer_seat(self.founder, self.owner, other.pk, decision=str(result), no_term=True))
        offer = board_seats.offer_seat(self.founder, self.owner, self.member.pk, decision=str(result))
        self.assertEqual((offer.seat_id, offer.board_result_uuid), (subject.seat_id, result))

    def test_a_vote_about_something_else_ends_no_seat(self):
        """TAR-1: 0194 photocopier. A carried Board vote with no subject is offered for no seat, and the database refuses it."""
        self.assertEqual(board_seats.decisions(self.owner, self.board, self.founder, "end", self.trustee), [])
        with self.assertRaises(cq.CQRefused) as refused:
            board_seats.end_seat(self.founder.credential, self.owner, self.board, self.trustee, "decision", self.today,
                                 result=self.other_result["post_uuid"])
        self.assertEqual(refused.exception.code, "BOARD_SEAT_VOTE")
        self.assertIn((self.seat, self.trustee), board_seats._board(self.owner)["held"])

    def test_a_vote_to_end_one_trustees_seat_ends_that_seat_and_no_other(self):
        """TAR-1: 0194 end. The vote about one trustee is refused for another, then ends the seat it names on the day it names."""
        result = self.carried("end", self.trustee, last_day=self.today)
        mine = models.OrganismMembership.objects.get(living_organism=self.owner, identity=self.founder).pk
        with self.assertRaises(cq.CQRefused):
            board_seats.end_seat(self.founder.credential, self.owner, self.board, mine, "decision", self.today,
                                 result=result)
        board_seats.end_seat(self.founder.credential, self.owner, self.board, self.trustee, "decision", self.today,
                             result=result)
        self.assertNotIn((self.seat, self.trustee), board_seats._board(self.owner)["held"])
        self.assertTrue(board_seats.used(self.owner, result))

    def test_a_renewal_takes_the_term_the_trustees_voted_on(self):
        """TAR-1: 0194 renew. The new term is the one in the vote, whatever date is given afterwards, and the vote is used once."""
        voted, typed = self.today + timedelta(days=1095), self.today + timedelta(days=3650)
        board_seats.record_term(self.founder, self.owner, self.board, self.trustee, self.seat, self.today, False)
        result = self.carried("renew", self.trustee, term_ends_on=voted)
        made = board_seats.renew_term(self.founder, self.owner, self.board, self.trustee, self.seat, typed, False,
                                      decision=str(result))
        self.assertEqual((made.ends_on, made.board_result_uuid), (voted, result))
        self.assertIsNone(board_seats.renew_term(self.founder, self.owner, self.board, self.trustee, self.seat, typed,
                                                 False, decision=str(result)))
