"""Nominate from the Board's page: who can be chosen, and how each nomination is described."""
from django.test import SimpleTestCase, TransactionTestCase

from core import election_nominate
from tests import test_first_law as fixtures


class StandingTests(SimpleTestCase):
    def test_each_nomination_says_where_it_stands(self):
        """TAR-1: direction 120 box 2. The card tells a trustee who has accepted and who has yet to answer."""
        row = {"withdrawn": False, "stood": False, "accepted": False}
        self.assertEqual([election_nominate.standing(row | change) for change in (
            {}, {"accepted": True}, {"stood": True}, {"withdrawn": True})],
            ["Asked, and has not answered yet", "Accepted", "Put their own name forward", "Withdrawn"])


class TrusteeListTests(TransactionTestCase):
    open_board = fixtures.FirstLawTests.open_board

    def test_every_sitting_trustee_can_be_chosen(self):
        """TAR-1: capture VT1. The list a trustee chooses from is the Board's five sitting trustees."""
        lo, scope, people, officer, board, category = self.open_board()
        listed = {row["person"] for row in election_nominate.trustees(board["circle_uuid"])}
        self.assertEqual(listed, {person.identity_id for person in people})


for _name, _value in vars(fixtures.authority.CQAuthorityTests).items():
    if not _name.startswith(("test", "__")):
        setattr(TrusteeListTests, _name, _value)
