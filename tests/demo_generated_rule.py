"""An applied Chair election rule must not finish a writing lesson."""
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from types import SimpleNamespace
from core import board_confirmation, board_offices
from tests.test_who_marks_an_election_rule_prepared import stated, signed_in
from core.demo_steps import steps_for
from src.intevia.services import cq, discussion
from tests import test_demonstration as demo
from tests.demo_board_fixture import founding, join, fx


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class GeneratedRule(TransactionTestCase):
    sql = demo.DemoBoardTests.sql
    vote = demo.DemoBoardTests.vote
    press = demo.DemoBoardTests.press
    results = demo.DemoBoardTests.results
    topic = demo.DemoBoardTests.topic

    def test_rule(self):
        switch = fx.switch_voting_on

        def add_chair(client, lo):
            board_offices.add_office(lo.founder_identity.credential, lo.organism_id, uuid4(), "CHAIR", "16", "1")
            return switch(client, lo)

        with founding(), patch.object(fx.law, "add_member", join), patch.object(fx, "switch_voting_on", add_chair):
            self.lo, scope, people, board = fx.board_with_clause([("majority", fx.MAJORITY), ("term", "The trustees elect a Chair for one year")], seats=4)
        self.owner, *self.peers = people
        self.org = self.lo.organism_id
        board_scope = scope | {"circle_uuid": board.circle_uuid}
        discussion.ensure_board(**board_scope, request_uuid=uuid4())
        self.board = discussion._board_id(self.org, board.circle_uuid)
        category = next(c["category_uuid"] for c in discussion.board_categories(**board_scope)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        thread = board_confirmation.open_vote(scope["credential"], self.org, (board.circle_uuid, category))
        self.vote(board_scope | {"thread_uuid": thread}, ["QUALIFIED"] * 4)
        clerk = SimpleNamespace(board=board, client=signed_in(self.owner), org=self.org)
        stated(clerk, clause="16")
        self.vote(board_scope | {"thread_uuid": clerk.thread}, ["QUALIFIED"] * 4)
        credit = steps_for(self.owner)
        self.assertIsNotNone(credit["rules_confirmed"])
        self.assertIsNone(credit["decision_carried"])
        self.assertIsNone(credit["decision_lost"])
        print("Chair election rule carried. Neither writing step credited.")
