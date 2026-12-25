"""An old page never cuts short a trustee's term that was recorded since (direction 209)."""
from datetime import date

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class OldTermPageTests(TransactionTestCase):
    def test_a_page_that_showed_no_term_does_not_replace_a_term_recorded_since(self):
        """The page says "No end date recorded". The term is then recorded to 2030. The old page's press for 2027
        changes nothing and shows the term as it is now; read again, the same press is the Coordinator's own."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=people[2]).pk
        founder, address = signed_in(people[0]), reverse("board_seat_term", args=[lo.organism_id, member])
        old = founder.get(address)
        self.assertContains(old, "No end date recorded")
        held = board_seats._board(lo)
        seat = next(seat for seat, holder in held["held"] if holder == member)
        board_seats.record_term(people[0], lo, held, member, seat, date(2030, 1, 1), False)
        pressed = founder.post(address, {"term_ends_on": "2027-01-01", "shown": old.context["shown"]})
        self.assertContains(pressed, "has changed since this page was shown", status_code=400)
        self.assertContains(pressed, "Term ends 1 January 2030", status_code=400)

        def ends():
            return board_seats._terms(lo, held)[(seat, member)][0].ends_on
        self.assertEqual(ends(), date(2030, 1, 1))
        self.assertEqual(founder.post(address, {"term_ends_on": "2027-01-01", "shown": pressed.context["shown"]}).status_code, 302)
        self.assertEqual(ends(), date(2027, 1, 1))
