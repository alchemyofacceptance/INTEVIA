"""Governed Circle commands. All externally supplied identifiers are scoped inside the registered LO lock."""

import logging
import re
from contextlib import contextmanager
from datetime import timedelta, timezone
from hashlib import sha256
from unicodedata import normalize
from uuid import uuid4, uuid5

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction

from core import models
from src.intevia.services import committee_refresh, circle_short_labels as labels
from src.intevia.services.circle_birth_messages import BirthRefused, FIXED_CLASH
from src.intevia.services import scoped_determinations as scoped
from src.intevia.services.circle_participation import CircleAccessRefused
from src.intevia.services.clock import database_now
from src.intevia.services.organism_authority import authority_target_fingerprint
from src.intevia.services.organism_command_support import (
    _canonical_key,
    _canonical_uuid,
    _empty_anchor_fingerprint,
    _lock_actor,
    _lock_registered_organism,
)
from src.intevia.services.organism_entitlement_service import (
    check_allowance,
    entitlement_summary,
    S015EntitlementTechnicalFailure,
)


def qualified_root(alias, lo, at):
    with connections[alias].cursor() as cursor:
        cursor.execute("SELECT public.r_circle_root_qualified(%s,%s,%s)",[lo.pk,at,at])
        return cursor.fetchone()[0] is True


def check_creation_allowance(alias, lo, at, *, named=False):
    try:
        check = check_allowance(lo.organism_id, "circles", 1, at, database_alias=alias)
        if check.status == "within":
            return
        if named and check.status == "cannot_check":
            raise BirthRefused("R61")
        if named:
            if check.limit == 9 and entitlement_summary(
                lo.organism_id, at=at, database_alias=alias,
            )["package"] == "FREE_TIER":
                raise BirthRefused("R60")
            raise BirthRefused("R60", allowance_reason=check.message)
    except S015EntitlementTechnicalFailure:
        if not named:
            raise
        raise BirthRefused("R61") from None
    raise CircleAccessRefused(check.message)


_UNAVAILABLE = "This request cannot use the selected Circle or membership. Check the organisation and selection."


def unavailable():
    raise CircleAccessRefused(_UNAVAILABLE)


def _circle_unavailable(cause=None):
    """Raise CircleAccessRefused with code CIRCLE_UNAVAILABLE.

    Use the same message as unavailable(). Chain the supplied
    cause, or suppress implicit exception context if none is
    given. This helper never returns.
    """
    refusal = CircleAccessRefused(_UNAVAILABLE)
    refusal.code = "CIRCLE_UNAVAILABLE"
    raise refusal from cause


@contextmanager
def command_context(alias, credential, organism_uuid, *, require_member=False):
    with committee_refresh.atomic(CircleAccessRefused, using=alias):
        actor = _lock_actor(
            database_alias=alias, credential=credential, unavailable=CircleAccessRefused
        )
        if require_member and not models.OrganismMembership.objects.using(alias).filter(
            living_organism__organism_id=organism_uuid, identity=actor, state="ACTIVE"
        ).exists():
            unavailable()
        _lock_registered_organism(alias, organism_uuid)
        lo = (
            models.LivingOrganism.objects.using(alias)
            .filter(organism_id=organism_uuid)
            .first()
        )
        if lo is None:
            unavailable()
        yield lo, actor, database_now(alias)


def target_circle(alias, lo, circle_uuid):
    circle = (
        models.Circle.objects.using(alias)
        .filter(parent_organism=lo, circle_uuid=circle_uuid)
        .first()
    )
    if circle is None:
        unavailable()
    return circle


def case_scope(lo, target, act, actor, beneficiary):
    return scoped.Scope(
        lo.organism_id,
        target,
        act,
        scoped.Type.EXECUTION_ELIGIBILITY_QUALIFICATION,
        actor.pk,
        beneficiary.pk,
        lo.founding_authority_basis.basis_uuid,
    )


def evidence(alias, lo, target, act, actor, beneficiary, at):
    scope = case_scope(lo, target, act, actor, beneficiary)
    source = scoped.qualified(alias, scope, at, at)
    with connections[alias].cursor() as cur:
        cur.execute(
            "SELECT public.circle_decision(%s,%s,%s,%s)",
            [lo.pk, source.determination_uuid, at, at],
        )
        (decision,) = cur.fetchone()
    if decision is None:
        raise CircleAccessRefused(
            "This act needs a current mandate covering this person and Circle. Check the governing instrument."
        )
    return source, decision


def _office_source(alias, query, params, target, act, actor, subject):
    """Resolve the holding at the cut, then bind its reference to this particular act."""
    with connections[alias].cursor() as cursor:
        cursor.execute(query, params)
        office, = cursor.fetchone()
        if office is None:
            unavailable()
        cursor.execute("SELECT public.circle_office_decision(%s,%s,%s,%s,%s)",
                       [office, target, act, actor.pk, subject.pk])
        return office, cursor.fetchone()[0]


def lo_source(alias, lo, target, act, actor, at):
    return _office_source(alias, "SELECT public.circle_lo_office(%s,%s,%s,%s)",
                          [lo.pk, actor.pk, at, at], target, act, actor, actor)


def write_event(
    alias,
    anchor,
    actor,
    action,
    outcome,
    source,
    ref,
    event_uuid,
    at,
    *,
    composed=None,
    deadline=None,
    occurred=None,
    received=None,
):
    """Append to the bound anchor using its checked head and refresh its authoritative cache."""
    circle = isinstance(anchor, models.Circle)
    head = anchor.head_event if circle else anchor.head_state_event
    token = anchor._meta.db_table
    lo = anchor.parent_organism if circle else anchor.membership.living_organism
    key = "circle:" + str(event_uuid)
    fp = authority_target_fingerprint(
        {
            "anchor": str(anchor.circle_uuid if circle else anchor.assignment_uuid),
            "action": action,
            "evidence": ref,
            "source": source,
            "request": key,
        }
    )
    with connections[alias].cursor() as cur:
        cur.execute(
            """SELECT public.s015_append_event(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'{}',%s,
                         %s,%s,%s::integer,%s,%s,%s)""",
            [
                token,
                anchor.pk,
                action,
                outcome,
                at,
                occurred or at,
                received or at,
                actor.pk,
                lo.founding_authority_basis_id,
                source,
                ref,
                key,
                fp,
                deadline,
                event_uuid,
                head.pk if head else None,
                head.sequence if head else None,
                None if composed or action in {"CREATE_DORMANT", "ASSIGN", "ACTIVATE"} else actor.access_epoch,
                composed,
                key,
            ],
        )
        cur.execute(
            "SELECT public.s015_refresh_governed_cache(%s,%s,%s,NULL)",
            [token, anchor.pk, at],
        )
    return event_uuid


def _birth_authority(alias, lo, actor, at, circle_uuid, purpose):
    # Interim SF-A3. Only the authority step widens under V11-31.
    with connections[alias].cursor() as cur:
        cur.execute("SELECT public.disc_member_state(%s,%s,%s)", [lo.pk, actor.pk, at])
        state, = cur.fetchone()
    if state != "ACTIVE":
        raise BirthRefused("R63")
    # No evidence is recorded for a malformed submission. The same input
    # must pass canonical validation before this reference can be used.
    raw = purpose if type(purpose) is str and len(purpose) <= 240 else ""
    act = "FORM:GENERIC:" + sha256(raw.encode()).hexdigest()
    try:
        return _office_source(
            alias, "SELECT public.education_formation(%s,%s,%s,%s,%s)",
            [lo.pk, circle_uuid, actor.pk, at, at], circle_uuid, act, actor, actor,
        )[1]
    except CircleAccessRefused:
        raise BirthRefused("R59") from None


def _birth_text(value, field, limit, missing, long):
    if type(value) is not str or not value.strip():
        raise BirthRefused(missing)
    if len(value) > limit:
        raise BirthRefused(long)
    if "\x00" in value:
        raise BirthRefused("R62")
    try:
        return _canonical_key(value, field, limit)
    except ValueError:
        raise BirthRefused("R62") from None


def _authority_lost(error, *, batch=False):
    """Recognise the checks treated as loss of authority.

    Return true for SQLSTATE 23514 on the direct cause with
    primary message U4E_FIRST_STANDING,
    U4F_ACTIVATION_AUTHORITY, U4F_OFFICE_LAPSED or
    U4D_OPENING_AUTHORITY.

    With batch=True also count R_ROOT_CIRCLE_BATCH_SOURCE,
    U4I_BATCH_LAPSE and U4D_CIRCLE_CAPACITY. Otherwise return
    false. The caller decides how to handle the error.
    """
    cause = error.__cause__
    reason = getattr(getattr(cause, "diag", None), "message_primary", None)
    return getattr(cause, "sqlstate", None) == "23514" and (
        reason in {"U4E_FIRST_STANDING", "U4F_ACTIVATION_AUTHORITY",
                   "U4F_OFFICE_LAPSED", "U4D_OPENING_AUTHORITY"}
        or (batch and reason in {"R_ROOT_CIRCLE_BATCH_SOURCE", "U4I_BATCH_LAPSE",
                                     "U4D_CIRCLE_CAPACITY"})
    )


def form(
    *,
    credential,
    organism_uuid,
    circle_uuid,
    kind,
    purpose,
    request_uuid,
    alias="default",
    name=None,
    short_label=None,
):
    """Birth an ordinary Circle or open one special Circle and activate it with its first Coordinator while voting is off."""
    if kind not in {"GENERIC", "APPLICATION", "FINANCE", "OPERATIONS"}:
        raise CircleAccessRefused(
            "Choose an ordinary Circle kind or use the existing GOVERNANCE creation route."
        )
    named = name is not None or short_label is not None
    try:
        organism_uuid = models.LivingOrganism._meta.get_field("organism_id").to_python(organism_uuid)
        if organism_uuid is None:
            raise ValueError
    except (TypeError, ValueError, AttributeError, ValidationError):
        if kind == "GENERIC" and named:
            raise BirthRefused("R63") from None
        _circle_unavailable()
    if kind != "GENERIC":
        try:
            circle_uuid = _canonical_uuid(circle_uuid, "circle_uuid")
            request_uuid = _canonical_uuid(request_uuid, "request_uuid")
            purpose = _canonical_key(purpose, "purpose", 240)
            purpose.encode("utf-8")
        except (TypeError, ValueError):
            _circle_unavailable()
        if "\x00" in purpose:
            _circle_unavailable()
    if named and kind != "GENERIC":
        _circle_unavailable()
    if type(short_label) is str:
        short_label = normalize("NFC", short_label)
    try:
        try:
            with command_context(alias, credential, organism_uuid, require_member=named) as (lo, actor, at):
                return _form_locked(alias, credential, lo, actor, at, circle_uuid, kind,
                                    purpose, request_uuid, name, short_label, named)
        except IntegrityError as error:
            cause = error.__cause__
            if kind != "GENERIC" and _authority_lost(error):
                _circle_unavailable(error)
            if (getattr(cause, "sqlstate", None) != "23505"
                    or getattr(getattr(cause, "diag", None), "constraint_name", None) != "u4_label_once"
                    or connections[alias].in_atomic_block or not connections[alias].get_autocommit()):
                raise
            if not named:
                raise CircleAccessRefused(FIXED_CLASH) from None
        # Only the exact label conflict can reach this fresh, post-rollback read.
        with command_context(alias, credential, organism_uuid, require_member=named) as (lo, actor, at):
            _birth_authority(alias, lo, actor, at, circle_uuid, purpose)
            labels.clash(alias, lo, at, name, short_label)
    except BirthRefused:
        raise
    except CircleAccessRefused as error:
        if kind != "GENERIC" and str(error) == _UNAVAILABLE and not getattr(error, "code", None):
            _circle_unavailable()
        if not named or str(error) == committee_refresh.BUSY:
            raise
        raise BirthRefused("R63") from None


def _special_source(alias, lo, actor, circle_uuid, kind, request_uuid, purpose, at):
    """Return the authority row for a special opening.

    Use at for both effective time and knowledge time. The
    organisation must be active with its founding basis in
    force. The opener needs ACTIVE membership, a membership
    period and a qualified Organisation Coordinator office with
    a matching ASSIGN event.

    Voting must be off and no Board may be active. A GOVERNANCE
    Circle with an event visible at these times must have a
    readable state. No such event is required.

    Allow APPLICATION, FINANCE or OPERATIONS. At the platform
    root allow only FINANCE or OPERATIONS, only by its founder,
    and the root must qualify. For each of form, admit,
    nominate, appoint and activate, the latest matching
    eligibility finding, if any, must be QUALIFIED and
    uncontested.

    Require exactly one row from u4d_source or raise
    CIRCLE_UNAVAILABLE. Return member_key, member_uuid,
    rule_key, basis_text, opening_ref and admission_ref in that
    order.
    """
    with connections[alias].cursor() as cur:
        cur.execute(
            """SELECT member_key, member_uuid, rule_key, basis_text, opening_ref, admission_ref
                 FROM public.u4d_source(%s,%s,%s,%s,%s,%s,%s,%s)""",
            [lo.pk, circle_uuid, kind, actor.pk, request_uuid, purpose, at, at],
        )
        rows = cur.fetchmany(2)
    if len(rows) != 1:
        _circle_unavailable()
    return rows[0]


def _take_first_special_office(alias, lo, circle, actor, place, key):
    """Seat the first Coordinator, then activate the Circle.

    At a fresh database time, u4e_first checks the opening
    against its original authority, the linked request and
    accepted self-admission, and a valid place in the same
    membership period.

    Raise CIRCLE_UNAVAILABLE unless exactly one row names the
    actor and the supplied place's membership, the place belongs
    to this Circle and the assignment key is unused.

    Create the PROPOSED Coordinator assignment under the opening
    key. Record PROPOSE with the place as evidence. Refresh the
    assignment and record ASSIGN to ACTIVE at a fresh time with
    the standing evidence. Use the derived event keys and call
    _activate_special. Errors pass through.
    """
    from src.intevia.services.organism_role_service import _circle_coordinator_definition

    at = database_now(alias)
    with connections[alias].cursor() as cur:
        cur.execute(
            """SELECT member_key, holder, proposal_key, seating_key, place_text,
                      nomination, appointment, standing_text
                 FROM public.u4e_first(%s,%s,%s,%s)""",
            [circle.pk, key, at, at],
        )
        rows = cur.fetchmany(2)
    if len(rows) != 1:
        _circle_unavailable()
    member, holder, propose, assign, evidence, nomination, appointment, standing = rows[0]
    if holder != actor.pk or member != place.membership_id or place.circle_id != circle.pk:
        _circle_unavailable()
    if models.ContextualRoleAssignment.objects.using(alias).filter(assignment_uuid=key).exists():
        _circle_unavailable()
    definition = _circle_coordinator_definition(alias, lo, actor, nomination, at)
    office = models.ContextualRoleAssignment.objects.using(alias).create(
        assignment_uuid=key, membership_id=member, role_definition=definition, circle=circle,
        state="PROPOSED", current_state_effective_at=at, state_known_at=at,
        state_source_event_set_fingerprint=_empty_anchor_fingerprint(
            database_alias=alias, anchor_token="core_contextualroleassignment", anchor_uuid=key),
    )
    write_event(alias, office, actor, "PROPOSE", "PROPOSED", nomination, evidence, propose, at)
    office.refresh_from_db(using=alias)
    write_event(alias, office, actor, "ASSIGN", "ACTIVE", appointment, standing, assign, database_now(alias))
    _activate_special(alias, circle, actor)


def _activate_special(alias, circle, actor):
    """Activate the Circle under the opener's authority.

    Refresh the Circle and read u4f_activation at a fresh
    database time. The actor must have entered the opening and
    its authority must still give the same reference. The first
    Coordinator must have the matching proposal and appointment,
    consent, an active assignment and qualified standing.

    Raise CIRCLE_UNAVAILABLE unless exactly one row matches. Use
    its key, decision and evidence to record ACTIVATE to ACTIVE.
    Refresh the Circle again. Write errors pass through.
    """
    circle.refresh_from_db(using=alias)
    at = database_now(alias)
    with connections[alias].cursor() as cur:
        cur.execute("""SELECT activation_key, decision_text, reference_text
                       FROM public.u4f_activation(%s,%s,%s,%s)""", [circle.pk, actor.pk, at, at])
        rows = cur.fetchmany(2)
    if len(rows) != 1:
        _circle_unavailable()
    key, decision, evidence_text = rows[0]
    write_event(alias, circle, actor, "ACTIVATE", "ACTIVE", decision, evidence_text, key, at)
    circle.refresh_from_db(using=alias)
    _open_circle_discussion(actor.credential, circle.parent_organism, circle, key)


def _verified_activation(alias, circle, actor, key=None):
    """Return a special Circle's checked activation key.

    Finds the Circle's sequence-2 ACTIVATE event to ACTIVE
    entered by the actor, and accepts it only if its key,
    decision and evidence equal what public.u4f_activation
    rebuilds at that event's own cuts. With key given, the
    event's key must also equal it. Otherwise raises
    CIRCLE_UNAVAILABLE. Read only: activate calls it for
    special kinds, which it never writes, and so does
    _special_receipt on replay.
    """
    with connections[alias].cursor() as cur:
        cur.execute("""SELECT live.event_uuid FROM public.core_circlestateevent live
                       CROSS JOIN LATERAL public.u4f_activation(live.circle_id,live.enterer_identity_id,
                                               live.effective_at,live.recorded_at) bound
                       WHERE live.circle_id=%s AND live.enterer_identity_id=%s AND live.sequence=2
                         AND live.action='ACTIVATE' AND live.resulting_state='ACTIVE'
                         AND live.event_uuid=bound.activation_key
                         AND live.authority_decision_reference=bound.decision_text
                         AND live.evidence_reference=bound.reference_text""", [circle.pk, actor.pk])
        rows = cur.fetchmany(2)
    if len(rows) != 1 or (key is not None and rows[0][0] != key):
        _circle_unavailable()
    return rows[0][0]



def _special_place(alias, lo, circle, actor, at, key, proof):
    """Give the opener a place in the new special Circle.

    proof is _special_source's row. Writes, at one cut and
    all keyed by the opening's UUID: a CircleJoinRequest
    initiated by the APPLICANT, consent reference
    "u4d1:<key>", no message; a CircleAdmissionDecision on
    route SPECIAL_TAKE_UP and constitutional route
    ORG_COORD_NO_VOTE, decided by the actor for themselves
    (office:LO_COORDINATOR, self_decision) with outcome
    ACCEPT and proof's basis and admission reference; and
    the CircleParticipation. Then _take_first_special_office.
    Storage guards re-check every row.
    """
    member_id, member_uuid, rule_key, basis, _, admission = proof
    facts = dict(seat_rule_uuid=rule_key, seat_id=str(member_uuid), enterer_identity=actor,
                 occurred_at=at, effective_at=at, received_at=at)
    request = models.CircleJoinRequest.objects.using(alias).create(
        request_uuid=key, circle=circle, membership_id=member_id, initiated_by="APPLICANT",
        consent_reference="u4d1:" + str(key), join_message=None, **facts,
    )
    transport = dict(actor_state="LIVING_ORGANISM", actor_capacity="STANDING", entry_mode="TRANSPORT",
                     composing_rule_state="NA_TRANSPORT", composer_state="NA_TRANSPORT", **facts)
    decision = models.CircleAdmissionDecision.objects.using(alias).create(
        decision_uuid=key, request=request, route="SPECIAL_TAKE_UP", constitutional_route="ORG_COORD_NO_VOTE",
        deciding_party="office:LO_COORDINATOR", deciding_identity=actor, self_decision=True, outcome="ACCEPT",
        settings_basis=basis, authority_decision_reference=admission, **transport,
    )
    place = models.CircleParticipation.objects.using(alias).create(
        participation_uuid=key, circle=circle, membership_id=member_id, decision=decision, **transport,
    )
    _take_first_special_office(alias, lo, circle, actor, place, key)


def _legacy_receipt(alias, lo, actor, circle_uuid, kind, key, ref):
    """Return the actor's own instrument-backed opening receipt.

    Match the organisation, Circle UUID, kind and first
    CREATE_DORMANT event by enterer, key and evidence. At the
    event's effective and recorded times, use the kind and
    purpose hash to find the latest qualifying evidence for
    formation. The latest matching eligibility finding must
    qualify and pass its checks. The mandate must be qualified,
    uncontested and unexpired.

    The rebuilt decision must match both the event and the
    Circle's founding reference. Raise CIRCLE_UNAVAILABLE unless
    exactly one row matches. Fetch and return that Circle
    without granting any new authority.
    """
    # A non-holder can only read their own instrument receipt. Never look up
    # an unscoped key for that caller or use a legacy proof for a fresh act.
    with connections[alias].cursor() as cur:
        cur.execute(
            """SELECT c.id FROM public.core_circle c
                 JOIN public.core_circlestateevent e ON e.circle_id=c.id
                 WHERE c.parent_organism_id=%s AND c.circle_uuid=%s AND c.kind=%s
                   AND e.enterer_identity_id=%s AND e.event_uuid=%s AND e.sequence=1
                   AND e.action='CREATE_DORMANT' AND e.evidence_reference=%s
                   AND e.authority_decision_reference=c.founding_reference
                   AND e.authority_decision_reference=public.circle_decision(c.parent_organism_id,
                       public.circle_source(c.parent_organism_id,c.circle_uuid,
                         'FORM:'||c.kind||':'||encode(sha256(convert_to(substr(e.evidence_reference,16),'UTF8')),'hex'),
                         e.enterer_identity_id,e.enterer_identity_id,e.effective_at,e.recorded_at),
                       e.effective_at,e.recorded_at)""",
            [lo.pk, circle_uuid, kind, actor.pk, key, ref],
        )
        rows = cur.fetchmany(2)
    if len(rows) != 1:
        _circle_unavailable()
    return models.Circle.objects.using(alias).get(pk=rows[0][0], parent_organism=lo)


def _special_receipt(alias, lo, actor, opening):
    """Return the Circle for a replayed special opening.

    Look for the actor's place in this Circle with the opening
    key on the place, decision and request. Require
    SPECIAL_TAKE_UP under ORG_COORD_NO_VOTE, the actor as
    decider and a request for this Circle with matching u4d1
    consent. Only if this lookup finds no match, return the
    result of _legacy_receipt.

    Otherwise require u4e_seated at the effective and recorded
    times of the first assignment's sequence-two ASSIGN. Then
    verify activation at its own event times. Either failed
    check raises CIRCLE_UNAVAILABLE.
    """
    key = opening.event_uuid
    if models.CircleParticipation.objects.using(alias).filter(
        circle_id=opening.circle_id, participation_uuid=key, membership__identity=actor,
        decision__decision_uuid=key, decision__route="SPECIAL_TAKE_UP",
        decision__constitutional_route="ORG_COORD_NO_VOTE", decision__deciding_identity=actor,
        decision__request__request_uuid=key, decision__request__circle_id=opening.circle_id,
        decision__request__consent_reference="u4d1:" + str(key),
    ).exists():
        # Check the first seat at its own cuts. Later events do not rewrite the receipt.
        with connections[alias].cursor() as cur:
            cur.execute("""SELECT public.u4e_seated(a.circle_id,a.id,s.effective_at,s.recorded_at)
                             FROM public.core_contextualroleassignment a
                             JOIN public.core_contextualroleassignmentstateevent s ON s.assignment_id=a.id
                            WHERE a.circle_id=%s AND a.assignment_uuid=%s AND s.action='ASSIGN' AND s.sequence=2""",
                        [opening.circle_id, key])
            if cur.fetchone() != (True,):
                _circle_unavailable()
        _verified_activation(alias, opening.circle, actor)
        return opening.circle
    return _legacy_receipt(alias, lo, actor, opening.circle.circle_uuid, opening.circle.kind,
                           key, opening.evidence_reference)


def _replay_refused(kind):
    """Refuse a request key reused for a different opening.

    Raise BirthRefused with R62 for GENERIC. For any other kind
    raise CircleAccessRefused with CIRCLE_UNAVAILABLE. Never
    return.
    """
    if kind == "GENERIC":
        raise BirthRefused("R62")
    _circle_unavailable()


def _root_ordinary(alias, lo, actor, batch_key, name):
    from src.intevia.services import root_circles

    if not connections[alias].in_atomic_block or name not in root_circles.SHORT_LABELS:
        unavailable()
    batch_key = _canonical_uuid(batch_key, "batch_key")
    at = database_now(alias)
    root_circles._founder(alias, lo, actor, at)
    return _form_locked(
        alias, actor.credential, lo, actor, at, uuid5(lo.organism_id, "R:initial:" + name),
        "GENERIC", dict(root_circles.INVENTORY)[name], uuid5(batch_key, name),
        name, root_circles.SHORT_LABELS[name], True, root_batch=batch_key,
    )


def _root_reservation(alias, lo, at, circle_uuid, request_uuid, name, label, purpose, batch_key):
    if not lo.platform_root:
        return
    # The historical 0143 rehearsal has no label functions. It supplies
    # descriptions separately. Current unnamed anchors are checked at commit.
    if name is None and label is None:
        return
    with connections[alias].cursor() as cur:
        cur.execute("""SELECT slot.full_name,slot.short_label,slot.kind,slot.purpose,hit.by_name,hit.by_label
                         FROM public.u4h_slots() slot
                         CROSS JOIN LATERAL public.u4i_reserved(%s,%s,slot.full_name,slot.short_label) hit
                        WHERE hit.by_name OR hit.by_label
                           OR public.u4h_key(%s,'R:initial:'||slot.full_name)=%s""",
                    [name, label, lo.organism_id, circle_uuid])
        rows = cur.fetchall()
    if batch_key is not None:
        if (len(rows) == 1 and rows[0][:4] == (name, label, "GENERIC", purpose)
                and circle_uuid == uuid5(lo.organism_id, "R:initial:" + name)
                and request_uuid == uuid5(batch_key, name) and qualified_root(alias, lo, at)):
            return
        unavailable()
    if rows:
        blocked_name = any(row[4] for row in rows)
        blocked_label = any(row[5] for row in rows)
        if not blocked_name and not blocked_label:
            raise BirthRefused("R63")
        raise BirthRefused("R49" if blocked_name and blocked_label else "R46" if blocked_name else "R45")


@contextmanager
def _activation_target(alias, credential, organism_uuid, circle_uuid):
    """Check the office before looking up the Circle.

    Within command_context, require ACTIVE membership and the
    organisation lock. Require a qualified Organisation
    Coordinator office, then find the Circle in that
    organisation. Yield lo, actor, at, circle and office.

    Handle CircleAccessRefused on entry, in the caller's block
    and on exit. Always pass through the BUSY message and the
    CIRCLE_UNAVAILABLE code. Convert all other such refusals
    before the yield to CIRCLE_UNAVAILABLE. From the yield
    onwards convert only the uniform unavailable message and
    pass other refusals through.
    """
    authorised = False
    try:
        with command_context(alias, credential, organism_uuid, require_member=True) as (lo, actor, at):
            # Prove the office before reading a target, even a missing one.
            with connections[alias].cursor() as cur:
                cur.execute("SELECT public.education_activation(%s,%s,%s,%s,%s)",
                            [lo.pk, circle_uuid, actor.pk, at, at])
                office, = cur.fetchone()
                if office is None:
                    _circle_unavailable()
            circle = target_circle(alias, lo, circle_uuid)
            authorised = True
            yield lo, actor, at, circle, office
    except CircleAccessRefused as error:
        if str(error) == committee_refresh.BUSY or getattr(error, "code", None) == "CIRCLE_UNAVAILABLE":
            raise
        if not authorised or str(error) == _UNAVAILABLE:
            _circle_unavailable()
        raise



def _form_locked(alias, credential, lo, actor, at, circle_uuid, kind,
                 purpose, request_uuid, name, short_label, named, *, root_batch=None):
    """Return a replayed or newly opened Circle under lock.

    For GENERIC, check birth authority first. For a named birth
    check the short label type, then validate the name and
    purpose. For an unnamed GENERIC birth check the purpose
    alone. For a special kind without a qualified Organisation
    Coordinator office, go straight to _legacy_receipt before
    looking up the request key.

    For a used key require the same organisation, Circle UUID,
    kind, CREATE_DORMANT action, purpose evidence and enterer.
    Match the name and short label for a named birth, or require
    no description. On mismatch call _replay_refused. Return the
    ordinary Circle or check _special_receipt for a special one.

    For a fresh special opening check _special_source, require a
    batch key at the root, then reject a used Circle UUID. For a
    fresh GENERIC birth at the root call _root_reservation.
    Check the creation allowance, then the labels if named. For
    a special kind refuse an existing Circle of that kind before
    checking the fixed label.

    Create the dormant Circle and record CREATE_DORMANT. For a
    special Circle call _special_place to admit, seat and
    activate. Otherwise seat the founder, activate and refresh
    the Circle, then store the description if a name was
    supplied. Return the Circle. Refusals and storage errors
    pass to the caller.
    """
    if kind == "GENERIC":
        source = _birth_authority(alias, lo, actor, at, circle_uuid, purpose)
    if named:
        if type(short_label) not in (str, type(None)):
            raise BirthRefused("R43")
        name = _birth_text(name, "name", 90, "R37", "R38")
        purpose = _birth_text(purpose, "purpose", 240, "R39", "R40")
    elif kind == "GENERIC":
        purpose = _canonical_key(purpose, "purpose", 240)
    ref = "circle-purpose:" + purpose
    if kind != "GENERIC":
        with connections[alias].cursor() as cur:
            cur.execute("SELECT public.circle_lo_office(%s,%s,%s,%s)", [lo.pk, actor.pk, at, at])
            office, = cur.fetchone()
        if office is None:
            return _legacy_receipt(alias, lo, actor, circle_uuid, kind, request_uuid, ref)
    previous = models.CircleStateEvent.objects.using(alias).filter(event_uuid=request_uuid).first()
    if previous:
        if (previous.circle.parent_organism_id, previous.circle.circle_uuid, previous.circle.kind,
            previous.action, previous.evidence_reference) != (lo.pk, circle_uuid, kind, "CREATE_DORMANT", ref):
            _replay_refused(kind)
        with connections[alias].cursor() as cur:
            cur.execute("SELECT enterer_identity_id FROM public.core_circlestateevent WHERE id=%s",
                        [previous.pk])
            if cur.fetchone()[0] != actor.pk:
                _replay_refused(kind)
        descriptions = models.CircleBirthDescription.objects.using(alias).filter(
            circle=previous.circle, birth_event=previous,
        )
        if named:
            if descriptions.values_list("name", "short_label").first() != (name, short_label):
                _replay_refused(kind)
        elif descriptions.exists():
            # An unnamed replay needs only proof of absence, also on historical schemas.
            _replay_refused(kind)
        if kind != "GENERIC":
            return _special_receipt(alias, lo, actor, previous)
        return previous.circle
    if kind != "GENERIC":
        proof = _special_source(alias, lo, actor, circle_uuid, kind, request_uuid, purpose, at)
        if lo.platform_root and root_batch is None:
            _circle_unavailable()
        source = proof[4]
        if models.Circle.objects.using(alias).filter(circle_uuid=circle_uuid).exists():
            _circle_unavailable()
    if kind == "GENERIC" and lo.platform_root:
        _root_reservation(alias, lo, at, circle_uuid, request_uuid, name, short_label, purpose, root_batch)
    check_creation_allowance(alias, lo, at, named=named)
    if named:
        labels.check(alias, lo, at, name, short_label)
    if kind != "GENERIC":
        if (
            models.Circle.objects.using(alias)
            .filter(parent_organism=lo, kind=kind)
            .exists()
        ):
            raise CircleAccessRefused(
                "This organisation already has the designated Circle. Use its existing record."
            )
        labels.check_fixed(alias, lo, kind)
    circle = models.Circle.objects.using(alias).create(
        circle_uuid=circle_uuid,
        parent_organism=lo,
        kind=kind,
        state=models.Circle.State.DORMANT,
        current_state_effective_at=at,
        state_known_at=at,
        founding_reference=source,
        state_source_event_set_fingerprint=_empty_anchor_fingerprint(
            database_alias=alias,
            anchor_token="core_circle",
            anchor_uuid=circle_uuid,
        ),
    )
    write_event(
        alias,
        circle,
        actor,
        "CREATE_DORMANT",
        "DORMANT",
        source,
        ref,
        request_uuid,
        at,
    )
    if kind != "GENERIC":
        _special_place(alias, lo, circle, actor, at, request_uuid, proof)
    else:
        _seat_founder_and_activate(alias, lo, actor, credential, circle, request_uuid)
        circle.refresh_from_db(using=alias)
        if name is not None:
            models.CircleBirthDescription.objects.using(alias).create(
                circle=circle,
                birth_event=models.CircleStateEvent.objects.using(alias).get(circle=circle, event_uuid=request_uuid),
                name=name, short_label=short_label, purpose=purpose, enterer=actor,
                enterer_access_epoch=actor.access_epoch, effective_at=database_now(alias),
            )
    return circle


def _seat_founder_and_activate(alias, lo, actor, credential, circle, opening_uuid):
    member = models.OrganismMembership.objects.using(alias).get(living_organism=lo, identity=actor, state="ACTIVE")
    at = database_now(alias)
    opening = models.CircleStateEvent.objects.using(alias).get(circle=circle, event_uuid=opening_uuid)
    place = models.CircleParticipation.objects.using(alias).create(
        circle=circle, membership=member, birth_event=opening, seat_id=str(member.membership_uuid),
        seat_rule_uuid=lo.founding_authority_basis.basis_uuid, actor_state="LIVING_ORGANISM",
        actor_capacity="STANDING", entry_mode="TRANSPORT", enterer_identity=actor,
        composing_rule_state="NA_TRANSPORT", composer_state="NA_TRANSPORT",
        effective_at=at, occurred_at=at, received_at=at)
    _take_circle_office(alias, lo, credential, circle, place, uuid5(opening.event_uuid, "first-circle-coordinator"))
    activate(credential=credential, organism_uuid=lo.organism_id, circle_uuid=circle.circle_uuid,
             request_uuid=uuid4(), alias=alias)


def _vacancy_at(alias, circle, at, *, known=None):
    """Read the episode at its effective cut using the evidence visible at the knowledge cut."""
    if known is None:
        known = at
    if circle.kind != "GENERIC":
        return None
    with connections[alias].cursor() as cursor:
        cursor.execute("""SELECT e.cause,e.status,e.deadline,EXISTS (
                SELECT FROM public.core_circlestateevent d WHERE d.circle_id=%s AND d.action='BECOME_DORMANT'
                AND d.evidence_reference='vacancy:'||e.cause AND d.effective_at=e.deadline AND d.recorded_at<=%s)
            FROM public.circle_episode(%s,%s,%s) e""", [circle.pk, known, circle.pk, at, known])
        return cursor.fetchone()


def settle_vacancy(alias, circle, actor, *, membership_exit=None):
    """Called after authority and replay under the LO lock. The surrounding action owns rollback."""
    if circle.kind != "GENERIC":
        return
    known = database_now(alias)
    episode = _vacancy_at(alias, circle, known)
    if episode is None or episode[3]:
        return
    if membership_exit is not None and episode[1] == "EXPIRED":
        member_id, exit_at = membership_exit
        if exit_at < episode[2]:
            # Project circle_last_ending under the LO lock, before U3 ends this member's places.
            # Any other unended place leaves settlement at the ordinary execution cut.
            with connections[alias].cursor() as cursor:
                cursor.execute("""SELECT CASE WHEN bool_and(p.membership_id=%s OR e.id IS NOT NULL)
                    THEN greatest(%s, max(e.effective_at)) END
                    FROM public.core_circleparticipation p
                    LEFT JOIN public.core_circleparticipationend e ON e.participation_id=p.id
                        AND e.effective_at<=%s AND e.received_at<=%s AND e.recorded_at<=%s
                    WHERE p.circle_id=%s""", [member_id, exit_at, known, known, known, circle.pk])
                final_at = cursor.fetchone()[0]
            if final_at is not None:
                episode = _vacancy_at(alias, circle, final_at, known=known)
                if episode is None or episode[3]:
                    return
    cause, status, _, _ = episode
    with connections[alias].cursor() as cursor:
        for occurrence in (("OPENED", "DORMANT") if status == "EXPIRED" else ("OPENED",)):
            cursor.execute("SELECT public.circle_record_vacancy(%s,%s,%s,%s)",
                           [circle.parent_organism_id, cause, occurrence, actor.pk])
    circle.refresh_from_db(using=alias, fields=["state", "head_event"])


def _deadline_text(deadline):
    return deadline.astimezone(timezone.utc).strftime("%d %B %Y at %H:%M UTC").lstrip("0")


def _has_lo_coordinator(alias, lo, at):
    with connections[alias].cursor() as cur:
        cur.execute("""SELECT EXISTS(SELECT FROM public.core_organismmembership m WHERE m.living_organism_id=%s
            AND public.circle_lo_office(%s,m.identity_id,%s,%s) IS NOT NULL)""", [lo.pk, lo.pk, at, at])
        return cur.fetchone()[0]


def _expired_recovery_message(episode, parent_available):
    _, _, deadline, recorded = episode
    when = _deadline_text(deadline)
    reason = (f"This Circle became dormant on {when} because it had no Coordinator" if recorded
              else f"This Circle's recovery period ended at {when}")
    if parent_available:
        return (f"You were not appointed. {reason}. Nothing changed and your place is kept. "
                "Ask an Organisation Coordinator to reseat the Circle. The organisation’s Coordinators handle this.")
    return (f"You were not appointed. {reason}, and the organisation currently has no Coordinator. Your place is kept. "
            "Follow the organisation’s existing Coordinator recovery process. Once in office, an Organisation Coordinator can take "
            "the Circle office or nominate a member who accepts.")


def _expired_capacity_message(deadline, reserved, parent_available, *, claim):
    when = _deadline_text(deadline)
    if claim:
        start = "You could not claim this work."
        effect = "This attempt left the work assignment unchanged."
        if reserved:
            return ("You could not claim this work. "
                    f"The committee lost its chair and its recovery period ended at {when}. "
                    "This attempt left the work assignment unchanged. "
                    "The body named in the forming law appoints the chair, and if that body’s own Circle is dormant it must be reseated first. "
                    "Tell a member of the Board, who can raise it in the Board’s discussion.")
        if parent_available:
            return (f"{start} The Circle’s recovery period ended at {when} without a Coordinator. {effect} "
                    "Ask an Organisation Coordinator to reseat the Circle before the claim is tried again. "
                    "The organisation’s Coordinators handle ordinary Circle reseating.")
        return (f"{start} The Circle’s recovery period ended at {when}, and the organisation currently has no Coordinator. "
                f"{effect} Follow the organisation’s existing Coordinator recovery process. "
                "The Organisation Coordinator who takes office can arrange the Circle’s reseating.")
    if reserved:
        return ("This committee’s Circle is dormant. "
                f"Its recovery period ended at {when} without a chair. "
                "It cannot currently exercise its mandate. "
                "The body named in the forming law appoints the chair, and if that body’s own Circle is dormant it must be reseated first. "
                "Tell a member of the Board, who can raise it in the Board’s discussion.")
    if parent_available:
        return (f"This Circle is dormant. Its recovery period ended at {when} without a Coordinator. "
                "The Circle’s active powers are unavailable. Ask an Organisation Coordinator about reseating. "
                "An effective Organisation Coordinator can take the office or nominate a Circle member who accepts.")
    return (f"This Circle is dormant. Its recovery period ended at {when}, and the organisation currently has no Coordinator. "
            "The Circle’s active powers are unavailable. Follow the organisation’s existing Coordinator recovery process. "
            "The Organisation Coordinator who takes office can arrange the Circle’s reseating.")


def _chair_reserved(alias, circle, at):
    """0109's cmt_empty combines the binding's reservation with actual office vacancy."""
    with connections[alias].cursor() as cur:
        cur.execute("SELECT public.cmt_empty(%s,%s,%s)", [circle.pk, at, at])
        return cur.fetchone()[0]


def _reserved_recovery_message(alias, circle, at):
    # Called after access and the empty-chair reservation have both been established.
    from src.intevia.services.cq import MESSAGES

    with connections[alias].cursor() as cursor:
        cursor.execute("""WITH RECURSIVE ancestors AS (
                SELECT p.binding,p.circle_id,p.mandate FROM public.cmt_current(%s,%s,%s) m
                JOIN public.cmt_mandates p ON p.binding=(m.mandate->>'delegating_parent')::uuid
                UNION SELECT p.binding,p.circle_id,p.mandate FROM ancestors a JOIN public.cmt_mandates p
                ON p.binding=(a.mandate->>'delegating_parent')::uuid)
            SELECT EXISTS (SELECT FROM ancestors WHERE circle_id<>%s
                AND public.circle_effective_state(circle_id,%s,%s)='DORMANT')""",
                       [circle.pk, at, at, circle.pk, at, at])
        dormant_parent, = cursor.fetchone()
    return MESSAGES["CMT_PARENT_DORMANT"] if dormant_parent else MESSAGES["CMT_CHAIR_GAP"]


def _take_circle_office(alias, lo, credential, circle, place, office_uuid):
    """Nomination is the holder’s own consent; storage couples only the checked ASSIGN to RESEAT."""
    from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
    from src.intevia.services.organism_authority import S015Authority
    from src.intevia.services.organism_role_service import OrganismRoleService

    roles = OrganismRoleService(database_alias=alias, clock=lambda: database_now(alias),
        authority=S015Authority(provider=ProductionApplicationAuthorityProvider(database_alias=alias), database_alias=alias))
    args = dict(credential=credential, organism_uuid=lo.organism_id, circle_uuid=circle.circle_uuid)
    roles.nominate_circle_coordinator(**args, participation_uuid=place.participation_uuid,
                                      assignment_uuid=office_uuid, request_uuid=uuid5(office_uuid, "propose"))
    roles.appoint_circle_coordinator(**args, assignment_uuid=office_uuid, request_uuid=uuid5(office_uuid, "assign"))
    return office_uuid


JUST = timedelta(hours=1)  # How long after an office was taken a page still says "just".


def office_holders(alias, circle, at):
    # Who holds this Circle's Coordinator office, with the names that the Circle's own page shows, and since when.
    with connections[alias].cursor() as cursor:
        cursor.execute("""SELECT h.person, r.display_name, (SELECT max(e.recorded_at)
                FROM public.core_contextualroleassignmentstateevent e
                JOIN public.core_contextualroleassignment a ON a.id=e.assignment_id AND a.circle_id=%s
                JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id AND d.code='COORDINATOR'
                JOIN public.core_organismmembership m ON m.id=a.membership_id AND m.identity_id=h.person
                WHERE e.action='ASSIGN' AND e.recorded_at<=%s)
            FROM public.circle_holders(%s,%s,%s) h
            LEFT JOIN public.core_identityresolution r ON r.identity_id=h.person AND NOT EXISTS (
                SELECT FROM public.core_identityresolutionsevered z WHERE z.identity_id=h.person)
            ORDER BY h.person""", [circle.pk, at, circle.pk, at, at])
        return [(person, (name or "").strip() or "A member", since) for person, name, since in cursor.fetchall()]


def taken_words(holders, at, *, named=True):
    # For the one who comes second. A name only for whom the Circle's page names it, and "just" only within the hour.
    if not holders or not named:
        said = "This office is no longer empty."
    else:
        names, one = " and ".join(name for _, name, _ in holders), len(holders) == 1
        if all(since and at - since < JUST for _, _, since in holders):
            said = f"{names} {'has' if one else 'have'} just taken this office."
        else:
            said = f"{names} {'is a Circle Coordinator' if one else 'are Circle Coordinators'} here now."
    return said + " Nothing you asked for was recorded."


def recover_circle(*, credential, organism_uuid, circle_uuid, request_uuid, alias="default"):
    """An eligible participant volunteers, or an LO Coordinator joins and takes the vacant office."""
    from src.intevia.services.organism_command_support import _canonical_uuid

    key = _canonical_uuid(request_uuid, "request_uuid")
    assignment_uuid = uuid5(key, "recover-circle-coordinator")
    with command_context(alias, credential, organism_uuid, require_member=True) as (lo, actor, at):
        circle = target_circle(alias, lo, circle_uuid)
        member = models.OrganismMembership.objects.using(alias).filter(living_organism=lo, identity=actor, state="ACTIVE").first()
        # One with a task (_SPECIAL_JOIN) has the Organisation Coordinator's way alone: no volunteer, and no dormancy.
        task = circle.kind in _SPECIAL_JOIN
        if member is None or not (task or circle.kind == "GENERIC") or (lo.platform_root and not qualified_root(alias,lo,at)):
            unavailable()
        existing = models.ContextualRoleAssignment.objects.using(alias).filter(assignment_uuid=assignment_uuid).first()
        if existing:
            if (existing.circle_id == circle.pk and existing.membership_id == member.pk
                    and models.ContextualRoleAssignmentStateEvent.objects.using(alias).filter(
                    assignment=existing, action="ASSIGN", event_uuid=uuid5(assignment_uuid, "assign"),
                    evidence_reference__regex=r"^cw1:" if task else r"\|(CB1|RC1)$").exists()):
                return assignment_uuid
            unavailable()
        with connections[alias].cursor() as cursor:
            cursor.execute("""SELECT public.circle_lo_office(%s,%s,%s,%s),public.circle_vacant(%s,NULL,%s,%s),
                              public.circle_direct_volunteer(%s,%s,%s)""",
                           [lo.pk,actor.pk,at,at,circle.pk,at,at,lo.pk,at,at])
            authority, vacant, direct = cursor.fetchone()
            cursor.execute("""SELECT p.id FROM public.core_circleparticipation p WHERE p.circle_id=%s AND p.membership_id=%s
                            AND public.circle_office_place(%s,%s,'place:'||p.participation_uuid,%s,%s)""",
                           [circle.pk,member.pk,circle.pk,member.pk,at,at])
            current = cursor.fetchone()
        if not (current and not task) and not authority:
            unavailable()
        if _chair_reserved(alias, circle, at):
            raise CircleAccessRefused(_reserved_recovery_message(alias, circle, at))
        if not vacant:
            episode = _vacancy_at(alias, circle, at)
            if episode is None or episode[1] != "EXPIRED":
                if authority and circle.state == "ACTIVE":
                    with connections[alias].cursor() as cursor:
                        cursor.execute("""SELECT EXISTS(SELECT FROM public.circle_holders(%s,%s,%s)) AND
                            EXISTS(SELECT FROM public.core_circlestateevent
                            WHERE circle_id=%s AND action='RESEAT' AND effective_at<=%s AND recorded_at<=%s)""",
                            [circle.pk, at, at, circle.pk, at, at])
                        occupied, = cursor.fetchone()
                    if occupied:
                        raise CircleAccessRefused("This request did not fill the Circle office. The Circle already has a Coordinator. "
                                                  "The existing appointment stands. Check the Circle’s current office record. "
                                                  "The Organisation Coordinator handling this request can check the result.")
                # Whoever reaches this line holds the organisation's office or a place here, and may read who sits.
                holders = office_holders(alias, circle, at)
                if holders:
                    raise CircleAccessRefused(taken_words(holders, at))
                unavailable()
            if not authority:
                raise CircleAccessRefused(_expired_recovery_message(episode, _has_lo_coordinator(alias, lo, at)))
            with connections[alias].cursor() as cursor:
                cursor.execute("SELECT public.circle_reseatable(%s,NULL,%s,%s)", [circle.pk, at, at])
                if not cursor.fetchone()[0]:
                    unavailable()
        if not direct and not authority:
            raise CircleAccessRefused("This volunteer appointment needs a governed vote.")
        # Nobody answers their own request to join. It is taken back before the place is made, while that is still theirs
        # to do: the engine refuses it to somebody who sits.
        _close_waiting(alias, member, actor, lambda request: taking_answer(assignment_uuid, request.request_uuid),
                       "when its applicant took the Circle's office", circle=circle)
        if current:
            place = models.CircleParticipation.objects.using(alias).get(pk=current[0])
        else:
            office = models.ContextualRoleAssignment.objects.using(alias).get(assignment_uuid=authority)
            place = models.CircleParticipation.objects.using(alias).create(
                circle=circle, membership=member, recovery_office=office, seat_id=str(member.membership_uuid),
                seat_rule_uuid=lo.founding_authority_basis.basis_uuid, actor_state="LIVING_ORGANISM",
                actor_capacity="STANDING", entry_mode="TRANSPORT", enterer_identity=actor,
                composing_rule_state="NA_TRANSPORT", composer_state="NA_TRANSPORT",
                occurred_at=at,effective_at=at,received_at=at)
        return _take_circle_office(alias, lo, credential, circle, place, assignment_uuid)


def operating_status(*, credential, organism_uuid, circle_uuid, alias="default"):
    """Keep the existing state-only contract for callers."""
    return operating_status_detail(credential=credential, organism_uuid=organism_uuid,
                                   circle_uuid=circle_uuid, alias=alias)["state"]


def operating_status_detail(*, credential, organism_uuid, circle_uuid, alias="default", participants_only=False):
    """Read status for a participant or effective parent Coordinator.

    Member screens restrict this read to a Circle place at the status cut.
    """
    with command_context(alias, credential, organism_uuid, require_member=True) as (lo, actor, at):
        circle = target_circle(alias, lo, circle_uuid)
        if circle.kind != "GENERIC" or (lo.platform_root and not qualified_root(alias,lo,at)):
            unavailable()
        with connections[alias].cursor() as cur:
            cur.execute("""SELECT (%s AND public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL) OR EXISTS(
                SELECT FROM public.core_organismmembership m WHERE m.living_organism_id=%s AND m.identity_id=%s
                AND public.circle_place_at(%s,m.id,%s,%s)), EXISTS(SELECT FROM public.circle_holders(%s,%s,%s)),
                public.circle_vacant(%s,NULL,%s,%s)""",
                [not participants_only, lo.pk, actor.pk, at, at,
                 lo.pk, actor.pk, circle.pk, at, at,
                 circle.pk, at, at, circle.pk, at, at])
            allowed, held, vacancy = cur.fetchone()
        if not allowed:
            unavailable()
        episode = _vacancy_at(alias, circle, at)
        if episode and episode[1] == "EXPIRED":
            message = _expired_capacity_message(episode[2], _chair_reserved(alias, circle, at),
                                                _has_lo_coordinator(alias, lo, at), claim=False)
            return {"state": "DORMANT", "deadline": episode[2], "message": message}
        state = circle.state
        if state == "ACTIVE" and not held:
            state = "WITHOUT_COORDINATOR" if vacancy else "COORDINATOR_STANDING_UNCONFIRMED"
        return {"state": state, "deadline": episode[2] if episode else None, "message": None}


_SPECIAL_JOIN = ("APPLICATION", "FINANCE", "OPERATIONS")
JOIN_MINIMUM = 180
JOIN_MAXIMUM = 999


def join_reason_text(message):
    # Count, compare and store the textarea's single line break representation.
    return message.replace("\r\n", "\n").strip()


def join_reason_length(message):
    return len(join_reason_text(message or ""))


@contextmanager
def _join_context(alias, credential, owner, circle, request, *membership):
    from uuid import UUID

    keys = (owner, circle, request, *membership)
    try:
        # Preserve ordinary UUID strings. Reject malformed identifiers before lookup.
        for value in keys:
            if type(value) is not UUID:
                if type(value) is not str:
                    _circle_unavailable()
                if str(UUID(value)) != value.lower():
                    _circle_unavailable()
    except ValueError:
        _circle_unavailable()
    special = False
    try:
        with command_context(alias, credential, owner) as context:
            lo, _, _ = context
            special = models.Circle.objects.using(alias).filter(
                parent_organism=lo, circle_uuid=circle, kind__in=_SPECIAL_JOIN,
            ).exists()
            if special:
                try:
                    for value in keys:
                        _canonical_uuid(value, "join key")
                except (TypeError, ValueError):
                    _circle_unavailable()
            yield context
    except CircleAccessRefused as error:
        if special and not getattr(error, "code", None) and str(error) == _UNAVAILABLE:
            _circle_unavailable(error)
        raise
    except IntegrityError as error:
        cause = error.__cause__
        if (special and getattr(cause, "sqlstate", None) == "23514"
                and getattr(getattr(cause, "diag", None), "message_primary", None)
                in {"U4J_REQUEST", "U4J_ANSWER"}):
            _circle_unavailable(error)
        raise


def _join_receipt(alias, request, person, at, *, office=False):
    with connections[alias].cursor() as cur:
        if office:
            cur.execute("SELECT public.u4j_office(%s,%s,%s,%s) IS NOT NULL",
                        [request.circle_id, person.pk, at, at])
        else:
            cur.execute("""SELECT public.c1b_period_at(%s,%s,%s)=public.c1b_period_at(%s,%s,%s)
                              AND public.s015_fold_effective_state('core_organismmembership',%s,%s,%s)='ACTIVE'
                              AND public.s015_fold_effective_state('core_livingorganism',%s,%s,%s)='ACTIVE'
                              AND EXISTS (SELECT FROM public.core_livingorganism org WHERE org.id=%s
                                  AND (NOT org.platform_root OR public.r_circle_root_qualified(org.id,%s,%s)))""",
                        [request.membership_id, request.effective_at, request.recorded_at,
                         request.membership_id, at, at, request.membership_id, at, at,
                         request.circle.parent_organism_id, at, at,
                         request.circle.parent_organism_id, at, at])
        if cur.fetchone() != (True,):
            unavailable()


def request_place(
    *,
    credential,
    organism_uuid,
    circle_uuid,
    membership_uuid,
    request_uuid,
    consent,
    alias="default",
    join_message=None,
):
    if join_message is not None and (
        type(join_message) is not str or not join_message or "\x00" in join_message
    ):
        unavailable()
    if join_message is not None:
        join_message = join_reason_text(join_message)
    consent = _canonical_key(consent, "consent", 255)
    with _join_context(alias, credential, organism_uuid, circle_uuid, request_uuid, membership_uuid) as (lo, actor, at):
        member = (
            models.OrganismMembership.objects.using(alias)
            .filter(living_organism=lo, identity=actor, membership_uuid=membership_uuid)
            .first()
        )
        if not member:
            unavailable()
        circle = target_circle(alias, lo, circle_uuid)
        prior = (
            models.CircleJoinRequest.objects.using(alias)
            .filter(request_uuid=request_uuid)
            .first()
        )
        if prior:
            if (
                prior.circle_id,
                prior.membership_id,
                prior.consent_reference,
                prior.initiated_by,
                prior.join_message,
            ) == (circle.pk, member.pk, consent, "CIRCLE_MEMBER", join_message):
                if circle.kind in _SPECIAL_JOIN and prior.join_message is not None:
                    _join_receipt(alias, prior, actor, at)
                return prior
            unavailable()
        with connections[alias].cursor() as cur:
            cur.execute(
                "SELECT public.circle_eligible(%s,%s,%s,%s)",
                [circle.pk, member.pk, at, at],
            )
            if not cur.fetchone()[0] or circle.kind == "GOVERNANCE":
                if circle.kind in _SPECIAL_JOIN:
                    _circle_unavailable()
                raise CircleAccessRefused(
                    "This membership cannot request an ordinary place here. Check eligibility or the Board seat route."
                )
            cur.execute("SELECT EXISTS (SELECT FROM public.cmt_mandates WHERE circle_id = %s)", [circle.pk])
            mandated, = cur.fetchone()
            special = circle.kind in _SPECIAL_JOIN
            ordinary = special or (circle.kind == "GENERIC" and not mandated)
            if ordinary:
                if not JOIN_MINIMUM <= join_reason_length(join_message) <= JOIN_MAXIMUM:
                    unavailable()
            elif join_message is not None:
                unavailable()
            if special:
                if consent != "circle-application:" + str(request_uuid):
                    unavailable()
                cur.execute("""SELECT public.u4j_member(%s,%s,%s,
                                   public.c1b_period_at(%s,%s,%s),%s,%s)""",
                            [circle.pk, member.pk, request_uuid, member.pk, at, at, at, at])
                if cur.fetchone() != (True,):
                    unavailable()
        return models.CircleJoinRequest.objects.using(alias).create(
            request_uuid=request_uuid,
            circle=circle,
            membership=member,
            initiated_by="CIRCLE_MEMBER",
            consent_reference=consent,
            join_message=join_message,
            enterer_identity=actor,
            seat_rule_uuid=lo.founding_authority_basis.basis_uuid,
            seat_id=str(member.membership_uuid),
            occurred_at=at,
            effective_at=at,
            received_at=at,
        )


def admit(*, credential, organism_uuid, circle_uuid, request_uuid, alias="default"):
    with _join_context(alias, credential, organism_uuid, circle_uuid, request_uuid) as (lo, actor, at):
        req = (
            models.CircleJoinRequest.objects.using(alias)
            .select_related("circle", "membership__identity")
            .filter(
                circle__parent_organism=lo,
                circle__circle_uuid=circle_uuid,
                request_uuid=request_uuid,
                initiated_by="CIRCLE_MEMBER",
            )
            .first()
        )
        if not req:
            unavailable()
        if req.circle.kind == "GENERIC" or (req.circle.kind in _SPECIAL_JOIN and req.join_message is not None):
            return _application_answer(alias, req, actor, "ACCEPT", at)
        # Earlier instrument decisions remain replayable by their own decider only.
        prior = models.CircleAdmissionDecision.objects.using(alias).filter(
            request=req, route="ORDINARY", constitutional_route="INSTRUMENT",
            deciding_identity=actor, outcome="ACCEPT").first()
        if prior is None:
            unavailable()
        return models.CircleParticipation.objects.using(alias).get(decision=prior)


def answer_application(*, credential, organism_uuid, circle_uuid, request_uuid, outcome, alias="default"):
    """Append one answer to an application. ACCEPT also creates the person's place."""
    if outcome not in {"ACCEPT", "DECLINE", "WITHDRAWN"}:
        raise CircleAccessRefused("Choose an application outcome.")
    with _join_context(alias, credential, organism_uuid, circle_uuid, request_uuid) as (lo, actor, at):
        request = models.CircleJoinRequest.objects.using(alias).select_related("circle", "membership__identity").filter(
            circle__parent_organism=lo, circle__kind__in=("GENERIC", *_SPECIAL_JOIN), circle__circle_uuid=circle_uuid,
            request_uuid=request_uuid, initiated_by="CIRCLE_MEMBER").first()
        if request is None or (request.circle.kind in _SPECIAL_JOIN and request.join_message is None):
            unavailable()
        return _application_answer(alias, request, actor, outcome, at)


_log = logging.getLogger(__name__)


def departure_answer(ending, request_uuid):
    # The UUID of the answer that a departure gives to a waiting request. The record says why it closed by this
    # alone: the answer's UUID is made from the membership's own ending event, and from nothing else.
    return uuid5(ending, f"circle-request:{request_uuid}")


def close_departing_requests(alias, member, actor, ending):
    # A person who leaves the organisation takes back every request to join a Circle that still waits, as their
    # Course places are given up. The departure calls this just before the membership ends, while the person is
    # still a member: they withdraw, in their own name, and no new right is used. Whatever refuses to
    # close a request, the engine or a rule in the database itself, does not keep them in the organisation: the log
    # says the cause, and the Circle's Coordinator reads that the request stands open because the person left.
    _close_waiting(alias, member, actor, lambda request: departure_answer(ending, request.request_uuid),
                   "at a departure, and the person has left")


def taking_answer(office, request_uuid):
    # The UUID of the answer that taking a Circle's office gives to the taker's own waiting request. The record says
    # why it closed by this alone: it is made from the office's assignment, and from nothing else.
    return uuid5(office, f"circle-request:{request_uuid}")


def _close_waiting(alias, member, actor, answer, when, **where):
    waiting = models.CircleJoinRequest.objects.using(alias).select_related("circle", "membership__identity").filter(
        membership=member, initiated_by="CIRCLE_MEMBER", **where).exclude(
        pk__in=models.CircleAdmissionDecision.objects.using(alias).values("request")).order_by("pk")
    for request in waiting:
        try:
            with transaction.atomic(using=alias):
                _application_answer(alias, request, actor, "WITHDRAWN", database_now(alias), decision_uuid=answer(request))
        except Exception as exc:
            _log.warning("A request to join a Circle was not closed %s. It stands open in the record. Request %s. "
                         "Cause: %s", when, request.request_uuid, _cause(exc))


def _cause(exc):
    # What refused, in words that can hold no personal detail: the error's own type, and for the database its code, the
    # rule's name and a message only where it is one of our own codes. A driver's other messages can quote values.
    said = getattr(exc.__cause__, "diag", None)
    if said is None:
        return type(exc).__name__
    code = said.message_primary or ""
    return " ".join(filter(None, (type(exc).__name__, said.sqlstate, said.constraint_name,
                                  code if re.fullmatch(r"[A-Z0-9_]{3,60}", code) else None)))


def _application_answer(alias, req, actor, outcome, at, *, decision_uuid=None):
    prior = models.CircleAdmissionDecision.objects.using(alias).filter(request=req).first()
    if prior:
        if (prior.outcome, prior.deciding_identity_id) != (outcome, actor.pk):
            unavailable()
        if req.circle.kind in _SPECIAL_JOIN:
            _join_receipt(alias, req, actor, at, office=outcome != "WITHDRAWN")
        return models.CircleParticipation.objects.using(alias).get(decision=prior) if outcome == "ACCEPT" else prior
    common = dict(seat_id=req.seat_id, seat_rule_uuid=req.seat_rule_uuid, actor_capacity="STANDING",
                  entry_mode="TRANSPORT", enterer_identity=actor, composing_rule_state="NA_TRANSPORT",
                  composer_state="NA_TRANSPORT", occurred_at=at, effective_at=at, received_at=at)
    if req.circle.kind in _SPECIAL_JOIN:
        with connections[alias].cursor() as cur:
            cur.execute("SELECT public.u4j_answer(%s,%s,%s,%s,%s)", [req.pk, actor.pk, outcome, at, at])
            source, = cur.fetchone()
        if source is None:
            unavailable()
    elif outcome == "WITHDRAWN":
        if actor.pk != req.membership.identity_id:
            unavailable()
        with connections[alias].cursor() as cur:
            cur.execute("SELECT public.circle_office_decision(%s,%s,'WITHDRAW',%s,%s)",
                        [req.request_uuid, req.circle.circle_uuid, actor.pk, actor.pk])
            source, = cur.fetchone()
    else:
        _, source = _office_source(alias, "SELECT public.circle_current_office(%s,%s,%s,%s)",
                                   [req.circle_id, actor.pk, at, at], req.request_uuid, outcome, actor, req.membership.identity)
    if outcome == "WITHDRAWN":
        party = dict(actor_state="PARTY", actor=actor, actor_access_epoch=actor.access_epoch, deciding_party="APPLICANT")
    else:
        party = dict(actor_state="LIVING_ORGANISM", deciding_party="office:CIRCLE_COORDINATOR")
    decision = models.CircleAdmissionDecision.objects.using(alias).create(
        request=req, route="APPLICATION_MODE", constitutional_route="APPLICATION", deciding_identity=actor,
        self_decision=actor.pk == req.membership.identity_id, outcome=outcome, settings_basis="mode:APPLICATION",
        authority_decision_reference=source, **party, **common,
        **({"decision_uuid": decision_uuid} if decision_uuid else {}))
    if outcome != "ACCEPT":
        if outcome == "DECLINE":
            from core.home_notices import tell
            tell("join", decision.pk)
        return decision
    return models.CircleParticipation.objects.using(alias).create(
        circle=req.circle, membership=req.membership, decision=decision, actor_state="LIVING_ORGANISM", **common)


def leave(
    *,
    credential,
    organism_uuid,
    circle_uuid,
    participation_uuid,
    request_uuid,
    confirmed,
    alias="default",
):
    if confirmed is not True:
        raise CircleAccessRefused(
            "Confirm that you want to leave this Circle. Your LO membership continues."
        )
    with command_context(alias, credential, organism_uuid) as (lo, actor, at):
        place = (
            models.CircleParticipation.objects.using(alias)
            .select_related("membership", "circle")
            .filter(
                participation_uuid=participation_uuid,
                circle__parent_organism=lo,
                circle__circle_uuid=circle_uuid,
                membership__identity=actor,
            )
            .first()
        )
        if not place:
            unavailable()
        ended = (
            models.CircleParticipationEnd.objects.using(alias)
            .filter(participation=place)
            .first()
        )
        if ended:
            if (
                ended.composed_from_event_uuid == request_uuid
                and ended.actor_id == actor.pk
            ):
                return ended
            raise CircleAccessRefused(
                "This Circle place has already ended. Check your current places."
            )
        circle = place.circle
        source = "s015d1:" + authority_target_fingerprint(
            {
                "leave": str(participation_uuid),
                "actor": str(actor.identity_id),
                "confirmed": True,
                "request": str(request_uuid),
            }
        )
        settle_vacancy(alias, circle, actor)
        write_event(
            alias,
            circle,
            actor,
            "LEAVE_CIRCLE",
            circle.state,
            source,
            "place:" + str(participation_uuid),
            request_uuid,
            at,
        )
        offices = (
            models.ContextualRoleAssignment.objects.using(alias)
            .select_for_update(of=("self",))
            .select_related("head_state_event")
            .filter(circle=circle, membership=place.membership)
            .order_by("pk")
        )
        for office in offices:
            if office.head_state_event.effective_at > at:
                raise CircleAccessRefused(
                    "A later office change is already recorded. Resolve its timing before leaving."
                )
            if office.head_state_event.resulting_state != "ENDED":
                write_event(
                    alias,
                    office,
                    actor,
                    "END",
                    "ENDED",
                    source,
                    "circle-leave:" + str(request_uuid),
                    uuid5(request_uuid, str(office.assignment_uuid)),
                    at,
                    composed="CIRCLES:G2:SELF_LEAVE",
                )
        ending = models.CircleParticipationEnd.objects.using(alias).create(
            participation=place,
            actor_state="PARTY",
            actor=actor,
            actor_access_epoch=actor.access_epoch,
            actor_capacity="STANDING",
            entry_mode="TRANSPORT",
            enterer_identity=actor,
            composing_rule_state="NA_TRANSPORT",
            composer_state="NA_TRANSPORT",
            composed_from_event_uuid=request_uuid,
            effective_at=at,
            received_at=at,
            occurred_at=at,
        )
        if circle.kind == "GOVERNANCE":
            from src.intevia.services import care_discussion

            care_discussion.after_roster_write(lo.pk, using=alias)
        return ending


_BOARD_MAKEUP_REFUSALS = {
    "CIRCLE_G4_MAKEUP_MISSING": (
        "GOVERNANCE could not be activated. No local Article, Bylaw or Policy in force states the Board’s minimum "
        "number of trustees. The Board remains inactive. State the minimum in the constitution, a Bylaw or a Policy, "
        "with the maximum if one applies. Ask an Organisation Coordinator to arrange adoption and try again."
    ),
    "CIRCLE_G4_MAKEUP_INVALID": (
        "GOVERNANCE could not be activated. The Board makeup provisions do not give a consistent, supported range "
        "of whole trustee numbers. The Board remains inactive. Check the minimum and any maximum in the governing "
        "law. An Organisation Coordinator can put a correction to the body that holds authority."
    ),
    "CIRCLE_G4_MAKEUP_BELOW_FLOOR": (
        "The Board could not be opened. This organisation's own rules allow a Board of fewer than three "
        "people. INTEVIA needs at least three. The Board stays closed. Ask an Organisation Coordinator to "
        "arrange a change to that rule, then try again."
    ),
    "CIRCLE_G4_GOVERNANCE_SEATS": (
        "GOVERNANCE could not be activated. The eligible trustees in distinct constitutional seats do not meet "
        "the Board size stated in the governing law. The Board remains inactive. Check the seated trustees against "
        "that provision and try again. An Organisation Coordinator can help with the seat records."
    ),
}


def activate(*, credential, organism_uuid, circle_uuid, request_uuid, committee_chair_board_member=None,
             restoration_result_uuid=None, alias="default"):
    """Complete the ruled birth using authority bound to its opening and this activation."""
    from src.intevia.services import cq
    from src.intevia.services.organism_command_support import _canonical_uuid

    try:
        request_uuid = _canonical_uuid(request_uuid, "request_uuid")
        circle_uuid = models.Circle._meta.get_field("circle_uuid").to_python(circle_uuid)
        organism_uuid = models.LivingOrganism._meta.get_field("organism_id").to_python(organism_uuid)
        if restoration_result_uuid is not None:
            restoration_result_uuid = _canonical_uuid(restoration_result_uuid, "restoration_result_uuid")
    except (TypeError, ValueError, ValidationError, AttributeError):
        _circle_unavailable()
    with _activation_target(alias, credential, organism_uuid, circle_uuid) as (lo, actor, at, circle, office):
        if circle.kind in {"APPLICATION", "FINANCE", "OPERATIONS"}:
            if committee_chair_board_member is not None or restoration_result_uuid is not None:
                _circle_unavailable()
            return _verified_activation(alias, circle, actor, request_uuid)
        events = models.CircleStateEvent.objects.using(alias)
        if restoration_result_uuid is not None and circle.kind != "GOVERNANCE":
            unavailable()
        choice = committee_chair_board_member
        if choice is not None and (circle.kind != "GOVERNANCE" or type(choice) is not bool):
            raise CircleAccessRefused(
                "The Board was not opened. Answer Yes or No: must the chair of each committee be a trustee? Nothing has changed.")
        with connections[alias].cursor() as cur:
            # The institutional actor and human enterer are separate physical columns.
            cur.execute("""SELECT circle_id,action,resulting_state,enterer_identity_id,evidence_reference FROM public.core_circlestateevent
                           WHERE event_uuid=%s""", [request_uuid])
            prior = cur.fetchone()
        if prior is not None:
            if prior[:4] == (circle.pk, "ACTIVATE", "ACTIVE", actor.pk):
                if prior[4].startswith("restore:") or restoration_result_uuid is not None:
                    if not prior[4].startswith(f"restore:{restoration_result_uuid}|"):
                        unavailable()
                suffix = prior[4].rsplit("|", 1)[-1]
                if choice is None and suffix not in {"cr:Y", "cr:N"}:
                    return request_uuid
                if choice is not None and suffix in ({"cr:Y","cr:BY"} if choice else {"cr:N","cr:BN"}):
                    return request_uuid
            unavailable()
        opening = events.filter(circle=circle, sequence=1).first()
        if opening is None:
            unavailable()
        act = f"ACTIVATE:{opening.event_uuid}:{request_uuid}"
        if circle.kind == "GENERIC":
            with connections[alias].cursor() as cur:
                cur.execute("SELECT public.circle_office_decision(%s,%s,%s,%s,%s)",
                            [office, circle.circle_uuid, act, actor.pk, actor.pk])
                decision, = cur.fetchone()
            ref = f"formation:{opening.event_uuid}|office:{office}"
        elif circle.kind == "GOVERNANCE":
            # The office permits presentation. Birthing supplies the authority.
            with connections[alias].cursor() as cur:
                if restoration_result_uuid is None:
                    cur.execute("SELECT public.cq3_birth_proof(%s,%s,%s,%s)", [circle.pk, actor.pk, at, at])
                    ref, = cur.fetchone()
                else:
                    cur.execute("""WITH proof AS MATERIALIZED (
                        SELECT public.c108_restore_details(%s,%s,%s,%s) AS facts)
                        SELECT facts->>'problem', public.c108_restore_ref(facts) FROM proof""",
                                [circle.pk, restoration_result_uuid, at, at])
                    problem, ref = cur.fetchone()
                    if problem:
                        raise CircleAccessRefused(_BOARD_MAKEUP_REFUSALS.get(problem) or cq.MESSAGES[problem])
                cur.execute("SELECT public.cmt_activation_suffix(%s,%s,%s,%s,%s)", [lo.pk,ref,choice,at,at])
                suffix, = cur.fetchone()
                if ref is not None and suffix is None and choice is not None:
                    raise CircleAccessRefused(
                        "The Board was not opened. Your constitution, a Bylaw or your answer at Birth already says whether the "
                        "chair of each committee must be a trustee, and a different answer was given. Nothing has changed.")
                if ref is not None and suffix:
                    ref += suffix
                cur.execute("SELECT 's015d1:'||public.c2_target(%s::text||':'||%s::text||':'||%s::text)",
                            [circle.circle_uuid, request_uuid, ref])
                decision, = cur.fetchone()
        else:
            unavailable()
        with connections[alias].cursor() as cur:
            cur.execute("SELECT public.circle_activation_problem(%s,%s,%s,%s,%s,%s,%s,%s)",
                        [circle.pk, actor.pk, request_uuid, decision, ref, at, at, at])
            problem, = cur.fetchone()
        if problem is not None:
            reasons = {
                "CMT_ACTIVATION_CHOICE":
                    "The Board was not opened. First say whether the chair of each committee must be a trustee: Yes or No. "
                    "Nothing has changed.",
                "CIRCLE_G4_TIME": "The activation times do not establish the required order.",
                "CIRCLE_G4_FORMATION": "This Circle needs its governed formation and recorded purpose.",
                "CIRCLE_G4_LATER_EVENT": "A later change is already scheduled on this Circle.",
                "CIRCLE_G4_STATE": "Activation requires a dormant or eligible Circle.",
                "CIRCLE_G4_AUTHORITY": "Activation needs the authority for this Circle’s birth.",
                "CIRCLE_G4_PLACE": "Activation needs a current member place in this Circle.",
                "CIRCLE_G4_COVERAGE": "Appoint a qualified Coordinator in this Circle before activating it.",
                **_BOARD_MAKEUP_REFUSALS,
                "CIRCLE_G4_OPERATIVE_VOTING":
                    "The Board was not opened, because voting is off. Switch voting on from the Board's page, "
                    "then open the Board. Nothing has changed.",
                "CIRCLE_G4_GOVERNANCE_AUTHORITY": "GOVERNANCE needs its Birthing choice or whole-membership decision and operative voting.",
            }
            raise CircleAccessRefused(reasons.get(problem) or cq.MESSAGES[problem])
        try:
            event = write_event(alias, circle, actor, "ACTIVATE", "ACTIVE", decision, ref, request_uuid, at)
        except IntegrityError as error:
            diagnostic = getattr(error.__cause__, "diag", None)
            code = getattr(diagnostic, "message_primary", None)
            if restoration_result_uuid is not None and code in {
                "CQ_RESTORE_TENURE", "CQ_RESTORE_OFF", "CQ_RESTORE_ROSTER", "CMT_ACTIVATION_CHOICE", "CIRCLE_G4_AUTHORITY"
            }:
                message = cq.MESSAGES.get(code) or "The evidence for this restoration changed. Check the deciding body, its provision and the presenting office."
                raise CircleAccessRefused(message) from error
            if code in _BOARD_MAKEUP_REFUSALS:
                raise CircleAccessRefused(_BOARD_MAKEUP_REFUSALS[code]) from error
            raise
        _open_circle_discussion(credential, lo, circle, request_uuid)
        return event


_CIRCLE_DISCUSSION_REFUSAL = (
    "The Circle was not activated. Its discussion could not be opened with it. Nothing was "
    "recorded. Check that you hold a current place in this Circle and that your membership is "
    "active, then try again. Your Organisation Coordinator can help with the Circle's records."
)
_BOARD_DISCUSSION_REFUSAL = (
    "The Board was not opened. Its discussion could not be opened with it. Nothing was "
    "recorded, and the Board remains inactive. Check that you are still an Organisation "
    "Coordinator here and that your membership is active, then open the Board again. You do "
    "not need a seat on the Board to open it. Another Organisation Coordinator can open it too."
)


def _open_circle_discussion(credential, lo, circle, activation_uuid):
    # A Circle's discussion opens in the act that activates it: the Board's since HG capture CX
    # (23 Nov 2026), every other Circle's since capture TE3 (22 Dec 2026). It runs inside the
    # activation's transaction, after the ACTIVATE event is written, through discussion.ensure_board.
    # The person activating is an ACTIVE member with a current place in the Circle, which is what the
    # discussion's PROVISION act requires, so the act is recorded under its existing rule with that person
    # as its actor and a key derived from the activation's own. For a Board alone, an Organisation
    # Coordinator with no place on it may do it in this very transaction, and the act then says that they
    # opened it by that office (route BOARD_OPENING, migration 0303). A replayed activation
    # returns before this step; a Circle that already has its discussion gets it back and nothing is
    # recorded. A refusal raises CircleAccessRefused, which rolls the activation back.
    # The discussion service reads and writes on the default database connection only.
    from src.intevia.services import discussion

    try:
        discussion.ensure_board(credential=credential, organism_uuid=lo.organism_id,
                                circle_uuid=circle.circle_uuid,
                                request_uuid=uuid5(activation_uuid, "board"))
    except (discussion.DiscussionRefused, discussion.DiscussionUnavailable) as error:
        import logging

        logging.getLogger(__name__).warning(
            "Circle not activated. Its discussion could not be opened with it. %s", type(error).__name__)
        raise CircleAccessRefused(
            _BOARD_DISCUSSION_REFUSAL if circle.kind == "GOVERNANCE" else _CIRCLE_DISCUSSION_REFUSAL) from error
