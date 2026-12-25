"""The pages for a trustee leaving the Board: three ways to end a seat, who is leaving, and who served before."""

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import resolve, reverse

from core import board_seats, models
from src.intevia.services.clock import database_now
from tests import test_board_chooses as chooses


class EndingPagesTests(SimpleTestCase):
    def page(self, **context):
        address = reverse("board_seat_end", args=[uuid4(), 7])
        request = RequestFactory().get(address)
        request.user = AnonymousUser()
        request.resolver_match = resolve(address)
        return render_to_string("core/board_seat_end.html", dict({
            "organisation": {"short_label": "Alder Beck"}, "back": "/board/", "name": "Kit Vale", "today": "2026-12-24",
            "renew_url": "/renew/", "offices": [], "decisions": []}, **context), request=request)

    def test_the_coordinator_sees_three_ways_to_end_a_seat_each_asking_the_last_day(self):
        """An ended term and an open Board each give a button and a last day; the warning and the offices that end are said first."""
        page = self.page(
            holder=False, coordinator=True, term={"text": "Term ended on 20 December 2026"}, term_over=True,
            open_board=True, ask="Ask the Board to end this seat", offices=["Treasurer"],
            below="The Board has 3 trustees and needs at least 3. Without this seat it has 2, and cannot decide "
                  "until the seat is filled again.")
        self.assertLess(page.index("Without this seat it has 2"), page.index("Their own notice"))
        self.assertIn("These Board offices end with the seat: Treasurer.", page)
        self.assertIn("INTEVIA cannot give it for them.", page)
        self.assertIn("End this seat: the term has ended", page)
        self.assertIn("Ask the Board to end this seat", page)
        self.assertNotIn("Which decision", page)
        self.assertEqual(page.count('name="last_day"'), 2)
        self.assertNotIn("Give my notice", page)

    def test_a_term_still_running_gives_no_button_and_the_trustee_alone_sees_their_notice(self):
        """While the recorded term runs the Coordinator is told when the button opens. A trustee sees only their own notice."""
        waiting = self.page(holder=False, coordinator=True, term={"text": "Term ends 22 December 2029"},
                            term_over=False, open_board=False)
        self.assertNotIn("End this seat: the term has ended", waiting)
        self.assertIn("from the day the recorded term ends", waiting)
        own = self.page(holder=True, coordinator=False)
        self.assertIn("Give my notice", own)
        self.assertNotIn("The Board's decision", own)

    def test_the_boards_page_says_who_is_leaving_and_who_served_before(self):
        """A trustee with a last day to come is marked and cannot be ended twice; a former trustee is listed with their dates and the reason."""
        board = {"headline": "Your Board has 3 of 4 trustees.", "lines": [], "trustees": [
            {"name": "Kit Vale", "term": {"text": "Term ends 22 December 2029"}, "leaves_on": date(2026, 12, 31)}],
            "served": [{"name": "Mira Alder", "since": datetime(2026, 1, 5, tzinfo=timezone.utc),
                        "until": datetime(2026, 12, 23, tzinfo=timezone.utc), "why": "Their own notice"}]}
        page = render_to_string("core/components/board_seats.html", {"board": board})
        self.assertIn("Leaves the Board after 31 December 2026.", page)
        self.assertNotIn("End this seat", page)
        self.assertLess(page.index("Served before"), page.index("Mira Alder"))
        self.assertIn("5 January 2026", page)
        self.assertIn("Their own notice", page)


class LeavingRecordTests(TransactionTestCase):
    def test_a_trustee_who_left_is_listed_under_served_before_and_one_still_to_leave_is_not(self):
        """After a notice for today the trustee is under "Served before" with the reason. With a later last day they are still a trustee, marked as leaving."""
        owner, founder, _, _, _, _ = chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        board = board_seats._board(owner)
        today = database_now().date()
        mine = models.OrganismMembership.objects.get(living_organism=owner, identity=founder).pk
        first, last = models.CircleParticipation.objects.filter(circle=board["circle"]).exclude(
            membership_id=mine).order_by("pk")
        board_seats.end_seat(last.membership.identity.credential, owner, board, last.membership_id, "notice", today)
        board_seats.end_seat(first.membership.identity.credential, owner, board, first.membership_id, "notice",
                             today + timedelta(days=7))
        board = board_seats._board(owner)
        served, = board_seats.served_before(owner, board)
        self.assertEqual((served["member"], served["why"]), (last.membership_id, "Their own notice"))
        rows = board_seats.trustees(owner, board, today, True)
        leaving, = [row for row in rows if row.get("leaves_on")]
        self.assertEqual(leaving["leaves_on"], today + timedelta(days=7))
        self.assertNotIn("end_url", leaving)
