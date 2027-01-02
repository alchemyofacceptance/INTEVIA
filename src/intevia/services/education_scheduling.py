"""Qualify a Course offer and schedule it with its appointment and shared reading list."""

import json
import logging
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from uuid import UUID, uuid4

from core import models
from django.core.exceptions import ObjectDoesNotExist
from django.db import Error, connection, transaction
from django.db.models import Q
from src.intevia.services import education_authority as allocation
from . import education_calendar as dates
from .education_delivery_mode import SELF, availability, candidates, choice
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
    calendar: dates.Calendar | None = None
    seat_cap: int | None = None
    cohort_ref: str | None = None
    interest: UUID | None = None


@dataclass(frozen=True)
class Offer:
    plan: Schedule
    release: UUID
    number: int
    collection: UUID
    editions: tuple
    reviewed: tuple
    places: allocation.Places
    window: dates.Window
    warning: str


@dataclass(frozen=True)
class Scheduled:
    delivery: UUID
    release: UUID
    occurred_at: datetime


class SchedulingUnavailable(Exception):
    pass


def _plan(plan):
    require(type(plan) is Schedule)
    require(plan.interest is None or type(plan.interest) is UUID, _STALE)
    mode, policy = plan.delivery_mode, plan.release_policy
    require(type(mode) is str and mode in (_LED, "SELF_DELIVERED"), "Choose a delivery type.")
    require(type(policy) is str and policy in ("CURRENT_APPROVED", "PINNED"), "Choose a Release policy.")
    if mode == _LED:
        require(policy == "PINNED", "Keep this class on its scheduled Release.")
        require(type(plan.educator) is UUID, _MEMBER)
    else:
        require(plan.educator is None, "A self-led Course has no Educator. Check the delivery type.")
    dates.seat_limit(plan.seat_cap)
    label = plan.cohort_ref
    require(
        label is None or (type(label) is str and label.strip() and "\x00" not in label),
        "Check the cohort label.",
    )
    return plan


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
        coordinator = cursor.fetchone()[0] == circle.circle_uuid
    role = "CIRCLE_COORDINATOR" if coordinator else "CIRCLE_MEMBER"
    evidence = (
        f"circle:{circle.circle_uuid}:{role}:place:{participation}:"
        f"member:{member.pk}:epoch:{actor.access_epoch}:curriculum:{current.lineage_reference}"
        f":grant:{grant.reference}:{grant.tier}"
    )
    return evidence, coordinator, grant.reference, participation, member.pk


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
    return _verified_release(place, row, "default")


def _verified_release(place, row, alias):
    # Scheduling selects the latest release. Admission can instead hold an older pinned release.
    require(seals._committed(models.CourseRelease.objects.using(alias)).filter(
        pk=row.pk, placement=place).exists(), _STALE)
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
        seals._committed(models.CourseCollectionRevision.objects.using(alias))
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
    AND NOT public.lib_document_off_list(h.resource_id)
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


def current_availability(place, release, *, alias="default"):
    # Internal reader for a qualified, locked placement. Never fall back to an old
    # menu, even when the newest offer opens later or is a led release.
    releases = models.CourseRelease.objects.using(alias).filter(placement=place)
    latest = releases.order_by("-number").first()
    if not latest or latest.reference != release:
        return None
    if not seals._committed(releases).filter(pk=latest.pk).exists():
        return None
    if models.CourseRemoval.objects.using(alias).filter(placement=place).exists():
        return None
    detail = latest.definition.detail
    if detail.delivery_mode == _LED:
        return None
    rows = models.ScheduledCourse.objects.using(alias).filter(starting_release=latest, delivery_mode=SELF)
    offers = list(seals._committed(rows)[:2])
    try:
        require(detail.delivery_mode == SELF and len(offers) == 1
                and offers[0].calendar_zone == "UTC" and latest.delivery_grant)
        availability(detail, offers[0].opens_on, offers[0].available_until, operation="Course availability read")
    except CourseRefused:
        _log.warning("Self-led availability is unknown. Preserve the record for Governor review.")
        raise CourseRefused("The Course dates need review.") from None
    return offers[0]


@dataclass(frozen=True)
class TeachingOffer:
    reference: UUID
    educator: UUID
    name: str
    zone: str | None = None


def _interest_scope(scope, course, release):
    require(type(course) is UUID and type(release) is UUID)
    lo, actor, circle, place = qualify_schedule(scope, course)
    at = database_now()
    authority = _authority(lo, actor, circle, place, at)
    row, _ = resolve_release(place)
    require(row.reference == release and row.definition.detail.delivery_mode == _LED
            and row.delivery_grant == authority[2], _STALE)
    return lo, actor, circle, place, row, authority


def _record_interest(actor, release, own, authority, request, at, zone=None):
    _, _, grant, participation, membership = authority
    requests = models.CourseTeachingRequest.objects
    prior = requests.select_related("interest").filter(actor=actor, request=request).first()
    if prior:
        require(prior.interest.release_id == release.pk, "This request names a different release.")
    current = (own is not None and own.grant == grant and own.participation == participation
               and own.membership_id == membership)
    if prior:
        require(prior.interest.closed_at is None and current and prior.interest_id == own.pk,
                "This offer is no longer current.")
    dates.check_zone(zone, optional=True)
    if prior:
        require(own.class_zone == zone, "This request names a different time zone.")
        return own.pk
    if current:
        require(own.class_zone == zone, "Withdraw your current offer before choosing another time zone.")
    if not current:
        if own:
            # A new participation cannot inherit an earlier offer.
            own.closed_at = at
            own.save(update_fields=["closed_at"])
        own = models.CourseTeachingInterest.objects.create(
            release=release, actor=actor, membership_id=membership,
            participation=participation, grant=grant, offered_at=at, class_zone=zone)
    # Bind every successful request, including a second key for the same offer.
    requests.create(actor=actor, request=request, interest=own)
    return own.pk


@transaction.atomic
def _interests(scope, course, release, action, request=None, reference=None, csrf_checked=False, zone=None):
    lo, actor, circle, place, row, authority = _interest_scope(scope, course, release)

    def recheck():
        at = database_now()
        require(_authority(lo, actor, circle, place, at) == authority, _STALE)
        return at

    _, coordinator, grant, _, _ = authority
    available = models.CourseTeachingInterest.objects.filter(release=row, closed_at__isnull=True)
    if action in ("list", "waiting"):
        at = recheck()
        if action == "waiting":
            # Other people's offers, for a Coordinator who could answer them now. Nobody answers their own.
            available = available.exclude(actor=actor) if coordinator else available.none()
        elif not coordinator:
            available = available.filter(actor=actor)
        eligible = {(pk, key): (identity, name)
                    for pk, identity, name, key in candidates(lo, circle, at)}
        result = tuple(TeachingOffer(item.pk, *eligible[item.actor_id, item.participation], item.class_zone)
                       for item in available.filter(grant=grant).order_by("offered_at", "pk")
                       if (item.actor_id, item.participation) in eligible)
    elif action == "decline":
        require(csrf_checked is True, "Confirm the teaching interest change again.")
        require(coordinator, "Ask the Circle Coordinator to answer this offer.")
        # The first answer closes the offer. A second Coordinator's press finds it closed and is refused.
        row = available.select_for_update(of=("self",)).exclude(actor=actor).filter(pk=reference, grant=grant).first()
        at = recheck()
        require(type(reference) is UUID and row, "This offer is no longer current.")
        row.closed_at, row.declined_by = at, actor
        row.save(update_fields=["closed_at", "declined_by"])
        result = row.pk
    else:
        require(csrf_checked is True, "Confirm the teaching interest change again.")
        own = available.select_for_update().filter(actor=actor).first()
        at = recheck()
        if action == "retract":
            # Rejoining permits closing one's own exact stale row, never using it.
            require(type(reference) is UUID and own and own.pk == reference,
                    "This offer is no longer current.")
            own.closed_at = at
            own.save(update_fields=["closed_at"])
            result = own.pk
        else:
            require(action == "offer" and type(request) is UUID, "Check the teaching offer request.")
            result = _record_interest(actor, row, own, authority, request, at, zone)
    recheck()
    return result


def offer_to_teach(*, scope, course, release, request, csrf_checked, zone=None):
    return _run("offer", scope=scope, course=course, release=release,
                request=request, csrf_checked=csrf_checked, zone=zone)


def retract_interest(*, scope, course, release, reference, csrf_checked):
    return _run("retract", scope=scope, course=course, release=release,
                reference=reference, csrf_checked=csrf_checked)


def teaching_interests(*, scope, course, release):
    return _run("list", scope=scope, course=course, release=release)


def offers_to_answer(*, scope, course, release):
    return _run("waiting", scope=scope, course=course, release=release)


def decline_offer(*, scope, course, release, reference, csrf_checked):
    return _run("decline", scope=scope, course=course, release=release,
                reference=reference, csrf_checked=csrf_checked)


def _reviewed(offer):
    return json.loads(json.dumps(asdict(offer), default=str, sort_keys=True))


def _eligible(lo, actor, circle, release, plan, authority, at):
    detail = release.definition.detail
    require(release.delivery_grant == authority[2], _STALE)
    require(detail.delivery_mode == plan.delivery_mode == _LED,
            "Use the delivery type on the released Course. Self-led availability is set at release.")
    if not authority[1]:
        require(detail.educator_id == actor.pk and plan.educator == actor.identity_id
                and plan.interest is None,
                "Ask the Circle Coordinator to schedule this Course with you.")
    person, participation = choice(lo, circle, _LED, plan.educator, at, release=True)
    member = _member(lo, plan.educator, at)
    require(member.identity_id == person, _MEMBER)
    return member, participation


def _selected_interest(release, plan, authority, member, participation):
    if plan.interest is None:
        return None
    row = models.CourseTeachingInterest.objects.select_for_update().filter(
        pk=plan.interest, release=release, actor_id=member.identity_id, membership=member,
        participation=participation, grant=authority[2], closed_at__isnull=True).first()
    require(authority[1] and row, "This offer is no longer current.")
    return row


def _items(release):
    items = tuple(release.items.order_by("position").values_list("pk", flat=True))
    require(len(items) == release.size, _STALE)
    return items


def _first_dates(plan, actor, member, interest, release):
    require(type(plan.calendar) is dates.Calendar, "Enter all Course dates and class times.")
    zone = plan.calendar.zone
    if interest is not None:
        require(zone == interest.class_zone,
                "The class time zone differs from the teaching offer. Use the zone on that offer.")
    elif actor.pk != member.identity_id:
        require(zone is None,
                "Only the appointed Educator can choose the class time zone. Check the times again.")
    dates.check_zone(zone, optional=True)
    return dates.window(plan.calendar, _items(release))


def _record_dates(delivery, appointment, interest, offer):
    for item, start, end in offer.window.intervals:
        models.ScheduledClass.objects.create(delivery=delivery, item_id=item, starts_at=start, ends_at=end)
    zone = offer.plan.calendar.zone
    if zone is not None:
        # With a volunteer the scheduler records the volunteer's own earlier choice.
        authority = f"appointment:{appointment.pk}"
        if interest:
            authority += f":interest:{interest.pk}"
        models.DeliveryZone.objects.create(
            appointment=appointment, actor_id=appointment.educator_id, enterer=delivery.enterer,
            authority=authority, occurred_at=delivery.occurred_at, zone=zone,
            request=interest.pk if interest else delivery.request,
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
        require(type(offer.reviewed) is tuple and len(offer.reviewed) == 5
                and offer.reviewed[0] == plan, _STALE)
        existing = models.ScheduledCourse.objects.filter(actor=actor, request=request).first()
        if existing:
            require(existing.reviewed_input == _reviewed(offer), "This request was used for a different schedule.")
            require(seals._committed(models.ScheduledCourse.objects).filter(pk=existing.pk).exists())
            require(existing.starting_release.placement_id == place.pk, _STALE)
            require(existing.authority.partition(":curriculum:")[0] == authority[0].partition(":curriculum:")[0]
                    and existing.authority.rpartition(":grant:")[2] == authority[0].rpartition(":grant:")[2], _STALE)
            later = database_now()
            require(_authority(lo, actor, circle, place, later) == authority, _STALE)
            member, participation = _eligible(lo, actor, circle, existing.starting_release, plan, authority, later)
            require((member.pk, participation) == offer.reviewed[2:4], _STALE)
            return _receipt(existing)

    release, source = resolve_release(place)
    if offer is not None:
        require(offer.release == release.reference, _STALE)
    member, participation = _eligible(lo, actor, circle, release, plan, authority, at)
    interest = _selected_interest(release, plan, authority, member, participation)
    window = _first_dates(plan, actor, member, interest, release)
    editions = _editions(source, lo, actor, at)
    places = allocation.project_locked(lo, actor, circle, place.introduced_in.curriculum,
                                       plan.course, _LED, at)
    review = (plan, authority[0], member.pk, participation, release.definition.detail.estimated_duration_days)
    fresh = Offer(plan, release.reference, release.number, source.reference, editions, review, places,
                  window, dates.warning(plan.calendar.zone))
    if offer is not None:
        require(offer == fresh and _reviewed(offer) == _reviewed(fresh), _STALE)
        require(not places.refusal, places.refusal)
        facts = {"actor": actor, "enterer": actor, "composer": None, "authority": authority[0],
                 "occurred_at": at, "request": request}
        delivery = models.ScheduledCourse.objects.create(
            **facts, starting_release=release, delivery_mode=_LED, release_policy="PINNED",
            release_setting="ALL_AT_ENROLMENT", audience="ORGANISATION_MEMBERS",
            evaluation_purpose=release.definition.detail.evaluation_purpose,
            opens_on=plan.calendar.opens_on, starts_on=plan.calendar.starts_on, ends_on=plan.calendar.ends_on,
            starts_at=window.starts_at, ends_at=window.ends_at, cohort_ref=plan.cohort_ref,
            seat_cap=plan.seat_cap, calendar_zone=dates.BASIS, class_zone=plan.calendar.zone or dates.BASIS,
            reviewed_input=_reviewed(fresh))
        appointment = _appoint_educator(delivery, member, facts)
        _record_dates(delivery, appointment, interest, fresh)
        # The existing immutable reading root still carries its own evidence.
        reading = _digest(["delivery-reading", delivery.pk, source.reference, editions, request])
        _copy_collection(delivery, source, editions, dict(facts, fingerprint=reading))
        if interest is not None:
            changed = models.CourseTeachingInterest.objects.filter(pk=interest.pk, closed_at__isnull=True).update(
                appointment=appointment, closed_at=at)
            require(changed == 1, "This offer is no longer current.")

    later = database_now()
    require(_authority(lo, actor, circle, place, later) == authority, _STALE)
    require(_eligible(lo, actor, circle, release, plan, authority, later) == (member, participation), _STALE)
    require(models.CourseRelease.objects.filter(placement=place).order_by("-number").first() == release, _STALE)
    if offer is None:
        return fresh
    require(_editions(source, lo, actor, later) == editions, _STALE)
    return _receipt(delivery)


def _run(operation, **arguments):
    correlation = uuid4()
    try:
        if operation in ("offer", "retract", "list", "waiting", "decline"):
            return _interests(action=operation, **arguments)
        return _schedule(**arguments)
    except CourseRefused as exc:
        _log.warning("%s refused [%s] %s", operation, correlation, str(exc) or "authority unavailable")
        raise
    except (ObjectDoesNotExist, ValueError, OverflowError, TypeError) as exc:
        _log.warning("%s refused [%s] %s", operation, correlation, type(exc).__name__)
        raise CourseRefused("Course unavailable.") from None
    except Error as exc:
        cause = exc.__cause__
        task = {
            "offer": "record your offer to teach",
            "retract": "withdraw your offer to teach",
            "list": "list teaching interests",
            "waiting": "list the offers to answer",
            "decline": "answer this offer to teach",
            "prepare_schedule": "check this schedule",
            "schedule_course": "save this schedule",
        }.get(operation, "complete this Course operation")
        _log.error("%s failed [%s] %s state=%s constraint=%s. Could not %s.",
                   operation, correlation, type(exc).__name__, getattr(cause, "sqlstate", None),
                   getattr(getattr(cause, "diag", None), "constraint_name", None), task)
        raise SchedulingUnavailable(f"Could not {task}. Please try again.") from None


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


def _check_class(act, circle, place, operation, coordinator=None):
    # coordinator is None where the Educator alone may act. Otherwise it says whether this person is a Coordinator here.
    member = standing("default", act.host, act.actor, act.at)
    current = head(place.introduced_in.curriculum)
    require(current and current.owner_id == circle.pk and active("default", "core_circle", circle, act.at))
    require(seals._committed(models.CurriculumVersion.objects).filter(pk=current.pk).exists())
    require(seals._committed(current.entries.all()).filter(placement=place).exists())
    require(not models.CourseRemoval.objects.filter(placement=place).exists())
    if coordinator:
        return  # The Circle Coordinator of the Circle that offers the Course (direction 242).
    require(act.appointment.educator_id == act.actor.pk, f"Only the appointed Educator can {operation}." if coordinator is None
            else f"Only a Circle Coordinator and this class’s Educator can {operation}.")
    require(member.pk == act.appointment.membership_id and act.appointment.occurred_at <= act.at)


def _class_diagnostic(error):
    # Keep the traceback and category, never the driver message or failed row.
    try:
        safe = type(error)()
    except TypeError:
        safe = ValueError("Invalid class input.")
    return type(safe), safe, error.__traceback__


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
            # Every calendar and reading writer serializes here after the Course lock.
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
            if action in (_read_calendar, _edit_class):
                authority = _authority(lo, actor, circle, place, act.at)
                require(authority[2] == release.delivery_grant, _STALE)
                _check_class(act, circle, place, operation, authority[1])
                result = action(act, *args)
                later = database_now()
                require(_authority(lo, actor, circle, place, later) == authority, _STALE)
                _check_class(replace(act, at=later), circle, place, operation, authority[1])
            else:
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
        _log.warning("%s refused [%s] %s", operation, correlation, type(exc).__name__,
                     exc_info=_class_diagnostic(exc))
        raise CourseRefused("Course unavailable.") from None
    except Error as exc:
        cause = exc.__cause__
        constraint = getattr(getattr(cause, "diag", None), "constraint_name", None)
        if action is _edit_class and constraint == "sc_d_guard":
            _log.warning("%s refused [%s] sc_d_guard", operation, correlation)
            raise CourseRefused("The class could not be changed. Open it again and check it.") from None
        _log.error("%s failed [%s] %s state=%s constraint=%s", operation, correlation, type(exc).__name__,
                   getattr(cause, "sqlstate", None), constraint,
                   exc_info=_class_diagnostic(exc))
        raise SchedulingUnavailable("Could not check this class. Please try again.") from None


def _prior_act(act, model, fingerprint):
    prior = model.objects.filter(actor=act.actor, request=act.request).first()
    if prior:
        require(prior.fingerprint == fingerprint, "This request was used for a different change.")
        require(seals._committed(model.objects).filter(pk=prior.pk).exists())
    return prior


def _zone_choice(act, zone):
    dates.check_zone(zone)
    if act.delivery.class_zone is not None:
        # First dating fixes even implicit UTC. Only an exact receipt can replay.
        choice = models.DeliveryZone.objects.filter(appointment=act.appointment).first()
        require(choice and choice.request == act.request, "The class time zone has already been chosen.")
        require(choice.zone == zone, "This request was used for a different change.")
    else:
        # Legacy, undated appointments retain their original one-choice route.
        digest = _digest(["class-zone-v1", act.delivery.pk, act.appointment.pk, zone])
        choice = _prior_act(act, models.DeliveryZone, digest)
        if choice is None:
            require(act.delivery.starts_at is None and act.delivery.ends_at is None,
                    "The class times are already fixed.")
            require(not models.DeliveryZone.objects.filter(appointment=act.appointment).exists(),
                    "The class time zone has already been chosen.")
            choice = models.DeliveryZone.objects.create(
                appointment=act.appointment, zone=zone, **act.fields(digest)
            )
    return ZoneChoice(choice.pk, choice.zone, choice.occurred_at, dates.warning(choice.zone))


def set_class_zone(*, scope, delivery, request, zone=None):
    return _class_command("set the class time zone", _zone_choice, scope, delivery, request, zone)


@dataclass(frozen=True)
class CalendarView:
    delivery: UUID
    calendar: dates.Calendar
    seat_cap: int | None
    window: dates.Window
    cohort_ref: str | None = None
    taken: int = 0  # Places held now.
    booked: bool = False  # Somebody has enrolled, now or before. From then on the dates stand.


def _stored_calendar(run, items, rows):
    dates.seat_limit(run.seat_cap)
    require(run.calendar_zone == dates.BASIS and run.class_zone is not None,
            "The original dates are incomplete. Ask the Circle Coordinator.")
    zone = dates.zone_info(run.class_zone)

    def local(instant):
        value = instant.astimezone(zone)
        return value.date(), value.time(), int(value.utcoffset().total_seconds())

    classes = []
    for row in rows:
        start, left, a = local(row.starts_at)
        end, right, b = local(row.ends_at)
        classes.append(dates.ClassTime(row.item_id, start, left, end, right, a, b))
    calendar = dates.Calendar(run.opens_on, run.starts_on, run.ends_on, tuple(classes), run.class_zone)
    window = dates.window(calendar, items, run.calendar_zone)
    require((run.starts_at, run.ends_at) == (window.starts_at, window.ends_at),
            "The stored Course dates disagree. Ask the Circle Coordinator.")
    return CalendarView(run.pk, calendar, run.seat_cap, window, run.cohort_ref)


def _with_places(view, run):
    # The class with the places taken now, for a page or an edit. An enrolment reads the calendar alone.
    from .education_admission import held  # here, because admission itself reads this module
    return replace(view, taken=held(run, database_now()),
                   booked=models.CourseEnrolment.objects.filter(delivery=run).exists())


def _locked_calendar(act):
    items = _items(act.release)
    rows = tuple(act.delivery.classes.select_for_update(of=("self",)).order_by("item__position"))
    return _with_places(_stored_calendar(act.delivery, items, rows), act.delivery), items, rows


def _read_calendar(act):
    return _locked_calendar(act)[0]


def class_facts(view):
    # What an edit can change in a class, by name, for telling what differs between two readings.
    calendar = view.calendar
    return {"name": view.cohort_ref, "number of places": view.seat_cap, "time zone": calendar.zone,
            "enrolment opening": calendar.opens_on, "Course dates": (calendar.starts_on, calendar.ends_on),
            "class times": tuple((row.starts_on, row.start_time, row.ends_on, row.end_time) for row in calendar.classes)}


def _edit_class(act, previous, calendar, seat_cap, cohort_ref, confirmed, csrf_checked):
    # An enrolment takes this class's own row lock too, so the places taken and the first enrolment are read
    # here as they stand, and neither can change before this edit is saved.
    run = act.delivery
    require(confirmed is True and csrf_checked is True, _CONFIRM)
    current, items, rows = _locked_calendar(act)
    stale = "The class has changed. Check it and try again."
    require(type(previous) is CalendarView and previous == current, stale)
    require(type(calendar) is dates.Calendar, "Enter all Course dates and class times.")
    if calendar.zone is None:
        calendar = replace(calendar, zone=dates.BASIS)
    dates.seat_limit(seat_cap)
    require(seat_cap is None or seat_cap >= current.taken,
            f"{current.taken} {'place is' if current.taken == 1 else 'places are'} taken. "
            f"Choose {current.taken} or more, or leave it blank for unlimited places.")
    require(cohort_ref is None or (type(cohort_ref) is str and cohort_ref.strip() and "\x00" not in cohort_ref),
            "Check the class name.")
    values = {"seat_cap": seat_cap, "cohort_ref": cohort_ref}
    if calendar != current.calendar:
        require(not current.booked, "Somebody has enrolled. The Course dates stay as they accepted them.")
        dates.check_zone(calendar.zone)
        window = dates.window(calendar, items, run.calendar_zone)
        for row, (_, start, end) in zip(rows, window.intervals, strict=True):
            row.starts_at, row.ends_at = start, end
            row.save(update_fields=("starts_at", "ends_at"))
        values |= {"opens_on": calendar.opens_on, "starts_on": calendar.starts_on, "ends_on": calendar.ends_on,
                   "starts_at": window.starts_at, "ends_at": window.ends_at, "class_zone": calendar.zone}
    require(models.ScheduledCourse.objects.filter(pk=run.pk).update(**values) == 1, stale)
    saved = models.ScheduledCourse.objects.get(pk=run.pk)
    fresh = _with_places(_stored_calendar(saved, items, rows), saved)
    before, after = class_facts(current), class_facts(fresh)
    changed = [name for name in after if before[name] != after[name]]
    if changed:
        models.ScheduledClassChange.objects.create(delivery=run, actor=act.actor, changed_at=act.at,
                                                   what=", ".join(changed))
    return fresh


def read_calendar(*, scope, delivery):
    return _class_command("check the dates", _read_calendar, scope, delivery, uuid4())


def edit_class(*, scope, delivery, previous, calendar=None, seat_cap, cohort_ref, confirmed, csrf_checked):
    return _class_command("edit this class", _edit_class, scope, delivery, uuid4(),
                          previous, calendar, seat_cap, cohort_ref, confirmed, csrf_checked)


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
    + " AND NOT public.lib_document_off_list(h.resource_id)"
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
