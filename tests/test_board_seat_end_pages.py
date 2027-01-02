"""The pages for a trustee leaving the Board: their notice, the record of an end that has happened, who is leaving, and who served before."""

import re
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import resolve, reverse

from core import board_seats, models
from intevia.test_postgresql_backend import clock
from src.intevia.services.clock import database_now
from tests import test_board_chooses as chooses
from tests.test_uc1_office_page import signed_in


class EndingPagesTests(SimpleTestCase):
    def page(self, **context):
        address = reverse("board_seat_end", args=[uuid4(), 7])
        request = RequestFactory().get(address)
        request.user = AnonymousUser()
        request.resolver_match = resolve(address)
        return render_to_string("core/board_seat_end.html", dict({
            "organisation": {"short_label": "Alder Beck"}, "back": "/board/", "name": "Kit Vale", "today": "2026-12-24",
            "renew_url": "/renew/", "offices": [], "decisions": []}, **context), request=request)

    def test_the_coordinator_records_an_end_that_has_happened_and_reads_that_the_board_can_vote(self):
        """The page asks why and since when, says who can remove a trustee, and names the offices that end first."""
        page = self.page(
            holder=False, coordinator=True, term={"text": "Term ended on 20 December 2026"}, term_over=True,
            open_board=True, offices=["Treasurer"], below="Without this seat it has 2, fewer than that.")
        self.assertLess(page.index("Without this seat it has 2"), page.index("Why did the seat end?"))
        self.assertEqual(re.findall(r'name="reason" value="(\w+)"', page), ["resigned", "term", "died", "clause"])
        for said in ("An Organisation Coordinator alone cannot remove a trustee who wants to stay.", "The Board can decide that by a vote.",
                     "These Board offices end with the seat: Treasurer.", "Record that the seat has ended"):
            self.assertIn(said, page)
        self.assertIn('max="2026-12-24"', page)
        self.assertNotIn("Give my notice", page)
        self.assertNotIn("Ask the Board", page)

    def test_a_term_still_running_is_no_reason_and_the_trustee_alone_sees_their_notice(self):
        """While the recorded term runs, its end is not among the reasons. A trustee sees only their own notice."""
        waiting = self.page(holder=False, coordinator=True, term={"text": "Term ends 22 December 2029"},
                            term_running=True, open_board=False)
        self.assertNotIn('value="term"', waiting)
        self.assertIn("On the record: Term ends 22 December 2029.", waiting)
        own = self.page(holder=True, coordinator=False)
        self.assertIn("Give my notice", own)
        self.assertNotIn("Why did the seat end?", own)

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

    def test_a_death_is_recorded_from_an_earlier_day_and_members_read_only_the_day(self):
        """The Coordinator's page takes the day it happened and no later one. The Board's page gives the reason to the Coordinator alone."""
        owner, founder, _, _, _, _ = chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        clock.advance_to(database_now() + timedelta(days=9))
        board = board_seats._board(owner)
        today = database_now().date()
        day = today - timedelta(days=3)
        mine = models.OrganismMembership.objects.get(living_organism=owner, identity=founder).pk
        last = models.CircleParticipation.objects.filter(circle=board["circle"]).exclude(membership_id=mine).order_by("pk").last()
        clerk, member = signed_in(founder), signed_in(models.Identity.objects.get(
            pk=models.CircleParticipation.objects.filter(circle=board["circle"]).exclude(
                membership_id__in=[mine, last.membership_id]).get().membership.identity_id))
        page = reverse("board_seat_end", args=[owner.organism_id, last.membership_id])
        home = reverse("circle_page", args=[owner.organism_id, board["circle"].circle_uuid])
        self.assertContains(clerk.get(home), board_seats.HOW_IT_ENDS)
        for sent, said in (({"last_day": today.isoformat()}, board_seats.NEEDS_WHY),
                           ({"reason": "died", "last_day": (today + timedelta(days=1)).isoformat()}, board_seats.NEEDS_PAST_DAY),
                           ({"reason": "died", "last_day": (last.effective_at.date() - timedelta(days=1)).isoformat()}, "took this seat on")):
            self.assertContains(clerk.post(page, sent, follow=True), said)
        self.assertContains(member.post(page, {"reason": "died", "last_day": today.isoformat()}, follow=True), board_seats.NOT_DONE)
        self.assertEqual(len(board_seats._board(owner)["held"]), 3)
        clerk.post(page, {"reason": "died", "last_day": day.isoformat()})
        self.assertEqual(len(board_seats._board(owner)["held"]), 2)
        self.assertContains(clerk.get(home), "They died")
        read = member.get(home)
        self.assertEqual(board_seats.served_before(owner, board)[0]["until"].date(), day)
        self.assertContains(read, f"{day.day} {day:%B %Y}</time>")
        self.assertNotContains(read, "They died")
