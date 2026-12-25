"""Every trustee's seat has a term's end: asked with the offer, added for seats already filled, kept when changed, and told in time."""

from datetime import date, timedelta

from django.test import SimpleTestCase, TransactionTestCase

from core import board_seats, models
from src.intevia.services.clock import database_now
from tests import test_law_acts as laws


class TermWordsTests(SimpleTestCase):
    def test_the_constitutions_own_words_give_the_length_of_a_term(self):
        """"Three years" in the constitution is thirty-six months, and the end is counted to the same day of the month."""
        self.assertEqual(board_seats.term_months("term of office of three (3) years"), 36)
        self.assertEqual(board_seats.term_months("serve for 18 months"), 18)
        self.assertIsNone(board_seats.term_months("until the next meeting"))
        self.assertEqual(board_seats._after(date(2026, 12, 22), 36), date(2029, 12, 22))
        self.assertEqual(board_seats.term_words([], date(2026, 12, 23))["text"], "No end date recorded")


class BoardTermTests(TransactionTestCase):
    def setUp(self):
        self.owner, self.founder = laws.ordinary_birth(board_seats=4)
        self.today = database_now().date()

    def membership(self, person):
        return models.OrganismMembership.objects.get(living_organism=self.owner, identity=person)

    def test_a_seat_is_offered_only_with_its_terms_end_and_the_member_reads_it_first(self):
        """An offer that says nothing of the term is refused; with a date, the date is on the offer before anyone accepts."""
        member = self.membership(laws.add_member(self.owner))
        self.assertIsNone(board_seats.offer_seat(self.founder, self.owner, member.pk))
        ends = self.today + timedelta(days=1095)
        offer = board_seats.offer_seat(self.founder, self.owner, member.pk, term_ends_on=ends)
        board = board_seats._board(self.owner)
        rows = board_seats._terms(self.owner, board)[(offer.seat_id, member.pk)]
        self.assertEqual(board_seats.term_words(rows, self.today)["text"], "Term ends " + board_seats._day(ends))
        none = self.membership(laws.add_member(self.owner))
        other = board_seats.offer_seat(self.founder, self.owner, none.pk, no_term=True)
        rows = board_seats._terms(self.owner, board)[(other.seat_id, none.pk)]
        self.assertEqual(board_seats.term_words(rows, self.today)["text"], "Your constitution sets no term.")

    def test_the_founders_own_seat_has_no_end_until_it_is_added_and_a_change_keeps_the_earlier_date(self):
        """A seat filled at Birth reads "No end date recorded"; once added and then changed, the earlier date and who changed it stay."""
        board = board_seats._board(self.owner)
        (seat, member), = board["held"]
        first, = board_seats.trustees(self.owner, board, self.today, True)
        self.assertEqual(first["term"]["text"], "No end date recorded")
        early, late = self.today + timedelta(days=400), self.today + timedelta(days=800)
        board_seats.record_term(self.founder, self.owner, board, member, seat, early, False)
        board_seats.record_term(self.founder, self.owner, board, member, seat, late, False)
        now, = board_seats.trustees(self.owner, board, self.today, True)
        self.assertEqual(now["term"]["text"], "Term ends " + board_seats._day(late))
        self.assertIn("Changed from " + board_seats._day(early), now["term"]["changed"])
        self.assertEqual(models.BoardSeatTerm.objects.filter(living_organism=self.owner).count(), 2)

    def test_the_coordinator_is_told_from_ninety_days_before_and_nobody_is_removed_when_a_term_ends(self):
        """A term ending in 90 days is told; one that has ended is told as ended; the trustee still holds the seat."""
        from types import SimpleNamespace

        board = board_seats._board(self.owner)
        (seat, member), = board["held"]
        request = SimpleNamespace(intevia_identity=self.founder, user=self.founder.credential)
        board_seats.record_term(self.founder, self.owner, board, member, seat, self.today + timedelta(days=91), False)
        self.assertEqual(board_seats.term_notices(request, self.owner.organism_id), [])
        board_seats.record_term(self.founder, self.owner, board, member, seat, self.today + timedelta(days=90), False)
        soon, = board_seats.term_notices(request, self.owner.organism_id)
        self.assertIn("in 90 days", soon["message"])
        ended = self.today - timedelta(days=1)
        board_seats.record_term(self.founder, self.owner, board, member, seat, ended, False)
        late, = board_seats.term_notices(request, self.owner.organism_id)
        self.assertIn("term ended on " + board_seats._day(ended) + ". Renew the term, or end the seat.", late["message"])
        self.assertEqual(len(board_seats._board(self.owner)["held"]), 1, "INTEVIA removes nobody when a term ends.")
