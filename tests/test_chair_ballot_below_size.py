"""Direction 147, box 2: the Chair's ballot. A Board that falls below its smallest size while it elects its Chair appoints no Chair (migration 0200)."""

import json
from uuid import uuid4

from django.test import TransactionTestCase

from core import board_seats, models
from src.intevia.services import circle_commands
from src.intevia.services.clock import database_now
from tests import cq_authority_support as board
from tests import election_support as fx
from tests import test_cq_clarity as clarity
from tests import test_law_acts as law


class ChairBallotBelowSizeTests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic

    def test_a_board_that_falls_below_its_smallest_size_during_the_ballot_elects_no_chair(self):
        """TAR-1: Alpha-9's case. A ballot for the Chair opened with four trustees where four are needed, one left, and three still appointed the Chair. The ballot now closes as not counted, and nobody is Chair."""
        rules = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=5, elected=(), board_minimum=None)
        circle = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        citation = fx.provision(founder, lo, rules, board_minimum=4)
        scope = {"credential": founder.credential, "organism_uuid": lo.organism_id}
        chair = fx.define_office(lo, founder, "CHAIR", "GOVERNANCE", "Chair", citation, board_members=True)
        fx.enable_voting(scope)
        second, third, fourth = (board.seat_trustee(lo, founder, circle, number) for number in (1, 2, 3))
        circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        board.appoint_board_coordinator(lo, circle, founder, second)
        self.assertEqual(board_seats.lawful_smallest(lo), 4, "The sample constitution must ask for four trustees.")
        # The Board calls the election for its Chair, the candidate puts their name forward, and the ballot opens.
        assignment = fx.office_proposal(lo, founder, third, chair, self_proposed=True)
        election = fx.call(self, scope | {"circle_uuid": circle.circle_uuid, "credential": second.credential},
                           citation, provision="Chair", place="CHAIR")
        fx.nominate(election, third, assignment=assignment.assignment_uuid)
        ballot = fx.end_preparation_by_rule(election)
        # One trustee gives notice and leaves today. Three stay, where the constitution asks for four.
        leaver = models.OrganismMembership.objects.get(living_organism=lo, identity=fourth)
        board_seats.end_seat(fourth.credential, lo, board_seats._board(lo), leaver.pk, "notice", database_now().date())
        self.assertEqual(len(board_seats._board(lo)["held"]), 3)
        # Everyone left says yes, and the ballot closes.
        for person in (founder, second, third):
            fx.cast(election, ballot, person)
        row, = board_seats._rows("SELECT facts->'count' AS count FROM public.core_cqact WHERE thread_uuid=%s "
                                 "AND operation='SETTLE'", [election["thread_uuid"]])
        count = row["count"] if isinstance(row["count"], dict) else json.loads(row["count"])
        self.assertEqual((count["kind"], count.get("counted_as"), count.get("board_seated"), count.get("board_smallest")),
                         ("NO_DECISION_BOARD_BELOW_SMALLEST", "QUALIFIED", 3, 4))
        self.assertFalse(models.ContextualRoleAssignmentStateEvent.objects.filter(
            assignment=assignment, action="ASSIGN").exists(), "Nobody is Chair on a ballot that was not counted.")
