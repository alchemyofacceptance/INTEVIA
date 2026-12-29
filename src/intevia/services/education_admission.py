"""Check or take one Course place in the learner’s organisation."""

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import Error, connections, transaction
from django.db.models import Exists, OuterRef, Q

from core import models
from . import _draft_snapshot, education_scheduling as scheduling
from .clock import database_now
from .education_calendar import BASIS, opening
from .education_circle_authority import CourseRefused, active, head, lock_scope, require, standing
from .education_delivery_mode import LED, SELF
from .education_grant import delivery as grant
from .education_release_reads import _committed, _ordered
from .education_taking_dates import DEFAULT_POLICY, _record_due, acceptance_dates, sc_taking_state, taking_states


_log = logging.getLogger(__name__)
CONSENT = "This Course ends with one evaluation question."
_UNAVAILABLE = "This Course is unavailable. Check the offer again."
_CONFLICT = "This request was already used. Go back to the Course and start again."
_REVIEW = "The Course dates need review. Ask the Circle Coordinator."
_CHANGED = "The Course has changed. Check the offer again."
_READING = "The Course reading is unavailable. Ask the Circle Coordinator."
_CONSENT = "Check and confirm the Course terms."
_EARLY = "Enrolment has not opened yet."
_CLOSED = "Enrolment has closed."
_FULL = "This class is full."
_LIVE = "You already have a place on this Course."
_BUSY = "We could not check this place. Try again."
_SAFE = {_CONFLICT, _REVIEW, _CHANGED, _READING, _CONSENT, _EARLY, _CLOSED, _FULL, _LIVE, _BUSY}


@dataclass(frozen=True)
class Proposal:
    course: UUID
    release: UUID
    delivery: UUID
    owner: UUID
    reading: UUID  # Shared revision for a class, sealed collection for a self-led launch.
    consent_text: str
    request: UUID


@dataclass(frozen=True)
class CheckedPlace:
    member: models.OrganismMembership
    owner: models.Circle
    release: models.CourseRelease
    run: models.ScheduledCourse
    shared: models.DeliveryReading | None
    editions: tuple
    at: datetime
    dates: dict


@dataclass(frozen=True)
class Repeat:
    taking: UUID
    occurred_at: datetime


@contextmanager
def _checking(subject):
    # Keep the operational cause separate from the sentence given to the learner.
    try:
        yield
    except (CourseRefused, ObjectDoesNotExist, MultipleObjectsReturned) as error:
        if isinstance(error, CourseRefused) and str(error) in _SAFE:
            raise
        _log.warning("Course place check failed at %s. Recheck current records.", subject)
        raise CourseRefused(_UNAVAILABLE) from None


def _prior(alias, actor, key):
    for model in (models.PersonalExtension, models.PersonalFinalDate, models.PersonalFinish, models.CourseWithdrawal):
        require(not model.objects.using(alias).filter(actor=actor, request=key).exists(), _CONFLICT)
    rows = models.CourseEnrolment.objects.using(alias)
    require(not rows.filter(end_actor=actor, end_request=key).exists(), _CONFLICT)
    matches = list(rows.filter(Q(learner=actor) | Q(actor=actor), request=key)[:2])
    require(len(matches) <= 1, _CONFLICT)
    return matches[0] if matches else None


def _repeat(old, proposal, actor, member):
    revision = old.reading_revision
    personal = old.delivery.delivery_mode == SELF
    require(old.actor_id == old.learner_id == old.enterer_id == actor.pk
            and old.membership_id == member.pk and revision.delivery_id == old.delivery_id
            and revision.personal == personal and old.evaluation_purpose == "Feedback"
            and old.explanation_document_id is None and old.explanation_publication is None, _CONFLICT)
    original = Proposal(old.accepted_release.placement.course.course_id, old.accepted_release.reference,
                        old.delivery_id, old.outcome_circle.circle_uuid,
                        revision.source_revision.reference if personal else revision.pk,
                        old.consent_text, old.request)
    require(proposal == original, _CONFLICT)
    return Repeat(old.pk, old.occurred_at)


def _own(alias, actor, course):
    # Include the whole Course, even when the membership or delivery changed.
    return models.CourseEnrolment.objects.using(alias).filter(
        Q(accepted_release__placement__course_id=course) | Q(delivery__starting_release__placement__course_id=course),
        learner=actor).order_by("pk")


def _held(alias, run, at):
    # Only for a still-open led run. Every booking shares its exclusive end.
    # A missing plan holds a seat unless an explicit effective exit is known.
    withdrawn = models.CourseWithdrawal.objects.using(alias).filter(
        taking_id=OuterRef("pk"), occurred_at__lte=at, recorded_at__lte=at)
    return models.CourseEnrolment.objects.using(alias).filter(delivery=run).exclude(
        ended_at__lte=at, end_kind__in=("WITHDRAWN", "COMPLETED")).filter(~Exists(withdrawn)).count()


def held(run, at, alias="default"):
    # The places taken now, for a page or an edit of the class. The edit holds the class's row lock.
    return _held(alias, run, at)


def is_full(run, at, alias="default"):
    # What a page may say of a class that is still open. It takes no lock and decides nothing: _take decides.
    return run.seat_cap is not None and _held(alias, run, at) >= run.seat_cap


def _list(alias, run, source, reference):
    if run.delivery_mode == SELF:
        require(source.reference == reference, _CHANGED)
        return None, tuple(source.items.using(alias).order_by("position"))
    rows = models.DeliveryReading.objects.using(alias).filter(delivery=run, personal=False)
    # A pending successor also disqualifies its predecessor.
    tips = list(rows.filter(~Exists(rows.filter(predecessor_id=OuterRef("pk"))))[:2])
    require(len(tips) == 1 and tips[0].pk == reference and tips[0].source_revision_id == source.pk
            and _committed(rows).filter(pk=reference).exists(), _CHANGED)
    return tips[0], tuple(_ordered(tips[0], models.DeliveryReadingItem.objects.using(alias).filter(
        revision=tips[0])))


def _lock_documents(alias, host, entries):
    keys = [item.document_id for item in entries]
    if keys:
        resources = models.LibraryResource.objects.using(alias).filter(
            Q(document__organisation=host) | Q(document__organisation__platform_root=True),
            document__document_key__in=keys)
        locked = list(resources.order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True))
        require(len(locked) == len(keys), _READING)


def _editions(alias, host, actor, at, source, shared, entries):
    if not entries:
        return ()
    # Same Library audience and publication checks as scheduling, at the post-lock cut.
    with connections[alias].cursor() as cursor:
        if shared:
            cursor.execute(scheduling._TEACHING_EDITIONS, [
                actor.pk, at, [x.document_id for x in entries], [x.publication_number for x in entries], host.pk])
            choices = cursor.fetchall()
        else:
            cursor.execute(scheduling._EDITIONS, [actor.pk, at, source.pk, host.pk])
            choices = [(key, number, pk) for key, pk, number in cursor.fetchall()]
    committed = _committed(models.LibraryResourceTransition.objects.using(alias))
    ids = set(committed.filter(pk__in=[pk for _, _, pk in choices]).values_list("pk", flat=True))
    available = {key: number for key, number, pk in choices if pk in ids and number and number > 0}
    require(all(x.document_id in available and
                (not shared or x.publication_number == available[x.document_id]) for x in entries), _READING)
    return tuple((x.document_id, available[x.document_id]) for x in entries)


def _dates(alias, place, run, release, at):
    require(run.calendar_zone == BASIS and run.opens_on is not None, _REVIEW)
    if run.delivery_mode == SELF:
        require(all(x is None for x in (run.seat_cap, run.starts_at, run.ends_at, run.starts_on,
                                        run.ends_on, run.class_zone)), _REVIEW)
        require(scheduling.current_availability(place, release.reference, alias=alias) == run, _CHANGED)
        require(at >= opening(run.opens_on, run.calendar_zone), _EARLY)
        if run.available_until is not None:
            require(at < opening(run.available_until + timedelta(days=1), run.calendar_zone), _CLOSED)
        # No adopted alternative setting exists on 0166. Never take a multiplier from the caller.
        return acceptance_dates(run, release, at, policy=DEFAULT_POLICY)
    require(run.available_until is None, _REVIEW)
    rows = tuple(run.classes.using(alias).order_by("item__position"))
    stored = scheduling._stored_calendar(run, scheduling._items(release), rows)
    require(at >= stored.window.opens_at, _EARLY)
    require(at < stored.window.ends_at, _CLOSED)
    return acceptance_dates(run, release, at)


def _owner(alias, host, place, circle):
    current = head(place.introduced_in.curriculum, alias)
    require(current and current.owner_id == circle.pk and circle.parent_organism_id == host.pk
            and _committed(models.CurriculumVersion.objects.using(alias)).filter(pk=current.pk).exists()
            and _committed(current.entries.using(alias)).filter(placement=place).exists()
            and not models.CourseRemoval.objects.using(alias).filter(placement=place).exists())


def _check(scope, proposal, alias):
    require(type(proposal) is Proposal and type(proposal.consent_text) is str and all(
        type(x) is UUID for x in (proposal.course, proposal.delivery, proposal.release, proposal.owner,
                                 proposal.reading, proposal.request)))
    with _checking("the learner, organisation or active membership"):
        host, actor, _ = lock_scope(scope, alias, learner=True)
        member = standing(alias, host, actor, database_now(alias))
    with _checking("the current Circle or Course placement"):
        place = models.CoursePlacement.objects.using(alias).get(
            course__course_id=proposal.course, introduced_in__curriculum__organisation=host)
        current = head(place.introduced_in.curriculum, alias)
        require(current)
        circle = models.Circle.objects.using(alias).select_for_update(no_key=True).get(pk=current.owner_id, parent_organism=host)
        place = models.CoursePlacement.objects.using(alias).select_for_update(no_key=True).get(pk=place.pk)
        models.Course.objects.using(alias).select_for_update(no_key=True).get(pk=place.course_id, course_id=proposal.course)
        _owner(alias, host, place, circle)
    old = _prior(alias, actor, proposal.request)
    if old is not None:
        _repeat(old, proposal, actor, member)
    require(circle.circle_uuid == proposal.owner, _CHANGED)
    if old is None:
        require(proposal.consent_text == CONSENT, _CONSENT)
    with _checking("the committed release, retained version or collection"):
        release = models.CourseRelease.objects.using(alias).select_for_update(no_key=True).get(
            reference=proposal.release, placement=place)
        release, source = scheduling._verified_release(place, release, alias)
    with _checking("the scheduled run, audience or evaluation"):
        runs = models.ScheduledCourse.objects.using(alias)
        run = runs.select_for_update(of=("self",)).get(pk=proposal.delivery, starting_release__placement=place)
        require(run.delivery_mode in (LED, SELF) and run.delivery_mode == release.definition.detail.delivery_mode
                and run.audience == "ORGANISATION_MEMBERS" and run.release_setting == "ALL_AT_ENROLMENT"
                and run.evaluation_purpose == "Feedback" and _committed(runs).filter(pk=run.pk).exists())
    own = _own(alias, actor, place.course_id)
    ids = list(own.select_for_update(of=("self",), no_key=True).values_list("pk", flat=True))
    if old is None:
        shared, entries = _list(alias, run, source, proposal.reading)
        _lock_documents(alias, host, entries)

    at = database_now(alias)
    with _checking("membership, ownership or publication time after waiting"):
        require(standing(alias, host, actor, at).pk == member.pk and active(alias, "core_circle", circle, at))
        _owner(alias, host, place, circle)
        require(release.occurred_at <= at and run.occurred_at <= at)
        require(run.starting_release.occurred_at <= run.occurred_at)
    require(ids == list(own.values_list("pk", flat=True)), _CHANGED)
    try:
        states = taking_states(ids, at, alias=alias)
    except CourseRefused:
        _log.warning("Review the learner’s Course taking references %s.", ids)
        raise CourseRefused(_REVIEW) from None
    previous = _prior(alias, actor, proposal.request)
    require(previous == old, _CONFLICT)
    if previous is not None:
        require(previous.pk in ids, _CONFLICT)
        return _repeat(previous, proposal, actor, member)

    with _checking("the Education delivery grant"):
        bound = grant(host, circle, at, alias=alias)
        bound.matches(place.introduced_in.curriculum)
    if run.release_policy == "PINNED":
        require(run.starting_release_id == release.pk, _CHANGED)
    else:
        require(run.release_policy == "CURRENT_APPROVED" and not models.CourseRelease.objects.using(alias).filter(
            placement=place, number__gt=release.number).exists(), _CHANGED)
    require(_list(alias, run, source, proposal.reading) == (shared, entries), _CHANGED)
    require(shared is None or shared.occurred_at <= at, _CHANGED)
    with _checking("the stored calendar"):
        try:
            dates = _dates(alias, place, run, release, at)
        except CourseRefused as error:
            if str(error) in (_CHANGED, _EARLY, _CLOSED):
                raise
            raise CourseRefused(_REVIEW) from None
    require(not any(state.status == "LIVE" for state in states), _LIVE)
    editions = _editions(alias, host, actor, at, source, shared, entries)
    if run.seat_cap is not None:
        require(_held(alias, run, at) < run.seat_cap, _FULL)
    return CheckedPlace(member, circle, release, run, shared, editions, at, dates)


def check_place(*, scope, proposal, alias="default"):
    try:
        db = connections[alias]
        require(db.in_atomic_block and not _draft_snapshot.active(alias), _BUSY)
        with transaction.atomic(using=alias):
            with db.cursor() as cursor:
                cursor.execute("SHOW transaction_isolation")
                require(cursor.fetchone()[0] == "read committed", _BUSY)
            return _check(scope, proposal, alias)
    except CourseRefused as error:
        message = str(error) if str(error) in _SAFE else _UNAVAILABLE
        cause = "Retain the record for Governor review." if message == _REVIEW else "Check the offer and try again."
        if message != _UNAVAILABLE or str(error) != _UNAVAILABLE:
            _log.warning("Course place refused. %s %s", message, cause)
        raise CourseRefused(message) from None
    except (Error, ObjectDoesNotExist, MultipleObjectsReturned, ValueError, TypeError, OverflowError) as error:
        _log.warning("Course place refused. %s. Check the offer again.", type(error).__name__)
        raise CourseRefused(_BUSY if isinstance(error, Error) else _UNAVAILABLE) from None


@dataclass(frozen=True)
class Taken:
    course: UUID
    taking: UUID
    occurred_at: datetime


@dataclass(frozen=True)
class CoursePage:
    course: UUID


def _snapshot(alias, checked, facts):
    source = checked.release.collection
    entries = tuple(_ordered(source, source.items.using(alias).all()))
    require(tuple(item.document_id for item in entries) == tuple(key for key, _ in checked.editions), _CHANGED)
    root = models.DeliveryReading.objects.using(alias).create(
        delivery=checked.run, personal=True, source_revision=source, size=source.size,
        occurred_at=checked.at, **facts)
    models.DeliveryReadingItem.objects.using(alias).bulk_create([
        models.DeliveryReadingItem(revision=root, position=item.position, document_id=item.document_id,
                                   publication_number=number, level=item.level, session_id=item.session_id,
                                   declarations=item.declarations)
        for item, (_, number) in zip(entries, checked.editions, strict=True)
    ])
    return root


def _take(scope, proposal, alias):
    checked = check_place(scope=scope, proposal=proposal, alias=alias)
    if isinstance(checked, Repeat):
        return CoursePage(proposal.course)
    actor = checked.member.identity
    facts = dict(actor=actor, enterer=actor, request=proposal.request,
                 authority=f"learner:{actor.identity_id}:course:{proposal.course}")
    reading = checked.shared or _snapshot(alias, checked, facts)
    # The insert guard supplies both instants. It validates the plan against its own cut.
    plan = dict(checked.dates)
    del plan["recorded_at"]
    row = models.CourseEnrolment.objects.using(alias).create(
        learner=actor, membership=checked.member, delivery=checked.run, accepted_release=checked.release,
        outcome_circle=checked.owner, reading_revision=reading, consent_text=proposal.consent_text,
        evaluation_purpose="Feedback", **facts, **plan)
    row.refresh_from_db(using=alias)
    state = sc_taking_state(row.pk, row.recorded_at, alias=alias)
    _record_due(state, row.recorded_at, alias)
    return Taken(proposal.course, row.pk, row.occurred_at)


def take_place(*, scope, proposal, method, confirmed, csrf_checked, alias="default"):
    try:
        require(method == "POST" and csrf_checked is True and confirmed is True, _CONSENT)
        with transaction.atomic(using=alias):
            return _take(scope, proposal, alias)
    except CourseRefused as error:
        message = str(error) if str(error) in _SAFE else _UNAVAILABLE
        _log.warning("Course enrolment refused. %s", message)
        raise CourseRefused(message) from None
    except (Error, ObjectDoesNotExist, MultipleObjectsReturned, ValueError, TypeError, OverflowError) as error:
        diag = getattr(error.__cause__, "diag", None)
        cause = getattr(diag, "constraint_name", None)
        message = {
            "sc_live": _LIVE, "sc_full": _FULL, "sc_e_retry": _CONFLICT, "sc_date_request": _CONFLICT,
            "sc_opening": _EARLY, "sc_closed": _CLOSED, "sc_date_plan": _REVIEW, "sc_e_guard": _CHANGED,
            "sc_date_personal": _REVIEW, "sc_date_class": _REVIEW, "sc_date_cut": _REVIEW,
            "sc_date_midnight": _BUSY, "education_archived_reading": _READING,
        }.get(cause, _BUSY if isinstance(error, Error) and not cause else _UNAVAILABLE)
        _log.warning("Course enrolment refused (%s). %s", cause or type(error).__name__, message)
        raise CourseRefused(message) from None
