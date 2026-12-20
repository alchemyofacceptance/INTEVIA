"""Qualify a Course offer and schedule it with its appointment and shared reading list."""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from core import models
from django.core.exceptions import ObjectDoesNotExist
from django.core.signing import Signer
from django.db import Error, connection, transaction
from django.db.models import Q
from django.utils.crypto import constant_time_compare
from src.intevia.services import education_authority as allocation
from .education_delivery_mode import choice
from .education_grant import delivery as delivery_grant
from src.intevia.services import education_release_reads as seals
from src.intevia.services import library_document_reads as library
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import (
    CourseRefused,
    active,
    head,
    lock_scope,
    people,
    require,
    standing,
)
from src.intevia.services.education_curriculum_commands import _digest
from src.intevia.services.education_sessions import normal_uuid

_log = logging.getLogger(__name__)
_STALE = "The Course changed. Check the new Release and try again."
_MEMBER = "Choose a current member of this organisation."
_CONFIRM = "Check the schedule and confirm it again."
_LED = "EDUCATOR_LED"


@dataclass(frozen=True)
class Schedule:
    course: UUID
    delivery_mode: str
    release_policy: str
    educator: UUID | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    cohort_ref: str | None = None


@dataclass(frozen=True)
class Offer:
    plan: Schedule
    release: UUID
    number: int
    collection: UUID
    editions: tuple
    confirmation: str
    places: allocation.Places


@dataclass(frozen=True)
class Scheduled:
    delivery: UUID
    release: UUID
    occurred_at: datetime


class SchedulingUnavailable(Exception):
    pass


def _instant(value):
    if value is None:
        return None
    require(
        type(value) is datetime and value.utcoffset() is not None, "Give a date and time with a time zone."
    )
    return value.astimezone(UTC)


def _plan(plan):
    require(type(plan) is Schedule)
    mode, policy = plan.delivery_mode, plan.release_policy
    require(type(mode) is str and mode in (_LED, "SELF_DELIVERED"), "Choose a delivery type.")
    require(type(policy) is str and policy in ("CURRENT_APPROVED", "PINNED"), "Choose a Release policy.")
    if mode == _LED:
        require(policy == "PINNED", "Keep this class on its scheduled Release.")
        require(type(plan.educator) is UUID, _MEMBER)
    else:
        require(plan.educator is None, "A self-delivered course has no Educator. Check the delivery type.")
    start, end = _instant(plan.starts_at), _instant(plan.ends_at)
    require(not start or not end or start < end, "Choose an end after the start.")
    label = plan.cohort_ref
    require(
        label is None or (type(label) is str and label.strip() and "\x00" not in label),
        "Check the cohort label.",
    )
    return replace(plan, starts_at=start, ends_at=end)


def qualify_schedule(scope, course):
    lo, actor, circle = lock_scope(scope)
    models.Circle.objects.select_for_update().get(pk=circle.pk)
    anchor = models.Curriculum.objects.select_for_update(of=("self",)).filter(
        organisation=lo, versions__additions__course__course_id=course).first()
    require(anchor)
    place = (
        models.CoursePlacement.objects.select_for_update(of=("self",))
        .select_related("introduced_in__curriculum")
        .get(course__course_id=course, introduced_in__curriculum__organisation=lo)
    )
    models.Course.objects.select_for_update().get(pk=place.course_id)
    return lo, actor, circle, place


def _authority(lo, actor, circle, place, at):
    member = standing("default", lo, actor, at)
    require(active("default", "core_circle", circle, at))
    grant = delivery_grant(lo, circle, at)
    grant.matches(place.introduced_in.curriculum)
    current = head(place.introduced_in.curriculum)
    require(
        current
        and current.owner_id == circle.pk
        and seals._committed(models.CurriculumVersion.objects).filter(pk=current.pk).exists()
    )
    require(seals._committed(current.entries.all()).filter(placement=place).exists())
    require(not models.CourseRemoval.objects.filter(placement=place).exists())
    participation = people("default", lo, circle, at, actor)
    require(participation)
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.edu_clear_office(%s,%s,%s)", [place.pk, actor.pk, at])
        require(
            cursor.fetchone()[0] == circle.circle_uuid,
            "Only the owning Circle’s Coordinator can schedule this Course. Ask them to schedule it.",
        )
    return (
        f"circle:{circle.circle_uuid}:CIRCLE_COORDINATOR:place:{participation}:"
        f"member:{member.pk}:epoch:{actor.access_epoch}:curriculum:{current.lineage_reference}"
        f":grant:{grant.reference}:{grant.tier}"
    )


def _member(lo, educator, at):
    if educator is None:
        return None
    person = models.Identity.objects.filter(
        identity_id=educator,
        access_state=models.Identity.AccessState.ACTIVE,
        credential__is_active=True,
        organism_memberships__living_organism=lo,
    ).first()
    require(person, _MEMBER)
    try:
        return standing("default", lo, person, at)
    except CourseRefused:
        raise CourseRefused(_MEMBER) from None


def resolve_release(place):
    # Choose first, then check commitment. Never step back past a pending seal.
    row = models.CourseRelease.objects.select_for_update().filter(placement=place).order_by("-number").first()
    require(row, "Release the Course before scheduling it.")
    require(seals._committed(models.CourseRelease.objects).filter(pk=row.pk).exists(), _STALE)
    detail, pin = row.definition.detail, row.retention
    require(row.size > 0 and row.definition.course_id == place.course_id and detail.placement_id == place.pk)
    require(
        pin.kind == "RETAIN"
        and pin.version_id == row.definition_id
        and pin.detail_fingerprint == detail.payload_fingerprint
        and detail.grammar == "simple Markdown 1"
        and detail.evaluation_purpose == "Feedback"
    )
    source = (
        seals._committed(models.CourseCollectionRevision.objects)
        .select_for_update()
        .get(pk=row.collection_id, placement=place)
    )
    items = seals._ordered(
        row,
        row.items.select_related("session", "retention", "version__body").prefetch_related(
            "version__credits"
        ),
    )
    included = {item.session_id for item in items}
    require(len(included) == row.size)
    seals._bundle(row, (row.definition_id, source.reference, tuple(item.version.reference for item in items)))
    for item in items:
        seals._session(item, place)
    seals._readings(source, included)
    return row, source


# Reuse the Library's exact audience and publication predicates at the command's Clock cut.
# No title or body is fetched. Scope is limited to the host and visitor-readable root.
_EDITIONS = (
    """
    WITH scope AS (
        SELECT home.id AS owner, home.platform_root AS root,
               CASE WHEN home.platform_root THEN NULL ELSE %s::bigint END AS reader,
               %s::timestamptz AS moment, src.document_id AS wanted, NULL::integer AS number
          FROM public.core_coursecollectionitem src
          JOIN public.core_librarydocument doc ON doc.document_key=src.document_id
          JOIN public.core_livingorganism home ON home.id=doc.organisation_id
         WHERE src.revision_id=%s AND (home.id=%s OR home.platform_root)
    )
"""
    + library._AUDIENCE
    + """
    SELECT DISTINCT ON (h.resource_id) h.document_key, t.id,
           public.lib_document_publication_number(t.version_id)
"""
    + library._PUBLICATIONS
    + """
    ORDER BY h.resource_id, v.version_number DESC, t.id DESC
"""
)


def _editions(source, lo, actor, at):
    entries = tuple(source.items.order_by("position"))
    if not entries:
        return ()
    resources = models.LibraryResource.objects.filter(
        Q(document__organisation=lo) | Q(document__organisation__platform_root=True),
        document__document_key__in=[entry.document_id for entry in entries],
    )
    list(resources.order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True))
    with connection.cursor() as cursor:
        cursor.execute(_EDITIONS, [actor.pk, at, source.pk, lo.pk])
        selected = cursor.fetchall()
    committed = set(
        seals._committed(models.LibraryResourceTransition.objects)
        .filter(pk__in=[pk for _, pk, _ in selected])
        .values_list("pk", flat=True)
    )
    numbers = {key: number for key, pk, number in selected if pk in committed}
    result = []
    for entry in entries:
        number = numbers.get(entry.document_id)
        require(number and number > 0, f"Reading {entry.position} is unavailable. Check this item.")
        result.append((entry.document_id, number))
    return tuple(result)


def _offer(plan, lo, actor, authority, member, release, source, editions, places):
    proof = _digest(
        [
            "schedule-course-v1",
            lo.organism_id,
            actor.identity_id,
            authority,
            vars(plan),
            member.pk if member else None,
            release.reference,
            release.fingerprint,
            source.reference,
            source.fingerprint,
            editions,
            vars(places),
        ]
    )
    token = Signer(salt="intevia.education.schedule.v1").sign(proof)
    return Offer(plan, release.reference, release.number, source.reference, editions, token, places)


def _fingerprint(lo, actor, circle, offer, request):
    return _digest(
        [
            "schedule-course-v1",
            lo.organism_id,
            circle.circle_uuid,
            actor.identity_id,
            request,
            vars(offer.plan),
            offer.release,
            offer.number,
            offer.collection,
            offer.editions,
            offer.confirmation,
        ]
    )


def _appoint_educator(delivery, member, facts):
    return models.DeliveryEducator.objects.create(
        delivery=delivery, educator_id=member.identity_id, membership=member, **facts
    )


def _copy_collection(delivery, source, editions, facts):
    root = models.DeliveryReading.objects.create(
        delivery=delivery, source_revision=source, personal=False, size=source.size, **facts
    )
    entries = seals._ordered(source, source.items.all())
    require(tuple(entry.document_id for entry in entries) == tuple(key for key, _ in editions), _STALE)
    models.DeliveryReadingItem.objects.bulk_create(
        [
            models.DeliveryReadingItem(
                revision=root,
                position=entry.position,
                document_id=entry.document_id,
                publication_number=number,
                level=entry.level,
                session_id=entry.session_id,
                declarations=entry.declarations,
            )
            for entry, (_, number) in zip(entries, editions, strict=True)
        ]
    )


def _receipt(delivery):
    return Scheduled(delivery.pk, delivery.starting_release.reference, delivery.occurred_at)


def _matches(offer, fresh):
    require(
        offer.release == fresh.release
        and offer.number == fresh.number
        and offer.collection == fresh.collection
        and offer.editions == fresh.editions
        and offer.places == fresh.places
        and constant_time_compare(offer.confirmation, fresh.confirmation),
        _STALE,
    )


@transaction.atomic
def _schedule(scope, plan, offer=None, request=None, confirmed=False, csrf_checked=False):
    require(type(plan) is Schedule and type(plan.course) is UUID)
    lo, actor, circle, place = qualify_schedule(scope, plan.course)
    at = database_now()
    authority = _authority(lo, actor, circle, place, at)
    plan = _plan(plan)
    if offer is not None:
        require(confirmed is True and csrf_checked is True, _CONFIRM)
        request = normal_uuid(request, CourseRefused)
        require(
            type(offer.confirmation) is str
            and type(offer.number) is int
            and type(offer.release) is UUID
            and type(offer.collection) is UUID
            and type(offer.editions) is tuple
            and all(
                type(pair) is tuple and len(pair) == 2 and type(pair[0]) is UUID and type(pair[1]) is int
                for pair in offer.editions
            ),
            _CONFIRM,
        )
        digest = _fingerprint(lo, actor, circle, replace(offer, plan=plan), request)
        existing = models.ScheduledCourse.objects.filter(actor=actor, request=request).first()
        if existing:
            require(existing.fingerprint == digest, "This request was used for a different schedule.")
            require(seals._committed(models.ScheduledCourse.objects).filter(pk=existing.pk).exists())
            # A later order or addition must not invalidate the receipt.
            require(existing.authority.partition(":curriculum:")[0] == authority.partition(":curriculum:")[0]
                    and existing.authority.rpartition(":grant:")[2] == authority.rpartition(":grant:")[2], _STALE)
            require(_authority(lo, actor, circle, place, database_now()) == authority, _STALE)
            return _receipt(existing)

    release, source = resolve_release(place)
    if offer is not None:
        require(offer.release == release.reference, _STALE)
    detail = release.definition.detail
    require(plan.delivery_mode == detail.delivery_mode,
            "Use the delivery type on the released Course. To change it, release a new version.")
    named = detail.educator.identity_id if detail.educator_id else None
    require(plan.educator == named,
            _STALE if offer is not None else "Choose the Educator named on the released Course.")
    choice(lo, circle, plan.delivery_mode, plan.educator, at, release=True)
    member = _member(lo, plan.educator, at)
    editions = _editions(source, lo, actor, at) if member else ()
    places = allocation.project_locked(lo, actor, circle, place.introduced_in.curriculum,
                                       plan.course, plan.delivery_mode, at)
    fresh = _offer(plan, lo, actor, authority, member, release, source, editions, places)
    if offer is None:
        require(_authority(lo, actor, circle, place, database_now()) == authority)
        return fresh

    _matches(offer, fresh)
    require(not places.refusal, places.refusal)
    facts = {
        "actor": actor,
        "enterer": actor,
        "composer": None,
        "authority": authority,
        "occurred_at": at,
        "request": request,
        "fingerprint": digest,
    }
    delivery = models.ScheduledCourse.objects.create(
        **facts,
        starting_release=release,
        delivery_mode=plan.delivery_mode,
        release_policy=plan.release_policy,
        release_setting="ALL_AT_ENROLMENT",
        audience="ORGANISATION_MEMBERS",
        evaluation_purpose=release.definition.detail.evaluation_purpose,
        starts_at=plan.starts_at,
        ends_at=plan.ends_at,
        cohort_ref=plan.cohort_ref,
    )
    # Same ScheduledCourse row lock as sc_z_guard and the future first dating.
    models.ScheduledCourse.objects.select_for_update().get(pk=delivery.pk)
    if member:
        _appoint_educator(delivery, member, facts)
        _copy_collection(delivery, source, editions, facts)

    require(_authority(lo, actor, circle, place, database_now()) == authority)
    require(_member(lo, plan.educator, at) == member, _MEMBER)
    latest = models.CourseRelease.objects.filter(placement=place).order_by("-number").first()
    require(latest == release, _STALE)
    if member:
        require(_editions(source, lo, actor, at) == editions, _STALE)
    return _receipt(delivery)


def _run(operation, **arguments):
    correlation = uuid4()
    try:
        return _schedule(**arguments)
    except CourseRefused as exc:
        _log.warning("%s refused [%s] %s", operation, correlation, str(exc) or "authority unavailable")
        raise
    except (ObjectDoesNotExist, ValueError, OverflowError, TypeError) as exc:
        _log.warning("%s refused [%s] %s", operation, correlation, type(exc).__name__, exc_info=True)
        raise CourseRefused("Course unavailable.") from None
    except Error as exc:
        _log.error("%s failed [%s] %s", operation, correlation, type(exc).__name__, exc_info=True)
        raise SchedulingUnavailable("Could not check this schedule. Please try again.") from None


def prepare_schedule(*, scope, plan):
    return _run("prepare_schedule", scope=scope, plan=plan)


def schedule_course(*, scope, offer, request, confirmed, csrf_checked):
    return _run(
        "schedule_course",
        scope=scope,
        plan=offer.plan if type(offer) is Offer else None,
        offer=offer,
        request=request,
        confirmed=confirmed,
        csrf_checked=csrf_checked,
    )


@dataclass(frozen=True)
class TeachingReading:
    document: UUID
    level: str
    publication_number: int | None = None


@dataclass(frozen=True)
class ZoneChoice:
    reference: UUID
    zone: str
    occurred_at: datetime
    warning: str


@dataclass(frozen=True)
class ListChange:
    reference: UUID
    predecessor: UUID
    size: int
    occurred_at: datetime
    warning: str


@dataclass(frozen=True)
class _ClassAct:
    host: models.LivingOrganism
    actor: models.Identity
    appointment: models.DeliveryEducator
    delivery: models.ScheduledCourse
    release: models.CourseRelease
    at: datetime
    request: UUID

    def fields(self, fingerprint):
        return {
            "actor": self.actor,
            "enterer": self.actor,
            "composer": None,
            "authority": (
                f"educator:{self.appointment.pk}:membership:{self.appointment.membership_id}:"
                f"epoch:{self.actor.access_epoch}"
            ),
            "request": self.request,
            "fingerprint": fingerprint,
            "occurred_at": self.at,
        }


def _check_class(act, circle, place, operation):
    member = standing("default", act.host, act.actor, act.at)
    current = head(place.introduced_in.curriculum)
    require(current and current.owner_id == circle.pk and active("default", "core_circle", circle, act.at))
    require(seals._committed(models.CurriculumVersion.objects).filter(pk=current.pk).exists())
    require(seals._committed(current.entries.all()).filter(placement=place).exists())
    require(not models.CourseRemoval.objects.filter(placement=place).exists())
    require(act.appointment.educator_id == act.actor.pk, f"Only the appointed Educator can {operation}.")
    require(member.pk == act.appointment.membership_id and act.appointment.occurred_at <= act.at)


def _class_command(operation, action, scope, delivery, request, *args):
    correlation = uuid4()
    try:
        with transaction.atomic():
            lo, actor, circle = lock_scope(scope)
            delivery = normal_uuid(delivery, CourseRefused)
            models.Circle.objects.select_for_update().get(pk=circle.pk)
            scheduled = seals._committed(models.ScheduledCourse.objects).get(
                pk=delivery,
                delivery_mode=_LED,
                release_policy="PINNED",
                starting_release__placement__introduced_in__curriculum__organisation=lo,
            )
            release = scheduled.starting_release
            place = models.CoursePlacement.objects.select_for_update().get(pk=release.placement_id)
            models.Course.objects.select_for_update().get(pk=place.course_id)
            release = seals._committed(models.CourseRelease.objects).select_for_update().get(pk=release.pk)
            # Unit 8b's first dating must take this lock before resolving even implicit UTC.
            scheduled = models.ScheduledCourse.objects.select_for_update().get(pk=delivery)
            appointment = (
                seals._committed(models.DeliveryEducator.objects).select_for_update().get(delivery=scheduled)
            )
            act = _ClassAct(
                lo,
                actor,
                appointment,
                scheduled,
                release,
                database_now(),
                normal_uuid(request, CourseRefused),
            )
            _check_class(act, circle, place, operation)
            result = action(act, *args)
            _check_class(act, circle, place, operation)
            return result
    except CourseRefused as exc:
        _log.warning(
            "Educator could not %s [%s] %s", operation, correlation, str(exc) or "authority unavailable"
        )
        raise
    except (ObjectDoesNotExist, ValueError, OverflowError, TypeError) as exc:
        _log.warning("%s refused [%s] %s", operation, correlation, type(exc).__name__, exc_info=True)
        raise CourseRefused("Course unavailable.") from None
    except Error as exc:
        _log.error("%s failed [%s] %s", operation, correlation, type(exc).__name__, exc_info=True)
        raise SchedulingUnavailable("Could not check this class. Please try again.") from None


def _prior_act(act, model, fingerprint):
    prior = model.objects.filter(actor=act.actor, request=act.request).first()
    if prior:
        require(prior.fingerprint == fingerprint, "This request was used for a different change.")
        require(seals._committed(model.objects).filter(pk=prior.pk).exists())
    return prior


def _zone_choice(act, zone):
    message = "Choose a valid named time zone or UTC."
    require(type(zone) is str and zone and "\x00" not in zone, message)
    digest = _digest(["class-zone-v1", act.delivery.pk, act.appointment.pk, zone])
    choice = _prior_act(act, models.DeliveryZone, digest)
    if choice is None:
        require(
            not models.DeliveryZone.objects.filter(appointment=act.appointment).exists(),
            "The class time zone has already been chosen.",
        )
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT public.sc_utc_alias(tz.name),
                       (tz.name='UTC' OR tz.name ~ '^[A-Z][A-Za-z_]+(/[A-Za-z0-9_+-]+)+$')
                  FROM (VALUES (%s::text)) AS tz(name)
            """,
                [zone],
            )
            alias, valid = cursor.fetchone()
            require(alias is not True, "That is UTC. Choose UTC.")
            require(alias is False and valid, message)
        choice = models.DeliveryZone.objects.create(
            appointment=act.appointment, zone=zone, **act.fields(digest)
        )
    warning = (
        ""
        if choice.zone == "UTC"
        else "During Beta you can choose a time zone other than UTC. After Beta this will need a subscription."
    )
    return ZoneChoice(choice.pk, choice.zone, choice.occurred_at, warning)


def set_class_zone(*, scope, delivery, request, zone):
    return _class_command("set the class time zone", _zone_choice, scope, delivery, request, zone)


# Resolve the requested public numbers through the same predicates as the Library.
# Only named editions enter the result. A newer publication is never a substitute.
_TEACHING_EDITIONS = (
    """
    WITH scope AS (
        SELECT home.id AS owner, home.platform_root AS root,
               CASE WHEN home.platform_root THEN NULL ELSE %s::bigint END AS reader,
               %s::timestamptz AS moment, wanted.doc_key AS wanted, wanted.edition AS number
          FROM unnest(%s::uuid[], %s::integer[]) AS wanted(doc_key, edition)
          JOIN public.core_librarydocument doc ON doc.document_key=wanted.doc_key
          JOIN public.core_livingorganism home ON home.id=doc.organisation_id
         WHERE home.id=%s OR home.platform_root
    )
"""
    + library._AUDIENCE
    + """
    SELECT DISTINCT h.document_key, a.number, t.id
"""
    + library._PUBLICATIONS
)


def _assignment(item):
    return item.publication_number, item.session_id, item.level, item.declarations


def _check_editions(act, old, merged):
    # Positions can shift when another assignment is removed. Compare against the immediate tip only.
    previous = {item.document_id: _assignment(item) for item in old}
    changed = [
        (position, item)
        for position, item in enumerate(merged, 1)
        if previous.get(item.document_id) != _assignment(item)
    ]
    items = [item for _, item in changed]
    if not items:
        return
    documents = [item.document_id for item in items]
    numbers = [item.publication_number for item in items]
    resources = models.LibraryResource.objects.filter(
        Q(document__organisation=act.host) | Q(document__organisation__platform_root=True),
        document__document_key__in=documents,
    )
    list(resources.order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True))
    with connection.cursor() as cursor:
        cursor.execute(_TEACHING_EDITIONS, [act.actor.pk, act.at, documents, numbers, act.host.pk])
        rows = cursor.fetchall()
    committed = set(
        seals._committed(models.LibraryResourceTransition.objects)
        .filter(pk__in=[pk for _, _, pk in rows])
        .values_list("pk", flat=True)
    )
    admitted = {(key, number) for key, number, pk in rows if pk in committed}
    for position, item in changed:
        require(
            (item.document_id, item.publication_number) in admitted,
            f"Reading {position} is unavailable. Check this item.",
        )


def _reading_payload(readings):
    require(type(readings) in (tuple, list), "Check the reading list.")
    result = []
    for item in readings:
        require(
            type(item) is TeachingReading
            and type(item.document) is UUID
            and type(item.level) is str
            and item.level in ("REQUIRED", "RECOMMENDED"),
            "Check the reading.",
        )
        number = item.publication_number
        require(
            number is None or (type(number) is int and 0 < number <= 2147483647),
            "Choose a published edition.",
        )
        result.append((item.document, item.level, number))
    require(len({key for key, _, _ in result}) == len(result), "Choose each document once.")
    return tuple(result)


def _replace_scope(current, session_id, payload):
    old = seals._ordered(current, models.DeliveryReadingItem.objects.filter(revision=current))
    selected = {item.document_id: item for item in old if item.session_id == session_id}
    fixed = {item.document_id for item in old if item.session_id != session_id}
    require(
        not fixed.intersection(key for key, _, _ in payload), "Choose a different reading for this part of the list."
    )
    # An item restored after removal still carries its original Collection attribution.
    original = dict(
        current.source_revision.items.filter(document_id__in=[key for key, _, _ in payload]).values_list(
            "document_id", "declarations"
        )
    )
    replacements = []
    for key, level, number in payload:
        previous = selected.get(key)
        if number is None:
            require(previous, "Choose a published edition.")
            number = previous.publication_number
        replacements.append(
            models.DeliveryReadingItem(
                document_id=key,
                publication_number=number,
                level=level,
                session_id=session_id,
                declarations=previous.declarations if previous else original.get(key, {}),
            )
        )

    # Fill the selected scope's existing slots in order. Insert any surplus at its last slot.
    # An empty scope gets its first items at the end. Never mutate historical rows.
    merged = []
    used = 0
    remaining = len(selected)
    for item in old:
        if item.session_id != session_id:
            merged.append(
                models.DeliveryReadingItem(
                    document_id=item.document_id,
                    publication_number=item.publication_number,
                    session_id=item.session_id,
                    level=item.level,
                    declarations=item.declarations,
                )
            )
        else:
            remaining -= 1
            if used < len(replacements):
                merged.append(replacements[used])
                used += 1
            if not remaining:
                merged.extend(replacements[used:])
    if not selected:
        merged.extend(replacements)
    return old, merged


def _revision_receipt(row):
    return ListChange(
        row.pk,
        row.predecessor_id,
        row.size,
        row.occurred_at,
        "Updating a class reading list is a subscriber feature. "
        "During Beta you can make this change; after Beta it will need a subscription.",
    )


def _revise(act, session, previous, readings):
    session = None if session is None else normal_uuid(session, CourseRefused)
    previous = normal_uuid(previous, CourseRefused)
    payload = _reading_payload(readings)
    digest = _digest(
        [
            "class-reading-v1",
            act.delivery.pk,
            act.appointment.pk,
            act.release.reference,
            session,
            previous,
            payload,
        ]
    )
    prior = _prior_act(act, models.DeliveryReading, digest)
    if prior:
        return _revision_receipt(prior)

    # GJ5 and HD1: enforce here in v1.1 after authorised replay. Beta returns a notice only.
    session_id = None
    if session is not None:
        lesson = act.release.items.filter(
            session__session_uuid=session, session__placement_id=act.release.placement_id
        ).first()
        require(lesson, "Choose a Session from this class.")
        session_id = lesson.session_id
    revisions = models.DeliveryReading.objects.filter(delivery=act.delivery, personal=False)
    parents = revisions.filter(predecessor__isnull=False).values("predecessor_id")
    tip = revisions.exclude(pk__in=parents).select_for_update().get()
    require(
        tip.pk == previous
        and tip.occurred_at <= act.at
        and tip.source_revision_id == act.release.collection_id
        and seals._committed(models.DeliveryReading.objects).filter(pk=tip.pk).exists(),
        "The class reading list changed. Check the current list and try again.",
    )
    old, items = _replace_scope(tip, session_id, payload)
    _check_editions(act, old, items)
    revision = models.DeliveryReading.objects.create(
        delivery=act.delivery,
        predecessor=tip,
        source_revision_id=tip.source_revision_id,
        size=len(items),
        personal=False,
        **act.fields(digest),
    )
    for position, item in enumerate(items, 1):
        item.revision = revision
        item.position = position
    models.DeliveryReadingItem.objects.bulk_create(items)
    return _revision_receipt(revision)


def revise_delivery_reading(*, scope, delivery, request, session, previous, readings):
    return _class_command(
        "revise the class reading list", _revise, scope, delivery, request, session, previous, readings
    )
