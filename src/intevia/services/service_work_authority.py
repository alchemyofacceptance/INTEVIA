"""Qualify one service action against the exact scope locked for its command."""

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from django.db import connections

from core import models
from src.intevia.services import clock
from src.intevia.services import service_activity_service as writer
from src.intevia.services import service_authority as contract
from src.intevia.services.service_work_scope import (
    Basis, Body, Source, WorkScope, lock_owner, opening, reference, require, resolve_circle,
)


Action = contract.ServiceCommandAction


@dataclass(frozen=True, slots=True)
class Facts:
    alias: str
    scope: WorkScope
    owner: models.LivingOrganism
    circle: models.Circle | None
    actor: models.Identity
    action: Action
    command: object
    activity: models.ServiceActivity | None
    opening_basis: Basis | None
    occurred_at: datetime
    evaluated_at: datetime


def _body_decision(facts: Facts) -> Basis | None:
    if facts.scope.body not in (Body.ORGANISATION, Body.CIRCLE):
        return _reserved_decision(facts)
    if facts.action in (Action.ACCEPT_ASSIGNMENT, Action.DECLINE_ASSIGNMENT, Action.SUBMIT_WORK):
        return _worker_basis(facts)
    if facts.action in (
        Action.CREATE, Action.ASSIGN, Action.REVIEW_WORK, Action.COMPLETE_ACTIVITY,
        Action.CANCEL_ACTIVITY,
    ):
        return _officer_basis(facts)
    return None


def _allocation_decision(facts: Facts) -> Basis | None:
    # AJ: extend this decision for claim and release with unit 11's pool,
    # and for an office target with ServiceFlows. Do not infer a route from
    # an absent person, a caller's reference, or a different command type.
    if facts.action is Action.ASSIGN and type(facts.command) is writer.AssignServiceActivityCommand:
        return _body_decision(facts)
    return None


def _decide(facts: Facts) -> Basis | None:
    if facts.action is Action.ASSIGN:
        return _allocation_decision(facts)
    if facts.action in (
        Action.CREATE, Action.ACCEPT_ASSIGNMENT, Action.DECLINE_ASSIGNMENT,
        Action.SUBMIT_WORK, Action.REVIEW_WORK, Action.COMPLETE_ACTIVITY,
        Action.CANCEL_ACTIVITY,
    ):
        return _body_decision(facts)
    return None


def _target(action, command):
    extras = {}
    if action is Action.CREATE:
        extras["service_version_pk"] = command.service_version_pk
    elif action is Action.ASSIGN:
        extras["assignee_identity_id"] = str(command.assignee_identity_id)
    return writer._target_fingerprint(action, command.activity_id, **extras)


class CommandProvider:
    def __init__(self, alias, scope, action, command):
        self.alias = alias
        self.scope = scope
        self.action = action
        self.command = command
        self._owner = None
        self._cut = None
        self._used = False

    def evaluation_time(self):
        # The writer calls this after its actor and target locks. Acquire the
        # owner without waiting, before taking the clock cut for the decision.
        require(self._owner is None and connections[self.alias].in_atomic_block)
        self._owner = lock_owner(self.alias, self.scope)
        self._cut = clock.database_now(self.alias).astimezone(timezone.utc)
        return self._cut

    def authorise(self, *, request):
        require(not self._used and self._owner is not None)
        self._used = True
        require(connections[self.alias].in_atomic_block)
        require(type(request) is contract.ServiceCommandAuthorityRequest)
        command = self.command
        require(request.database_alias == self.alias and request.action is self.action)
        require(request.evaluated_at == self._cut)
        require(request.request_reference == command.request_reference.strip())
        require(request.idempotency_key == command.idempotency_key.strip())
        require(request.target_fingerprint == _target(self.action, command))

        # The writer has co-locked this identity and its credential.
        actor = models.Identity.objects.using(self.alias).get(
            pk=request.actor_pk, identity_id=request.actor_identity_id,
            credential_id=command.credential.pk, credential__is_active=True,
            access_epoch=request.actor_access_epoch, access_state=models.Identity.AccessState.ACTIVE,
        )
        circle = resolve_circle(self.alias, self.scope, self._owner)
        activity = None
        initial = None
        if self.action is Action.CREATE:
            require(command.initiating_domain is writer.InitiatingDomain.SERVICE)
            require(command.initiating_domain_reference == self.scope.origin)
        else:
            # Re-read under the writer's Activity lock. No caller-provided
            # organisation, chair or assignee can replace the opening record.
            activity = models.ServiceActivity.objects.using(self.alias).get(
                activity_id=command.activity_id,
            )
            initial = opening(self.alias, self.scope, activity)

        occurred = command.occurred_at.astimezone(timezone.utc)
        require(occurred <= self._cut)
        facts = Facts(
            self.alias, self.scope, self._owner, circle, actor, self.action,
            command, activity, initial, occurred, self._cut,
        )
        basis = _decide(facts)
        if basis is None:
            return None
        if self.action is Action.CREATE:
            require(basis.source is Source.OFFICE and type(basis.record) is UUID)
        return contract.ServiceCommandAuthorityResponse(
            database_alias=request.database_alias,
            actor_pk=request.actor_pk,
            actor_identity_id=request.actor_identity_id,
            actor_access_epoch=request.actor_access_epoch,
            action=request.action,
            target_fingerprint=request.target_fingerprint,
            request_reference=request.request_reference,
            idempotency_key=request.idempotency_key,
            evaluated_at=request.evaluated_at,
            authority_reference=reference(self.scope, basis),
        )


# Both rows must qualify, even if the two instants coincide. The second
# coordinate is what the database knows at this command's evaluation cut.
_ORDINARY_STANDING = """
    SELECT m.membership_uuid,
           CASE
             WHEN NOT %(officer)s THEN NULL::uuid
             WHEN %(circle)s::bigint IS NULL THEN
               public.circle_lo_office(m.living_organism_id, m.identity_id, cut.at_time, %(known)s)
             ELSE
               public.circle_current_office(%(circle)s::bigint, m.identity_id, cut.at_time, %(known)s)
           END
    FROM public.core_organismmembership m
    CROSS JOIN (VALUES (1, %(occurred)s::timestamptz), (2, %(known)s::timestamptz))
        AS cut(ordinal, at_time)
    WHERE m.living_organism_id = %(owner)s AND m.identity_id = %(person)s
      AND public.s015_fold_effective_state(
          'core_livingorganism', m.living_organism_id, cut.at_time, %(known)s
      ) = 'ACTIVE'
      AND public.s015_fold_effective_state(
          'core_organismmembership', m.id, cut.at_time, %(known)s
      ) = 'ACTIVE'
      AND (%(circle)s::bigint IS NULL OR (
          public.circle_effective_state(%(circle)s::bigint, cut.at_time, %(known)s) = 'ACTIVE'
          AND public.circle_place_at(%(circle)s::bigint, m.id, cut.at_time, %(known)s)
      ))
    ORDER BY cut.ordinal
"""


def _standing(facts: Facts, person, *, officer):
    # resolve_circle has checked the parent, kind and mandate boundary.
    require(facts.scope.body in (Body.ORGANISATION, Body.CIRCLE))
    require((facts.circle is None) == (facts.scope.body is Body.ORGANISATION))
    with connections[facts.alias].cursor() as cursor:
        cursor.execute(_ORDINARY_STANDING, {
            "owner": facts.owner.pk,
            "circle": facts.circle.pk if facts.circle is not None else None,
            "person": person,
            "officer": officer,
            "occurred": facts.occurred_at,
            "known": facts.evaluated_at,
        })
        rows = cursor.fetchall()
    # There is one membership per identity and organisation. A missing
    # cut or a missing office at either cut must never be a grant.
    require(len(rows) == 2)
    (member, then), (current_member, now) = rows
    require(type(member) is UUID and current_member == member)
    if officer:
        require(type(then) is UUID and type(now) is UUID)
    return member, then, now


def _assignment(facts: Facts):
    # The writer already holds the Activity and its assignment. Do not
    # treat a historical assignee as a new candidate for eligibility.
    assignment = models.ServiceActivityAssignment.objects.using(facts.alias).select_related(
        "transition"
    ).get(activity_id=facts.activity.pk)
    transition = assignment.transition
    require(transition.activity_id == facts.activity.pk and transition.action == Action.ASSIGN.value)
    require(transition.actor_id == assignment.assigned_by_id)
    require(transition.occurred_at == assignment.assigned_at)
    return assignment


def _worker_basis(facts: Facts) -> Basis:
    assignment = _assignment(facts)
    require(assignment.assignee_id == facts.actor.pk)
    require(assignment.assigned_at <= facts.occurred_at)
    member, _, _ = _standing(facts, facts.actor.pk, officer=False)
    return Basis(Source.ASSIGNMENT, assignment.transition_id, (member,))


def _require_independent(facts: Facts):
    require(_assignment(facts).assignee_id != facts.actor.pk)
    submission = models.ServiceWorkSubmission.objects.using(facts.alias).get(
        activity_id=facts.activity.pk,
    )
    require(submission.submitted_by_id != facts.actor.pk)


def _officer_basis(facts: Facts) -> Basis:
    member, then, now = _standing(facts, facts.actor.pk, officer=True)
    links = (now, member)
    if facts.action is Action.ASSIGN:
        # The writer has locked this exact proposed identity and credential.
        assignee = models.Identity.objects.using(facts.alias).get(
            identity_id=facts.command.assignee_identity_id,
            access_state=models.Identity.AccessState.ACTIVE,
            credential__is_active=True,
        )
        recipient, _, _ = _standing(facts, assignee.pk, officer=False)
        links += (recipient,)
    elif facts.action in (Action.REVIEW_WORK, Action.COMPLETE_ACTIVITY):
        _require_independent(facts)
    # Retain the actual appointment at each cut, including a renewed term.
    return Basis(Source.OFFICE, then, links)


# Personal authority can survive a change of Chair or a stand-down.
# Check membership separately from the office that manages the work.
_RESERVED_MEMBER = """
    SELECT m.id, m.membership_uuid
      FROM public.core_organismmembership m
     WHERE m.living_organism_id = %(owner)s AND m.identity_id = %(actor)s
       AND public.s015_fold_effective_state(
           'core_livingorganism', m.living_organism_id, %(at)s, %(known)s
       ) = 'ACTIVE'
       AND public.s015_fold_effective_state(
           'core_organismmembership', m.id, %(at)s, %(known)s
       ) = 'ACTIVE'
"""

_COMMITTEE_CHAIR = """
    SELECT a.assignment_uuid, m.binding
      FROM public.cmt_current(%(circle)s, %(at)s, %(known)s) m
      JOIN public.core_contextualroleassignment a
        ON a.id = public.cmt_chair_at(m.binding, %(at)s, %(known)s)
     WHERE m.organism_id = %(owner)s AND m.circle_id = %(circle)s
       AND a.membership_id = %(member)s AND a.circle_id = m.circle_id
       AND public.cmt_live(m.binding, %(at)s, %(known)s)
       AND public.elect_office_effective(a.id, %(at)s, %(known)s)
       AND public.circle_place_at(m.circle_id, a.membership_id, %(at)s, %(known)s)
"""

_BOARD_CHAIR = """
    SELECT a.assignment_uuid, c.circle_uuid
      FROM public.core_circle c
      JOIN public.core_contextualroleassignment a
        ON a.id = public.cmt_board_chair(%(owner)s, %(at)s, %(known)s)
     WHERE c.id = %(circle)s AND c.parent_organism_id = %(owner)s
       AND c.id = public.cq3_board(%(owner)s, %(at)s, %(known)s)
       AND a.membership_id = %(member)s AND a.circle_id IS NULL
"""

# Only the guarded first binding fixes the destination. A Board's work
# clause can change. Its target is not the place of every later worker.
_BINDING = """
    SELECT r.receipt, r.mandate, r.board_circle, m.circle_id, m.organism_id,
           i.organism_id, i.facts #>> '{domain_plan,committee,act}',
           r.board_target = (i.facts #> '{domain_plan,committee,target}')
      FROM public.core_cmtcustody r
      LEFT JOIN public.cmt_mandates m ON m.binding = r.mandate
      LEFT JOIN public.core_cqact i ON i.act_uuid = r.receipt AND i.operation = 'IMPLEMENT'
     WHERE r.activity = %(activity)s AND r.predecessor IS NULL
"""

_CUSTODY = """
    SELECT w.holder, w.receipt,
           h.board_circle IS NOT DISTINCT FROM r.board_circle
           AND h.board_target IS NOT DISTINCT FROM r.board_target
           AND (r.board_circle IS NOT NULL OR h.mandate = r.mandate)
      FROM public.cmt_worker(%(activity)s, %(at)s, %(known)s) w
      LEFT JOIN public.core_cmtcustody h
        ON h.receipt = w.receipt AND h.activity = %(activity)s
      LEFT JOIN public.core_cmtcustody r
        ON r.activity = h.activity AND r.receipt = %(first)s
       AND r.effective_at <= %(at)s AND r.recorded_at <= %(known)s
"""


def _one_at_each_cut(facts, query, **keys):
    pair = []
    with connections[facts.alias].cursor() as cursor:
        for at in (facts.occurred_at, facts.evaluated_at):
            cursor.execute(query, dict(keys, at=at, known=facts.evaluated_at))
            rows = cursor.fetchall()
            require(len(rows) == 1)
            pair.append(rows[0])
    return pair


def _first_binding(facts, anchor):
    with connections[facts.alias].cursor() as cursor:
        cursor.execute(_BINDING, {"activity": facts.activity.pk})
        rows = cursor.fetchall()
    if not rows:
        return None
    require(len(rows) == 1)
    first, mandate, board, circle, parent, owner, act, target_matches = rows[0]
    require(type(first) is UUID and owner == facts.owner.pk)
    if facts.scope.body is Body.COMMITTEE:
        require(act == "BIND_WORK" and board is None and mandate == anchor)
        require(circle == facts.circle.pk and parent == facts.owner.pk)
    else:
        require(act == "BIND_BOARD_WORK" and board == facts.circle.pk)
        require(target_matches is True)
    return first


def _custody_pair(facts, first, *, personal):
    require(first is not None)
    receipts = []
    with connections[facts.alias].cursor() as cursor:
        for at in (facts.occurred_at, facts.evaluated_at):
            cursor.execute(_CUSTODY, {
                "activity": facts.activity.pk, "first": first,
                "at": at, "known": facts.evaluated_at,
            })
            rows = cursor.fetchall()
            require(bool(rows))
            receipt = rows[0][1]
            require(type(receipt) is UUID)
            require(all(key == receipt and valid is True for _, key, valid in rows))
            # The same receipt may return several organisation custodians.
            holders = {person for person, _, _ in rows if person is not None}
            require((facts.actor.pk in holders) == personal)
            receipts.append(receipt)
    return tuple(receipts)


def _reserved_decision(facts: Facts) -> Basis:
    require(facts.scope.body in (Body.COMMITTEE, Body.BOARD) and facts.circle is not None)
    owner, circle = facts.owner.pk, facts.circle.pk
    earlier, current = _one_at_each_cut(
        facts, _RESERVED_MEMBER, owner=owner, actor=facts.actor.pk,
    )
    member, member_uuid = earlier
    require(earlier == current and type(member_uuid) is UUID)

    anchor = first = None
    if facts.action is not Action.CREATE:
        opening_proof = facts.opening_basis
        require(opening_proof is not None and opening_proof.source is Source.OFFICE)
        require(len(opening_proof.links) == 3 and all(type(k) is UUID for k in opening_proof.links))
        anchor = opening_proof.links[1]
        if facts.scope.body is Body.BOARD:
            require(anchor == facts.scope.circle)
        first = _first_binding(facts, anchor)

    if facts.action in (Action.ACCEPT_ASSIGNMENT, Action.DECLINE_ASSIGNMENT, Action.SUBMIT_WORK):
        # An assignment starts the clock. It cannot identify the holder.
        require(_assignment(facts).assigned_at <= facts.occurred_at)
        then, now = _custody_pair(facts, first, personal=True)
        return Basis(Source.CUSTODY, then, (now, anchor, member_uuid))

    require(facts.action in (
        Action.CREATE, Action.ASSIGN, Action.REVIEW_WORK, Action.COMPLETE_ACTIVITY,
        Action.CANCEL_ACTIVITY,
    ))
    query = _COMMITTEE_CHAIR if facts.scope.body is Body.COMMITTEE else _BOARD_CHAIR
    (then, body), (now, current_body) = _one_at_each_cut(
        facts, query, owner=owner, circle=circle, member=member,
    )
    require(type(then) is UUID and type(now) is UUID)
    require(type(body) is UUID and body == current_body)
    require(facts.action is Action.CREATE or body == anchor)
    links = (now, body, member_uuid)
    if facts.action is Action.ASSIGN:
        # Binding follows the offer. A later replay still needs the Chair.
        require(facts.command.assignee_identity_id == facts.actor.identity_id)
    elif facts.action in (Action.REVIEW_WORK, Action.COMPLETE_ACTIVITY):
        submission = models.ServiceWorkSubmission.objects.using(facts.alias).get(
            activity_id=facts.activity.pk,
        )
        require(submission.submitted_by_id != facts.actor.pk)
        receipts = _custody_pair(facts, first, personal=False)
        links = (now, body, *receipts)
    return Basis(Source.OFFICE, then, links)
