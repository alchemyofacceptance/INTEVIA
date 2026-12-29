"""Build office-linked vote and appointment records for lineage reader witnesses."""
from uuid import uuid4

from core import models
from core.management.commands.setup_alpha_trustee import DUTIES_TEXT
from src.intevia.services import bundled_ballots, circle_commands, cq
from src.intevia.services.organism_role_service import OrganismRoleService, TransitionAssignmentCommand
from tests import cq_authority_support as boards, cq_settings_support as ballots
from tests import election_support, test_law_acts as laws
from tests.office_record_support import a1_adopt_policy, a1_definition
from tests.s015_0021_support import database_now
from tests.test_c500_joint_settlement import approvals
from tests.test_c500_mandates import read_mandate
from tests.test_cq_clarity import CQClarityTests
from tests.test_discussion_office_links import record_office


def joint_office(case, reporting="NAMED"):
    owner, founder = laws.ordinary_birth(board_seats=3)
    board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
    people = [boards.seat_trustee(owner, founder, board, i) for i in (1, 2)] + [founder]
    scope = dict(credential=founder.credential, organism_uuid=owner.organism_id)
    resource = "repair-duties-" + uuid4().hex
    version, binding, _ = a1_adopt_policy(owner, founder, resource, DUTIES_TEXT)
    office = record_office(owner, founder, a1_definition(resource, version.version_number))
    from tests.cq_settings_support import record_outside_answer
    record_outside_answer(scope["organism_uuid"])
    cq.change_settings(**scope, predecessor=None, changes={"enabled": True, "clarity_stage": False,
                       "reporting": reporting}, request_uuid=uuid4())
    local = dict(scope, circle_uuid=board.circle_uuid)
    circle_commands.activate(**local, request_uuid=uuid4())
    boards.appoint_board_coordinator(owner, board, founder, people[0])
    words = "Approve the £84 repair to the community room door."
    journey, _, opening = CQClarityTests.topic(case, local, title=words, markdown=words)
    signature = uuid4()
    bundled_ballots.form(**local, payment_opening=opening["version"], origin_thread=journey["thread_uuid"],
        origin_kind="LIVE_PAYMENT", request_uuid=signature, binding=binding, head=version.pk, text_basis=version.pk,
        wording="[#approval] While the Treasurer office is vacant, the Board approves ordinary payments.",
        affirm=True, author_ids=[founder.pk])
    cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"], attachment=read_mandate(journey))
    ballot = ballots.open_motion(journey, signature, people)
    ballots.settle(journey, ballot, people)
    child, = approvals(journey)
    return owner, founder, office, child


def appoint_coordinator(owner, founder, person):
    role = models.ContextualRoleAssignment.objects.get(membership__living_organism=owner,
        membership__identity=founder, role_definition__code="COORDINATOR").role_definition
    nomination = election_support.office_proposal(owner, founder, person, role, self_proposed=False)
    key = uuid4().hex
    at = database_now()
    command = TransitionAssignmentCommand(credential=founder.credential, request_reference="ilc-appoint:" + key,
        idempotency_key=key, occurred_at=at, effective_at=at, assignment_uuid=nomination.assignment_uuid,
        action="ASSIGN", resulting_state="ACTIVE", effective_until_state="NONE", effective_until=None)
    OrganismRoleService(authority=boards.authority(), clock=database_now).transition_assignment(command)


def inherited_office():
    from dataclasses import replace
    from uuid import UUID
    from src.intevia.services import charter_entry, library_laws, root_genesis
    from src.intevia.services.contribution_authority import ContributionAuthority
    from src.intevia.services.organism_role_definition_service import DefinitionContent, DefinitionProvision
    from tests import root_genesis_support
    from tests.test_law_records import LibraryFixtureCapability

    owner, reader = laws.ordinary_birth(board_seats=0)
    # Force the issuer-before-local ordering that requires taking both registered locks together.
    issuer_id = UUID(int=owner.organism_id.int - 1)
    root = root_genesis.execute(replace(root_genesis_support.command(), organism_uuid=issuer_id))
    author = root.founder_identity
    role, _ = models.Role.objects.get_or_create(name="LAW library fixture role")
    models.ProfileRole.objects.get_or_create(identity=author, role=role)
    charter_entry.enter_constitutional_charters(credential=author.credential,
        library_authority=ContributionAuthority(LibraryFixtureCapability()), request_id=uuid4())
    charter = charter_entry.CHARTERS[0]
    law = next(row for row in library_laws.our_laws(credential=reader.credential, organism_uuid=owner.organism_id)["laws"]
               if row["library_reference"] == charter.resource)
    definition = DefinitionContent(code="TREASURER", provisions=(DefinitionProvision(
        "OFFICE_BASIS", "law-ref:" + charter.resource, str(law["version_number"])),))
    return owner, reader, record_office(owner, reader, definition), root, law


def join_issuer(reader, root):
    from unittest.mock import patch
    with patch("tests.test_sr_office_guards.seed_identity", return_value=reader.pk):
        return laws.add_member(root)
