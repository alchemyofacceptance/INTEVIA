"""Read working curricula and exact surviving course definitions for the owning Circle."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import connections, transaction
from django.db.models import OuterRef, Subquery

from core import models
from src.intevia.services import _draft_snapshot
from src.intevia.services import education_circle_authority as authority
from src.intevia.services._record_names import circle_labels, full_name_and_short_label
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, require
from src.intevia.services.education_course_read_service import EducationCourseReadService
from src.intevia.services.education_course_service import EducationCourseLineageError


@dataclass(frozen=True)
class WorkingTitle:
    position: int
    course: UUID
    title: str | None
    saved_at: datetime | None
    version: str | None


@dataclass(frozen=True)
class WorkingList:
    curriculum: UUID
    revision: str
    name: str
    description: str
    saved_at: datetime
    courses: tuple[WorkingTitle, ...]


@dataclass(frozen=True)
class WorkingCopy:
    curriculum: UUID
    course: UUID
    version: str
    number: int
    title: str
    description: str
    objectives: str
    audience: str
    grammar: str
    evaluation: str
    educator_chosen: bool
    educator: str | None
    author: str | None
    saved_at: datetime


@dataclass(frozen=True)
class Drafts:
    owner: UUID
    owner_name: str
    has_coordinator: bool
    curricula: tuple[WorkingList, ...]
    selected: WorkingCopy | None
    grant: UUID | None = None
    paused: str = ""


def _admission(lo, actor, circle):
    at = database_now()
    authority.standing("default", lo, actor, at)
    require(circle.parent_organism_id == lo.pk and authority.active("default", "core_circle", circle, at))
    place = authority.people("default", lo, circle, at, actor)
    require(place)
    return place, authority.coordinated("default", circle, at)


def _credit(person, lo, names):
    # Only the caller's already disclosed labels. Never fall back to a login or raw identity.
    if not person or names is None:
        return None
    label = names.get(person.identity_id)
    if not isinstance(label, str) or not label.strip():
        return None
    if person.access_state != models.Identity.AccessState.ACTIVE or not person.credential.is_active:
        return None
    try:
        authority.standing("default", lo, person, database_now())
    except CourseRefused:
        return None
    return label


def _versions(placement):
    root = _draft_snapshot.rows(models.Course.objects).get(pk=placement.course_id)
    rows = list(_draft_snapshot.rows(models.CourseVersion.objects.filter(course=root), of=("self",))
                .select_related("actor", "predecessor", "course").order_by("version_number", "pk"))
    erased = EducationCourseReadService(clock=database_now)._validate_lineage(root, rows)
    return root.course_id, [row for row in rows if row.pk not in erased]


@transaction.atomic
def _drafts(scope, curriculum, course, version, names):
    require(curriculum is None or type(curriculum) is UUID)
    require((course is None and version is None) or
            (type(course) is UUID and type(version) is str and bool(version)))
    lo, actor, circle = authority.lock_scope(scope)
    place, seated = _admission(lo, actor, circle)
    # The latest version, not the first or any historic owner, determines the candidate.
    # Keep the existing locked head check below before reading any course.
    current_owner = models.CurriculumVersion.objects.filter(curriculum_id=OuterRef("pk")).order_by("-number")
    anchors = models.Curriculum.objects.filter(organisation=lo).alias(
        current_owner=Subquery(current_owner.values("owner_id")[:1])).filter(current_owner=circle.pk)
    if curriculum is not None:
        anchors = anchors.filter(curriculum_uuid=curriculum)
    groups = []
    selected = None
    for anchor in anchors.order_by("pk"):
        current = authority.head(anchor)
        if not current or current.owner_id != circle.pk:
            continue
        titles = []
        entries = current.entries.select_related("placement").order_by("position")
        for entry in entries:
            require(entry.position == len(titles) + 1)
            key, survivors = _versions(entry.placement)
            tip = survivors[-1] if survivors else None
            titles.append(WorkingTitle(entry.position, key, tip.course_name if tip else None,
                                       tip.occurred_at if tip else None, tip.lineage_reference if tip else None))
            if key != course:
                continue
            row = next((r for r in survivors if r.lineage_reference == version), None)
            require(row)
            detail = models.CourseVersionDetail.objects.select_related("educator").filter(
                placement=entry.placement, version=row).first()
            require(detail)
            selected = WorkingCopy(
                anchor.curriculum_uuid, key, row.lineage_reference, row.version_number, row.course_name,
                row.course_description, row.course_learning_objectives, detail.audience, detail.grammar,
                detail.evaluation_purpose, detail.educator_id is not None,
                _credit(detail.educator, lo, names), _credit(row.actor, lo, names), row.occurred_at)
        require(len(titles) == current.course_count)
        groups.append(WorkingList(anchor.curriculum_uuid, current.lineage_reference, current.name,
                                  current.description, current.occurred_at, tuple(titles)))
    require(curriculum is None or groups)
    require(course is None or selected)
    owner, _ = full_name_and_short_label(owner_id=lo.pk, cut=database_now(), circle=circle)
    require(_admission(lo, actor, circle) == (place, seated))
    from .education_grant import delivery, paused_reason

    grant = None
    paused = ""
    if seated:
        try:
            bound = delivery(lo, circle, database_now())
            if groups:
                require(len(groups) == 1 and bound.anchor and
                        bound.anchor.curriculum_uuid == groups[0].curriculum)
            grant = bound.reference
        except CourseRefused as exc:
            # Retain the separately admitted history and the true vacancy state.
            paused = paused_reason(exc)
    return Drafts(circle.circle_uuid, owner, seated, tuple(groups), selected, grant, paused)


def read_drafts(*, scope, curriculum=None, course=None, version=None, admitted_names=None):
    try:
        return _drafts(scope, curriculum, course, version, admitted_names)
    except (CourseRefused, EducationCourseLineageError, models.Course.DoesNotExist):
        return None


def _admissions(lo, actor, circles):
    from .circle_participation import LIVE_PLACES

    if not circles:
        return {}
    at = database_now()
    authority.standing("default", lo, actor, at)
    with connections["default"].cursor() as cursor:
        # Resolve the reader's requested places together before asking the
        # expensive Circle and office readers about those admitted candidates.
        cursor.execute(f"""WITH places AS MATERIALIZED (
                SELECT circle_id, participation_uuid FROM ({LIVE_PLACES}) live
                WHERE circle_id=ANY(%(circles)s) AND identity_id=%(person)s
            ), candidates AS MATERIALIZED (
                SELECT c.id, c.kind, place.participation_uuid
                FROM public.core_circle c
                JOIN LATERAL (SELECT participation_uuid FROM places
                    WHERE circle_id=c.id LIMIT 1) place ON true
                WHERE c.id=ANY(%(circles)s) AND c.parent_organism_id=%(owner)s
            ), admitted AS MATERIALIZED (
                SELECT * FROM candidates c
                WHERE public.s015_fold_effective_state('core_circle',c.id,%(at)s,%(at)s)='ACTIVE'
            )
            SELECT c.id, c.participation_uuid,
                CASE WHEN EXISTS (SELECT FROM public.circle_holders(c.id,%(at)s,%(at)s))
                    THEN true WHEN c.kind='GOVERNANCE' THEN EXISTS (
                        SELECT FROM public.core_circleparticipation p
                        JOIN public.core_organismmembership m ON m.id=p.membership_id
                        WHERE p.circle_id=c.id AND
                        public.disc_office(m.living_organism_id,p.circle_id,m.identity_id,%(at)s) IS NOT NULL
                    ) ELSE false END
            FROM admitted c
            """, dict(lo=lo.organism_id, at=at, known=at, person=actor.pk,
                      circles=[c.pk for c in circles], owner=lo.pk))
        return {pk: (place, seated) for pk, place, seated in cursor.fetchall()}


def _working_lists(lo, circle, anchors):
    groups = []
    for anchor in anchors:
        current = authority.head(anchor)
        if not current or current.owner_id != circle.pk:
            continue
        titles = []
        for entry in current.entries.select_related("placement").order_by("position"):
            require(entry.position == len(titles) + 1)
            key, survivors = _versions(entry.placement)
            tip = survivors[-1] if survivors else None
            titles.append(WorkingTitle(entry.position, key, tip.course_name if tip else None,
                                       tip.occurred_at if tip else None, tip.lineage_reference if tip else None))
        require(len(titles) == current.course_count)
        groups.append(WorkingList(anchor.curriculum_uuid, current.lineage_reference, current.name,
                                  current.description, current.occurred_at, tuple(titles)))
    return tuple(groups)


@transaction.atomic
def _many_drafts(scopes):
    from collections import defaultdict
    from .education_grant import deliveries, paused_reason

    if not scopes:
        return {}
    first = scopes[0]
    require(all(isinstance(scope, authority.Scope) and type(scope.circle) is UUID and
                type(scope.epoch) is int and
                (scope.credential, scope.identity, scope.epoch, scope.organisation) ==
                (first.credential, first.identity, first.epoch, first.organisation) for scope in scopes))
    lo, actor = authority.lock_organisation(first)
    circles = list(_draft_snapshot.rows(models.Circle.objects).filter(
        parent_organism=lo, circle_uuid__in=[scope.circle for scope in scopes]).order_by("pk"))
    admitted = _admissions(lo, actor, circles)
    circles = [c for c in circles if c.pk in admitted]
    current_owner = models.CurriculumVersion.objects.filter(curriculum_id=OuterRef("pk")).order_by("-number")
    candidates = defaultdict(list)
    for anchor in models.Curriculum.objects.filter(organisation=lo).annotate(
            current_owner=Subquery(current_owner.values("owner_id")[:1])).filter(
            current_owner__in=list(admitted)).order_by("pk"):
        candidates[anchor.current_owner].append(anchor)
    groups = {}
    for circle in circles:
        try:
            groups[circle.pk] = _working_lists(lo, circle, candidates[circle.pk])
        except (CourseRefused, EducationCourseLineageError, models.Course.DoesNotExist):
            continue
    circles = [c for c in circles if c.pk in groups]
    labels = circle_labels(owner_id=lo.pk, cut=database_now(), circles=circles)
    repeated = _admissions(lo, actor, circles)
    circles = [c for c in circles if repeated.get(c.pk) == admitted[c.pk]]
    bindings = deliveries(lo, [c for c in circles if admitted[c.pk][1]], database_now())
    result = {}
    for circle in circles:
        seated = admitted[circle.pk][1]
        working = groups[circle.pk]
        grant, paused = None, ""
        if seated:
            try:
                bound = bindings[circle.pk]
                if isinstance(bound, CourseRefused):
                    raise bound
                if working:
                    require(len(working) == 1 and bound.anchor and
                            bound.anchor.curriculum_uuid == working[0].curriculum)
                grant = bound.reference
            except CourseRefused as exc:
                paused = paused_reason(exc)
        result[circle.circle_uuid] = Drafts(circle.circle_uuid, labels[circle.pk][0], seated,
                                            working, None, grant, paused)
    return result


def read_many_drafts(scopes):
    scopes = list(scopes)
    if not scopes:
        return {}
    try:
        return _many_drafts(scopes)
    except CourseRefused:
        return {}
