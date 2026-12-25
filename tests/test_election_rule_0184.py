"""Migration 0184: a term given as a length, the election's notice, and a citation that survives a new version.

Each test runs the installed rules through the governed writers, as tests/test_elections.py does.
"""
import json
from dataclasses import replace
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase

from src.intevia.services import circle_commands, cq, cq_reads, discussion, elections
from tests import cq_authority_support as board
from tests import election_support as fx
from tests import test_cq_clarity as clarity
from tests import test_law_acts as law


class ElectionRule0184Tests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic

    def organisation(self, rule, *, later=None):
        """TAR-1: fixture. An organisation whose members elect a Treasurer under one recorded rule."""
        rules = {"Treasurer": {"type": "OFFICE", "place": "TREASURER", "body": "LO_MEMBERSHIP"} | rule}
        lo, founder, scope, circle, citation = fx.owner(seats=3, elected=(), rules=rules, voting=False)
        if later is not None:
            newer = {"Treasurer": rules["Treasurer"] | later}
            second = fx.provision(founder, lo, newer)
        role = fx.define_office(lo, founder, "TREASURER", "LO_MEMBERSHIP", "Treasurer", citation, board_members=False)
        fx.enable_voting(scope)
        people = [founder, board.seat_trustee(lo, founder, circle, 1), board.seat_trustee(lo, founder, circle, 2),
                  law.add_member(lo)]
        circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        board.appoint_board_coordinator(lo, circle, founder, people[1])
        return lo, scope, people, role, (second if later is not None else citation)

    def nominated(self, lo, scope, people, role, citation):
        founder, candidate = people[0], people[1]
        assignment = fx.office_proposal(lo, founder, candidate, role, self_proposed=False)
        election = fx.call(self, scope, citation, provision="Treasurer", place="TREASURER")
        nomination = fx.nominate(election, candidate, by=founder, assignment=assignment.assignment_uuid)
        elections.consent(**(election | {"credential": candidate.credential}), request_uuid=uuid4(),
                          nomination_uuid=nomination)
        return election, assignment

    def test_a_term_of_three_years_ends_three_years_after_the_result(self):
        """TAR-1: 0184 E1 and E2. A rule whose term is 36 months seats the winner for 36 months from the result."""
        lo, scope, people, role, citation = self.organisation({"term": {"months": 36}})
        election, assignment = self.nominated(lo, scope, people, role, citation)
        ballot = fx.open_election(election)
        for person in people:
            fx.cast(election, ballot, person)
        with connection.cursor() as cursor:
            cursor.execute("""SELECT effective_until=effective_at+make_interval(months=>36)
                FROM public.core_contextualroleassignmentstateevent WHERE assignment_id=%s AND action='ASSIGN'""",
                           [assignment.pk])
            self.assertEqual(cursor.fetchall(), [(True,)])

    def test_an_election_under_a_later_version_of_the_rule_needs_no_second_act(self):
        """TAR-1: 0184 E4. The office cites the provision; a later recorded version of it still authorises the election."""
        lo, scope, people, role, citation = self.organisation({}, later={"term": {"months": 12}})
        election, _ = self.nominated(lo, scope, people, role, citation)
        self.assertTrue(fx.open_election(election))

    def test_voting_does_not_open_inside_the_notice_period(self):
        """TAR-1: 0184 notice. A rule asking for 14 days of notice refuses a ballot opened on the day of the call."""
        lo, scope, people, role, citation = self.organisation({"notice_days": 14})
        election, _ = self.nominated(lo, scope, people, role, citation)
        with self.assertRaisesMessage(cq.CQRefused, cq.MESSAGES["ELECT_NOTICE"]):
            fx.open_election(election)
        # With no ballot ever opened there is no vote to read.
        with self.assertRaises(discussion.DiscussionUnavailable):
            cq_reads.vote_status(**election)

    def test_a_term_that_is_not_a_whole_number_of_months_is_refused_at_the_call(self):
        """TAR-1: 0184 E1. A length of no months is refused in plain words before anyone is nominated."""
        lo, scope, people, role, citation = self.organisation({"term": {"months": 0}})
        with self.assertRaisesMessage(cq.CQRefused, cq.ELECTION_METHOD_MESSAGES["ELECT_METHOD_LENGTH"]):
            fx.call(self, scope, citation, provision="Treasurer", place="TREASURER")

    def test_an_office_left_citing_a_retired_law_cannot_be_filled_by_election(self):
        """TAR-1: direction 135 point 4. The election rule may stand in another document only while the office's own law is in force."""
        rules = {name: {"type": "OFFICE", "place": name.upper(), "body": "LO_MEMBERSHIP"} for name in ("Treasurer", "Secretary")}
        lo, founder, scope, circle, citation = fx.owner(seats=3, elected=(), rules=rules, voting=False)
        roles, adopted = {}, {}
        for name in rules:
            # Each office is created by a law of its own; the election rule stands in the other document.
            doc = law.Document(founder, content=json.dumps({"offices": name}))
            adopted[name] = law.adoption(lo, doc, "BYLAW")
            self.assertEqual(law.law.OrganismLawService().adopt_law(law.command(founder, adopted[name])).status, "ADOPT")
            roles[name] = fx.define_office(lo, founder, name.upper(), "LO_MEMBERSHIP", name,
                                           {"version_id": doc.first.pk}, board_members=False)
        retire = replace(adopted["Secretary"], proposal=uuid4(), predecessor=adopted["Secretary"].proposal,
                         operation="RETIRE", intent="RETIRE")
        self.assertEqual(law.law.OrganismLawService().adopt_law(law.command(founder, retire)).status, "RETIRE")
        fx.enable_voting(scope)
        people = [founder, board.seat_trustee(lo, founder, circle, 1), board.seat_trustee(lo, founder, circle, 2)]
        circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        board.appoint_board_coordinator(lo, circle, founder, people[1])
        # The Treasurer's own law is in force, so the rule in the other document fills the office.
        self.assertTrue(fx.call(self, scope, citation, provision="Treasurer", place="TREASURER"))
        # The Secretary's law has been retired, so nothing may be elected to it.
        with self.assertRaises(cq.CQRefused):
            fx.call(self, scope, citation, provision="Secretary", place="SECRETARY")
