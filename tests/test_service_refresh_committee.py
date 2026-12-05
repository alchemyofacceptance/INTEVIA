"""Exercise deferred committee custody on the departure of an appointed officer."""

from uuid import uuid4

from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services import service_activity_service as actions
from src.intevia.services.organism_office_consent_service import OfficeAppointmentConsentService
from src.intevia.services.organism_role_service import OrganismRoleService
from src.intevia.services.service_work_scope import Body, WorkScope
from tests import committee_support as votes
from tests import cq_authority_support, test_election_mandates, test_sr_office_actions
from tests import s015_0021_support as support
from tests import service_work_support as work
from tests.service_refresh_support import RefreshChecks


class CommitteeRefreshTests(RefreshChecks, TransactionTestCase):
    topic = test_election_mandates.ElectionMandateTests.topic
    activate_board = test_election_mandates.ElectionMandateTests.activate_board
    refusal = circles.CircleAccessRefused

    def appoint_worker(self):
        authority = cq_authority_support.authority()
        roles = OrganismRoleService(authority=authority, clock=support.database_now)
        office_key = uuid4()
        roles.nominate_circle_coordinator(
            **self.local, participation_uuid=self.seat.participation_uuid,
            assignment_uuid=office_key, request_uuid=uuid4(),
        )
        self.office = models.ContextualRoleAssignment.objects.get(assignment_uuid=office_key)
        consent = test_sr_office_actions.SROfficeActionTests()._consent_command(
            self.seat.membership, self.office,
        )
        OfficeAppointmentConsentService(
            authority=authority, clock=support.database_now,
        ).record_office_consent(consent)
        roles.appoint_circle_coordinator(
            **self.local, assignment_uuid=office_key, request_uuid=uuid4(),
        )

    def setUp(self):
        self.owner, general, board, voters = votes.formation_board(self, offering="COMPLIMENTARY_BETA")
        self.founder, self.worker, other = voters
        self.chair = self.founder
        circle = test_election_mandates.ElectionMandateTests.committee(self, general)
        self.local = general | {"circle_uuid": circle.circle_uuid}
        self.seat = votes.join(general, circle, self.worker)
        votes.join(general, circle, other)
        self.appoint_worker()
        rule = {"committee_work": {"return_to": "CHAIR"}}
        motion, _ = votes.mandate(
            self.owner, self.founder, circle, "1", terms=rule, policy_fields=rule,
            publisher=votes.first_version,
        )
        votes.decide_instrument(self, board, motion, voters)
        binding = motion["spec"]["proposal"]
        self.scope = WorkScope(self.owner.organism_id, Body.COMMITTEE, circle.circle_uuid)
        self.activity = self.assigned(
            self.scope, self.chair, self.chair, basis=str(binding), place=str(binding),
        )

        def vote(act, **fields):
            step = votes.step(self.local, binding, act, activity=str(self.activity), **fields)
            return votes.decide_instrument(self, self.local, step, voters)["implementation"]

        first = vote("BIND_WORK")
        self.allowed(self.scope, work.command(actions.AcceptServiceAssignmentCommand, self.chair, self.activity))
        self.delegation = vote(
            "REASSIGN_WORK", predecessor=str(first), office=str(self.office.assignment_uuid),
        )
        self.cause = {"ending_office": self.office.pk}
        self.ready_work(office=self.office.pk)

    def depart(self):
        return circles.leave(
            **(self.local | {"credential": self.worker.credential}),
            participation_uuid=self.seat.participation_uuid, request_uuid=self.key, confirmed=True,
        )

    def check_source(self, result, end):
        self.assertEqual(
            (result.pk, end.composed_from_event_uuid, end.actor_id), (end.pk, self.key, self.worker.pk),
            "The Circle ending must belong to this worker's original request.",
        )
        event = models.ContextualRoleAssignment.objects.get(pk=self.office.pk).head_state_event
        self.assertEqual(
            (event.resulting_state, event.effective_at), ("ENDED", end.effective_at),
            "The committee office must end with the worker's place.",
        )

    def test_departure(self):
        """P2C-01. A blocked Circle departure takes effect only with its single handover on retry."""
        self.check_blocked_departure()

    def test_opposite_order(self):
        """P2C-02. A committee worker holding the Activity gives way to the locked organisation."""
        self.check_opposite_order()

    def test_live_limit(self):
        """P2C-03. A successful committee drain leaves the caller's live lock limit intact."""
        self.check_live_limits()
