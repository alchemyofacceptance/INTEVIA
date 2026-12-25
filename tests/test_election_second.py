"""Migration 0193: a second for a nomination, and how long nominations stay open.

Each test runs the installed rules through the governed writers, as tests/test_election_rule_0184.py does.
"""
from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase

from src.intevia.services import cq, elections
from tests import election_support as fx
from tests import test_cq_clarity as clarity
from tests import test_election_rule_0184 as terms


class ElectionSecondTests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic
    organisation = terms.ElectionRule0184Tests.organisation

    def nominated(self, rule):
        """TAR-1: fixture. The founder nominates a trustee for Treasurer, and the trustee agrees to stand."""
        lo, scope, people, role, citation = self.organisation(rule)
        founder, candidate = people[0], people[1]
        assignment = fx.office_proposal(lo, founder, candidate, role, self_proposed=False)
        election = fx.call(self, scope, citation, provision="Treasurer", place="TREASURER")
        nomination = fx.nominate(election, candidate, by=founder, assignment=assignment.assignment_uuid)
        elections.consent(**(election | {"credential": candidate.credential}), request_uuid=uuid4(),
                          nomination_uuid=nomination)
        return election, people, nomination

    def second(self, election, person, nomination):
        return elections.second(**(election | {"credential": person.credential}), request_uuid=uuid4(),
                                nomination_uuid=nomination)

    def days_open(self, rule):
        """TAR-1: fixture. How long nominations stay open when an election of Treasurer is called under the rule."""
        lo, scope, people, role, citation = self.organisation(rule)
        election = fx.call(self, scope, citation, provision="Treasurer", place="TREASURER")
        with connection.cursor() as cursor:
            cursor.execute("""SELECT h.deadline-a.effective_at FROM public.cq_phases h
                JOIN public.core_cqact a USING(act_uuid) WHERE h.thread_uuid=%s AND h.phase='PREPARATION'""",
                           [election["thread_uuid"]])
            (open_for,), = cursor.fetchall()
        return open_for

    def test_a_nomination_without_a_second_stays_off_the_ballot_until_it_has_one(self):
        """TAR-1: 0193 second. Where the rule asks for a second, a name reaches the ballot only once another person seconds it."""
        election, people, nomination = self.nominated({"second": True})
        self.assertEqual(elections.slate(**election), [])
        self.second(election, people[2], nomination)
        self.assertEqual([str(entry["nomination"]) for entry in elections.slate(**election)], [str(nomination)])

    def test_the_nominee_and_the_nominator_cannot_second(self):
        """TAR-1: 0193 second. The person nominated and the person who nominated them are each refused in plain words."""
        election, people, nomination = self.nominated({"second": True})
        for person in (people[1], people[0]):
            with self.assertRaisesMessage(cq.CQRefused, cq.MESSAGES["ELECT_SECOND_OTHER"]):
                self.second(election, person, nomination)
        self.assertEqual(elections.slate(**election), [])

    def test_a_rule_that_says_nothing_about_a_second_works_as_before(self):
        """TAR-1: 0193 second. Under a silent rule an unseconded nomination is on the ballot and the vote opens."""
        election, people, nomination = self.nominated({})
        self.assertEqual([str(entry["nomination"]) for entry in elections.slate(**election)], [str(nomination)])
        self.assertTrue(fx.open_election(election))

    def test_nominations_for_an_office_stay_open_seven_days_when_the_rule_is_silent(self):
        """TAR-1: 0193 days. An election of an office, under a rule that gives no days, keeps nominations open seven days."""
        self.assertEqual(self.days_open({}), timedelta(days=7))

    def test_nominations_stay_open_for_the_days_the_rule_gives(self):
        """TAR-1: 0193 days. A rule that gives ten days keeps nominations open ten days."""
        self.assertEqual(self.days_open({"nomination_days": 10}), timedelta(days=10))

    def test_nobody_joins_the_ballot_once_the_time_for_nominations_has_passed(self):
        """TAR-1: direction 132, point 1. After the nominations deadline, by database time, a nomination is refused in plain words even while the vote still shows as being prepared."""
        lo, scope, people, role, citation = self.organisation({})
        founder, candidate = people[0], people[1]
        assignment = fx.office_proposal(lo, founder, candidate, role, self_proposed=False)
        # The calendar fixture puts the deadline at the moment of the call, so every later act is after it.
        with clarity.due_at_phase_start():
            election = fx.call(self, scope, citation, provision="Treasurer", place="TREASURER")
            with self.assertRaisesMessage(cq.CQRefused, cq.MESSAGES["ELECT_SLATE_LOCKED"]):
                fx.nominate(election, candidate, by=founder, assignment=assignment.assignment_uuid)
            with connection.cursor() as cursor:
                cursor.execute("SELECT phase FROM public.cq_phases WHERE thread_uuid=%s", [election["thread_uuid"]])
                self.assertEqual(cursor.fetchall(), [("PREPARATION",)])
        self.assertEqual(elections.slate(**election), [])
