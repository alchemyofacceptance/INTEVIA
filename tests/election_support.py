"""Small real ELECT journeys using the existing law, forum, office and seat writers."""

import json
from dataclasses import replace
from uuid import uuid4

from django.db import connection

from core import models
from src.intevia.services import cq, cq_reads, elections
from src.intevia.services import organism_recovery
from src.intevia.services import timed_events as te
from tests import cq_authority_support as board
from tests import s015_0021_support as support
from tests import test_law_acts as law
from tests import test_sr_office_actions as office

ARTICLE = "Article 7"


def idle_until_turn_of(lo, person, consumer):
    """Wake the TIMED EVENTS engine as this member until the named consumer is next in its rotation.

    The engine checks one consumer per wake, in turn. A test that needs a particular
    consumer's turn first lets the others take theirs. Each of those turns must be idle:
    if one opens or fails something, the test's own fixture is not what it thinks it is.

    A fixture that reaches an office boundary also owes C2 a coverage notice for it. Unless
    C2 is the consumer asked for, the landed C2 command makes what C2 owes first, as it
    does on main at the next office request, so that C2's turn is idle like the others.
    C2's own steps through the engine are witnessed in C2-06.
    """
    if consumer != "C2":
        organism_recovery.advance("default", lo.pk)
    wake = te.Wake(str(lo.organism_id), person.pk, person.credential_id, person.access_epoch)
    for _ in range(16):
        if te._choose_consumer("default", lo.pk)["consumer"] == consumer:
            return
        turn = te.run(wake, alias="default")
        if turn.result != "IDLE":
            raise AssertionError(f"Expected an idle turn before {consumer}; {turn.consumer} gave {turn.result}")
    raise AssertionError(f"{consumer} never came to its turn")


def provision(owner, lo, rules, *, vacancies=None, recognitions=None, resignations=None, board_minimum=None):
    body = {"elections": rules}
    if board_minimum is not None:
        body.update(law.board_makeup_fields(board_minimum))
    if vacancies is not None:
        body["vacancies"] = vacancies
    if recognitions is not None:
        body["recognitions"] = recognitions
    if resignations is not None:
        body["resignations"] = resignations
    doc = law.Document(owner)
    version = doc.service.create_successor_version(
        identity=doc.author, resource_id=doc.name, content=json.dumps(body),
        evidence_reference="fixture:election:constitution",
    )
    doc.transition("publish_library_resource")
    proposal = replace(law.adoption(lo, doc, "ARTICLE"), version=version.version_number)
    result = law.law.OrganismLawService().adopt_law(law.command(owner, proposal))
    if result.status != "ADOPT":
        raise AssertionError(f"Constitution adoption returned {result.status}")
    return {"binding_uuid": proposal.proposal, "version_id": version.pk}


def owner(*, seats=2, elected=(1,), rules=None, voting=True, vacancies=None):
    lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=seats, elected=elected, board_minimum=None)
    circle = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
    citation = provision(founder, lo, rules or {ARTICLE: seat()}, vacancies=vacancies,
                         board_minimum=law.FIXTURE_BOARD_MINIMUM)
    scope = {"credential": founder.credential, "organism_uuid": lo.organism_id}
    if voting:
        enable_voting(scope)
    return lo, founder, scope, circle, citation


def enable_voting(scope):
    from tests.cq_settings_support import record_outside_answer
    record_outside_answer(scope["organism_uuid"])
    cq.change_settings(**scope, changes={"clarity_stage": False, "enabled": True},
                       predecessor=None, request_uuid=uuid4())


def seat(**changes):
    return {"type": "SEAT", "place": "trustee-1", "body": "LO_MEMBERSHIP"} | changes


def call(case, scope, citation, *, provision=ARTICLE, place="trustee-1"):
    proposal = elections.attachment(organism_uuid=scope["organism_uuid"], **citation, provision=provision, place=place)
    journey, _, topic = case.topic(scope, title="Elect to " + place, markdown=proposal["text"])
    elections.call(**journey, **citation, request_uuid=uuid4(), version_uuid=topic["version"], provision=provision, place=place)
    return journey


def nominate(journey, nominee, *, by=None, assignment=None):
    return elections.nominate(**(journey | {"credential": (by or nominee).credential}),
        request_uuid=uuid4(), person_uuid=nominee.identity_id, assignment_uuid=assignment,
        statement="I put my name forward for the stated term." if by is None else "")


def open_election(journey):
    cq.mark_prepared(**journey, request_uuid=uuid4())
    return cq_reads.vote_status(**journey)["ballot"]


def end_preparation_by_rule(journey):
    """Use the preparation deadline for a Board specialist motion, including one with a vacant Chair."""
    from tests.test_cq_clarity import elapsed_clarity

    with connection.cursor() as cursor:
        cursor.execute("SELECT act_uuid FROM public.cq_phases WHERE thread_uuid=%s AND phase='PREPARATION'",
                       [journey["thread_uuid"]])
        window, = cursor.fetchone()
    with elapsed_clarity(window, response_due=False):
        cq.catch_up(credential=journey["credential"])
    with connection.cursor() as cursor:
        cursor.execute("""SELECT authority_source->>'kind' FROM public.core_cqact
            WHERE thread_uuid=%s AND operation='PREPARATION_DUE'""", [journey["thread_uuid"]])
        if cursor.fetchall() != [("RULE",)]:
            raise AssertionError("The deadline must have ended preparation once, on the authority of the rule.")
    return cq_reads.vote_status(**journey)["ballot"]


def cast(journey, ballot, person, choice="QUALIFIED", request=None):
    return cq.answer(**(journey | {"credential": person.credential}), ballot_uuid=ballot,
                     choice=choice, request_uuid=request or uuid4())


def define_office(lo, founder, place, body, provision_name, citation, *, board_members):
    from src.intevia.services import organism_role_definition_service as definitions

    fx = office.SROfficeActionTests()
    fx.actor, fx.organism = founder, lo
    authority = board.authority()
    version = str(citation["version_id"])
    keys = ["OFFICE_BASIS", "APPOINTING_AUTHORITY"]
    if board_members:
        keys.append("PARTICIPATION_REQUIRED")
    definition = definitions.DefinitionContent(
        code=place, appointing_authority="NAMED_BODY", appointing_body_reference="body:" + body,
        participation_required=board_members,
        provisions=tuple(definitions.DefinitionProvision(k, provision_name, version) for k in keys),
    )
    result = definitions.OrganismRoleDefinitionService(authority=authority, clock=support.database_now).record_role_definition(
        fx._command(content=definition))
    role = models.OrganismRoleDefinition.objects.get(role_uuid=result.role_definition_uuid)
    return role


def office_proposal(lo, founder, member, role, *, self_proposed):
    from src.intevia.services.organism_office_consent_service import (
        OfficeAppointmentConsentService,
    )
    from src.intevia.services.organism_role_service import OrganismRoleService

    fx = office.SROfficeActionTests()
    fx.actor, fx.organism = founder, lo
    authority = board.authority()
    membership = models.OrganismMembership.objects.get(living_organism=lo, identity=member)
    roles = OrganismRoleService(authority=authority, clock=support.database_now)
    proposed = roles.propose_assignment(fx._proposal_command(role, membership, actor=member if self_proposed else founder))
    assignment = models.ContextualRoleAssignment.objects.get(assignment_uuid=proposed.assignment_uuid)
    if not self_proposed:
        OfficeAppointmentConsentService(authority=authority, clock=support.database_now).record_office_consent(
            fx._consent_command(membership, assignment))
    return assignment
