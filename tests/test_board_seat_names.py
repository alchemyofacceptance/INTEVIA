"""Direction 133: a trustee's name stays on their own Board's seats, and the button that ends a seat is red and last."""

from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import resolve, reverse

from core import board_seats, models
from src.intevia.services.clock import database_now
from src.intevia.services.person_names import shown_name_sql
from tests import test_board_chooses as chooses


class TrusteeNameKeptTests(TransactionTestCase):
    def test_a_trustee_whose_name_row_is_cut_keeps_their_name_on_their_own_board_and_nowhere_else(self):
        """TAR-1: VZ2. After the cut the Trustees card and "Served before" still name the trustee; another reader shows "Former member"."""
        owner, founder, candidate, member, _, _ = chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        board = board_seats._board(owner)
        today = database_now().date()
        mine = models.OrganismMembership.objects.get(living_organism=owner, identity=founder).pk
        stays, leaves = models.CircleParticipation.objects.filter(circle=board["circle"]).exclude(
            membership_id=mine).select_related("membership__identity").order_by("pk")
        names = board_seats._names({stays.membership_id, leaves.membership_id})
        self.assertNotIn("Former member", names.values())
        # One trustee leaves today, by their own notice, while they still have their name.
        board_seats.end_seat(leaves.membership.identity.credential, owner, board, leaves.membership_id, "notice", today)
        with connection.cursor() as cursor:
            for person in (stays.membership.identity, leaves.membership.identity, candidate):
                cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])
        board = board_seats._board(owner)
        self.assertIn(names[stays.membership_id], [row["name"] for row in board_seats.trustees(owner, board, today, False)])
        served, = board_seats.served_before(owner, board)
        self.assertEqual(served["name"], names[leaves.membership_id])
        elsewhere, = board_seats._rows(
            f"SELECT {shown_name_sql('p.id')} AS name FROM public.core_identity p WHERE p.id=%s",
            [stays.membership.identity.pk])
        self.assertEqual(elsewhere["name"], "Former member")
        # A member who never held a seat is not kept: the rule is for trustees only.
        self.assertEqual(board_seats._names({member.pk})[member.pk], "Former member")

class EndingButtonTests(SimpleTestCase):
    def test_the_button_that_ends_a_seat_is_red_and_last_and_asking_the_board_keeps_its_look(self):
        """TAR-1: direction 133 point 3. "End this seat: the Board decided" is main's red button after Cancel; "Ask the Board" is not red."""
        address = reverse("board_seat_end", args=[uuid4(), 7])
        request = RequestFactory().get(address)
        request.user = AnonymousUser()
        request.resolver_match = resolve(address)
        shared = {"organisation": {"short_label": "Alder Beck"}, "back": "/board/", "name": "Kit Vale",
                  "today": "2026-12-24", "holder": False, "coordinator": True, "open_board": True, "offices": [],
                  "term_over": False, "term": {"text": "Term ends 22 December 2029"}}
        decided = render_to_string("core/board_seat_end.html", dict(shared, ready={
            "result": uuid4(), "decided_at": database_day(), "last_day": database_day(), "url": "/the-vote/"}),
            request=request)
        red = decided.index('class="button danger"')
        self.assertLess(decided.index("Cancel"), red)
        self.assertIn("End this seat: the Board decided", decided[red:red + 120])
        asking = render_to_string("core/board_seat_end.html", dict(shared, ask=board_seats.ASK["end"]), request=request)
        self.assertNotIn("button danger", asking[asking.index("The Board's decision"):])


def database_day():
    """A fixed day for a page drawn with no database."""
    from datetime import date
    return date(2026, 12, 22)
