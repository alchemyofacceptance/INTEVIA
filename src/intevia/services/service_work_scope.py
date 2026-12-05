"""Bind a service command to its owning body and recorded opening decision."""

from dataclasses import dataclass
from enum import Enum
from uuid import UUID

from django.db import connections

from core import models
from src.intevia.services import service_activity_service as writer
from src.intevia.services import service_authority as contract


class Body(Enum):
    ORGANISATION = "organisation"
    CIRCLE = "circle"
    COMMITTEE = "committee"
    BOARD = "board"


@dataclass(frozen=True, slots=True)
class WorkScope:
    organisation: UUID
    body: Body
    circle: UUID | None = None

    @property
    def origin(self):
        require(type(self.organisation) is UUID and type(self.body) is Body)
        if self.body is Body.ORGANISATION:
            require(self.circle is None)
            return f"sw1:organisation:{self.organisation}"
        require(type(self.circle) is UUID)
        if self.body is Body.CIRCLE:
            return f"sw1:circle:{self.circle}"
        # Keep the exact origins used by the existing custody machinery.
        require(self.body in (Body.COMMITTEE, Body.BOARD))
        return f"{self.body.value}:{self.circle}"


def require(condition):
    if not condition:
        raise contract.ServiceCommandNotAuthorised()


class Source(Enum):
    OFFICE = "office"
    ASSIGNMENT = "assignment"
    CUSTODY = "custody"


@dataclass(frozen=True, slots=True)
class Basis:
    source: Source
    record: UUID | int
    links: tuple[UUID | int, ...] = ()


def _key(value):
    if type(value) is UUID:
        return value.hex
    require(type(value) is int and 0 < value < 2**63)
    return str(value)


def _prefix(scope):
    return ":".join((
        "sw1", scope.body.value, scope.organisation.hex,
        scope.circle.hex if scope.circle is not None else "-",
    ))


def reference(scope, basis):
    require(type(basis) is Basis and type(basis.source) is Source)
    require(type(basis.links) is tuple)
    keys = [_key(key) for key in (basis.record, *basis.links)]
    result = ":".join((_prefix(scope), basis.source.value, *keys))
    require(len(result) <= 255)
    return result


def lock_owner(alias, scope):
    # This is the row locked by s015_register_organism_lock. No S015 act
    # or transaction-register entry is needed for a SERVICE authority read.
    return models.LivingOrganism.objects.using(alias).select_for_update(
        nowait=True
    ).get(organism_id=scope.organisation)


def resolve_circle(alias, scope, owner):
    if scope.body is Body.ORGANISATION:
        return None
    circle = models.Circle.objects.using(alias).get(
        circle_uuid=scope.circle, parent_organism_id=owner.pk,
    )
    if scope.body is Body.BOARD:
        require(circle.kind == "GOVERNANCE")
    else:
        require(circle.kind == "GENERIC")
        # Committee Circles also have kind GENERIC. Never route a reserved
        # origin through ordinary Circle policy, even during a vacancy.
        with connections[alias].cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS (SELECT FROM public.cmt_mandates "
                "WHERE organism_id = %s AND circle_id = %s)",
                [owner.pk, circle.pk],
            )
            reserved, = cursor.fetchone()
        require(reserved == (scope.body is Body.COMMITTEE))
    return circle


def _opening_basis(scope, value):
    # Read only the recorded opening basis. Current authority is a new
    # decision. Never require the original officer still to be in office.
    parts = value.split(":")
    require(len(parts) >= 6 and parts[4] == Source.OFFICE.value)
    office = UUID(hex=parts[5])
    links = tuple(
        UUID(hex=token) if len(token) == 32 else int(token)
        for token in parts[6:]
    )
    basis = Basis(Source.OFFICE, office, links)
    require(value == reference(scope, basis))
    return basis


def opening(alias, scope, activity):
    require(activity.initiating_domain == writer.InitiatingDomain.SERVICE.value)
    require(activity.initiating_domain_reference == scope.origin)
    first = models.ServiceActivityTransition.objects.using(alias).select_related(
        "actor"
    ).get(activity_id=activity.pk, sequence=1)
    create = contract.ServiceCommandAction.CREATE
    require(first.action == create.value and first.previous_transition_id is None)
    require(first.actor_id == activity.created_by_id and first.occurred_at == activity.created_at)
    basis = _opening_basis(scope, first.authority_reference)
    evidence = models.ServiceActivityEvidenceReference.objects.using(alias).get(
        transition_id=first.pk,
    )
    require(evidence.evidence_kind == writer.ServiceActivityEvidenceKind.ACTIVITY_BASIS.value)
    require(evidence.authority_reference == first.authority_reference)
    require(evidence.supplied_by_id == first.actor_id and evidence.occurred_at == first.occurred_at)

    # CREATE's target alone does not bind the origin. Check the original
    # payload (including its basis) as well as the qualification and lineage.
    identity = first.actor.identity_id
    version = activity.service_version_id
    target = writer._target_fingerprint(create, activity.activity_id, service_version_pk=version)
    proof = contract.ServiceCommandAuthorityResponse(
        database_alias=alias, actor_pk=first.actor_id, actor_identity_id=identity,
        actor_access_epoch=first.actor_access_epoch, action=create,
        target_fingerprint=target, request_reference=first.request_reference,
        idempotency_key=first.idempotency_key, evaluated_at=first.authority_evaluated_at,
        authority_reference=first.authority_reference,
    )
    require(contract.decision_reference_for(proof) == first.authority_decision_reference)
    payload = writer._payload_fingerprint(
        create, identity, first.actor_access_epoch, first.request_reference,
        first.idempotency_key, first.occurred_at,
        {"activity_id": str(activity.activity_id), "service_version_pk": version},
        {
            "activity_basis_reference": evidence.reference,
            "initiating_domain": activity.initiating_domain,
            "initiating_domain_reference": activity.initiating_domain_reference,
        },
        writer._sorted_evidence_dicts([(evidence.evidence_kind, evidence.reference)], identity),
    )
    require(payload == first.payload_fingerprint)
    require(first.lineage_reference == writer._lineage_reference(
        activity.activity_id, 1, create, identity, first.actor_access_epoch,
        payload, first.occurred_at,
    ))
    return basis
