"""Limits on direct appointment when the members have chosen to vote."""
from uuid import uuid4

from django.test import TransactionTestCase

from core import models
from src.intevia.services import cq
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority, S015AuthorityDenied
from src.intevia.services.organism_role_service import OrganismRoleService
from tests import cq_authority_support as boards, election_support, s015_0021_support as fixtures
from tests import test_c500_recovery as recovery, test_sr_office_actions as offices
from tests.cq_settings_support import record_outside_answer


class CoordinatorVolunteerTests(TransactionTestCase):
    def setUp(self):
        self.service = OrganismRoleService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()),
            clock=fixtures.database_now,
        )
        self.commands = offices.SROfficeActionTests()

    def test_ordinary_coordinator_appointment_still_requires_a_vote(self):
        """A serving Coordinator cannot appoint a second Coordinator directly when members vote."""
        lo, scope, (founder, nominee), _ = boards.ordinary(2)
        role = models.OrganismRoleDefinition.objects.get(
            living_organism=lo, scope="LIVING_ORGANISM", code="COORDINATOR", active=True,
        )
        proposal = election_support.office_proposal(lo, founder, nominee, role, self_proposed=True)
        cq.change_settings(**scope, changes={"enabled": True}, predecessor=None, request_uuid=uuid4())
        with self.assertRaises(S015AuthorityDenied) as refused:
            self.service.transition_assignment(self.commands._transition_command(proposal, "ASSIGN", founder))
        self.assertEqual(refused.exception.refusal_code.value, "C_ROUTE_IS_CQ")
        proposal.refresh_from_db()
        self.assertEqual(proposal.state, "PROPOSED")

    def test_recovery_does_not_let_a_member_volunteer_another_person(self):
        """A third party can neither nominate the volunteer nor take the office on their behalf."""
        (_, scope, members, _), extra = recovery.RecoveryBallotTests().board_and_coordinator()
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, changes={"enabled": True}, predecessor=None, request_uuid=uuid4())
        lo, role = recovery.lose_coordinator(scope, extra)
        actor, other = members[1:3]
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=other)
        with self.assertRaises(S015AuthorityDenied) as refused:
            self.service.propose_assignment(self.commands._proposal_command(role, member, actor))
        self.assertEqual(refused.exception.refusal_code.value, "DENIED")
        seats = models.ContextualRoleAssignment.objects.filter(role_definition=role, membership=member)
        self.assertFalse(seats.exists())
        self.service.propose_assignment(self.commands._proposal_command(role, member, other))
        proposal = seats.get()
        with self.assertRaises(S015AuthorityDenied) as refused:
            self.service.transition_assignment(self.commands._transition_command(proposal, "ASSIGN", actor))
        self.assertEqual(refused.exception.refusal_code.value, "DENIED")
        proposal.refresh_from_db()
        self.assertEqual(proposal.state, "PROPOSED")
        self.assertFalse(models.LivingOrganismEvent.objects.filter(
            living_organism=lo, action="K2_RESTORED",
        ).exists())
