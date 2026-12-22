"""Save placed Courses and record Curriculum changes under current Circle authority."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from uuid import UUID, uuid4

from django.db import transaction

from core import models
from src.intevia.services import _draft_snapshot
from .education_delivery_mode import check_offer, choice, estimate
from .education_grant import delivery, destination
from src.intevia.services.clock import database_now
from src.intevia.services._record_names import full_name_and_short_label
from src.intevia.services.education_circle_authority import (
    CourseRefused, DefinitionAuthority, Scope, head, lock_scope, operating, qualify, require,
    settings_route, unmanaged, removal_instant,
)
from src.intevia.services.education_course_authority import EducationCourseAuthority
from src.intevia.services.education_course_contract import (
    AppendCourseVersionCommand, CreateCourseCommand, EducationCourseAction, authority_target, target_fingerprint,
)
from src.intevia.services.education_course_service import EducationCourseService


@dataclass(frozen=True)
class Definition:
    title: str
    description: str
    objectives: str
    audience: str = ""
    educator: UUID | None = None
    delivery_mode: str = ""
    estimated_duration_days: int | None = None


@dataclass(frozen=True)
class Receipt:
    curriculum: UUID
    revision: str
    course: UUID | None = None
    version: str | None = None


@dataclass(frozen=True)
class Vote:
    thread: UUID
    result: UUID


def _digest(values):
    return sha256(json.dumps(values, sort_keys=True, ensure_ascii=False, default=str,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def _intent(scope, request, action, **values):
    require(type(request) is UUID)
    return "u7:" + request.hex, _digest(dict(organisation=scope.organisation, circle=scope.circle,
        identity=scope.identity, epoch=scope.epoch, request=request, action=action, values=values))


def _prior(actor, key, digest, *, operation):
    check_offer(not models.CourseVersionDisposition.objects.filter(actor=actor, erasure_key=key).exists(),
                "This request already records a deletion.", operation=operation)
    return _curriculum_prior(actor, key, digest, operation=operation)


def _curriculum_prior(actor, key, digest, *, operation):
    row = models.CurriculumVersion.objects.filter(actor=actor, idempotency_key=key).first()
    if row:
        check_offer(row.payload_fingerprint == digest and row.actor_access_epoch == actor.access_epoch,
                    "This request already records a different change.", operation=operation)
    return row


def _owned(anchor, circle):
    current = head(anchor)
    require(current and current.owner_id == circle.pk)
    return current


def _anchor(lo, identifier):
    require(type(identifier) is UUID)
    anchor = _draft_snapshot.rows(models.Curriculum.objects).filter(
        organisation=lo, curriculum_uuid=identifier).first()
    require(anchor)
    return anchor


def _entries(row):
    return [item.placement for item in row.entries.select_related(
        "placement__course").order_by("position")] if row else []


def _revision(anchor, prior, circle, actor, key, digest, authority, count, reason,
              *, name=None, description=None, decision="", removal=None):
    require(type(reason) is str and reason.strip(), "Give a reason for this change.")
    return models.CurriculumVersion.objects.create(
        curriculum=anchor, number=prior.number + 1 if prior else 1, predecessor=prior, owner=circle,
        name=prior.name if prior and name is None else name,
        description=prior.description if prior and description is None else description,
        course_count=count, succession_reference=decision, reason=reason, actor=actor, enterer=actor,
        actor_access_epoch=actor.access_epoch, authority_reference=authority, request_reference=key,
        idempotency_key=key, payload_fingerprint=digest, lineage_reference=uuid4().hex,
        occurred_at=removal_instant(removal) if removal is not None else database_now())


def _place(row, entries):
    models.CurriculumCourse.objects.bulk_create([
        models.CurriculumCourse(revision=row, position=i, placement=entry)
        for i, entry in enumerate(entries, 1)
    ])


def _names(lo, circle):
    at = database_now()
    label, _ = full_name_and_short_label(owner_id=lo.pk, cut=at, circle=circle)
    organisation, _ = full_name_and_short_label(owner_id=lo.pk, cut=at)
    return f"{label} courses", f"Courses offered by {label} for {organisation}."


def _definition(scope, lo, actor, circle, revision, course, source, key, digest, prior=None, reason=None, expected_tip=None):
    action = EducationCourseAction.APPEND_VERSION if prior else EducationCourseAction.CREATE
    expected = dict(expected_current_version_pk=prior.pk,
                    expected_current_lineage_reference=prior.lineage_reference) if prior else {}
    target = authority_target(database_alias="default", action=action, course_id=course, **expected)
    provider = DefinitionAuthority(lo, actor, circle, revision, target_fingerprint(target), action, key, digest)
    service = EducationCourseService(authority=EducationCourseAuthority(provider=provider), clock=database_now)
    fields = dict(credential=scope.credential, course_id=course, course_name=source.title,
                  course_description=source.description, course_learning_objectives=source.objectives,
                  definition_basis_reference=reason if prior else "curriculum:" + revision.lineage_reference,
                  request_reference=key, idempotency_key=key, occurred_at=database_now())
    if prior:
        receipt = service.append_version(AppendCourseVersionCommand(**fields, **expected),
                                         expected_tip=expected_tip)
    else:
        receipt = service.create(CreateCourseCommand(**fields))
    require(not receipt.replayed, "A prior Course cannot be attached by replay.")
    return models.CourseVersion.objects.get(pk=receipt.course_version_pk)


def _definition_input(source, *, operation):
    # The request digest survives erasure. Omit only an absent estimate so
    # definitions saved before estimates existed still have the same digest.
    values = asdict(source)
    if estimate(source.estimated_duration_days, operation=operation) is None:
        del values["estimated_duration_days"]
    return values


def _detail(placement, version, source, circle, *, operation):
    require(type(source.audience) is str)
    educator, _ = choice(placement.introduced_in.curriculum.organisation, circle,
                         source.delivery_mode, source.educator, database_now())
    detail = {
        "version": version.lineage_reference, "audience": source.audience, "educator": source.educator,
        "delivery_mode": source.delivery_mode, "grammar": "simple Markdown 1", "evaluation": "Feedback",
    }
    days = estimate(source.estimated_duration_days, operation=operation)
    if days is not None:
        detail["estimated_duration_days"] = days
    models.CourseVersionDetail.objects.create(
        version=version, placement=placement, audience=source.audience, educator_id=educator,
        delivery_mode=source.delivery_mode or None, estimated_duration_days=days,
        payload_fingerprint=_digest(detail))


@transaction.atomic
def save_course(*, scope: Scope, request, course, source, reason, curriculum=None, expected=None):
    require(type(course) is UUID and type(source) is Definition)
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    key, digest = _intent(scope, request, "save", grant=proof, course=course,
                          source=_definition_input(source, operation="Course save"), reason=reason,
                          curriculum=curriculum, expected=expected)
    replay = _prior(actor, key, digest, operation="Course save")
    bound = delivery(lo, circle, database_now())
    if replay:
        bound.matches(replay.curriculum)
        _owned(replay.curriculum, circle)
        addition = replay.additions.get(course__course_id=course)
        require(not models.CourseRemoval.objects.filter(placement=addition).exists())
        choice(lo, circle, source.delivery_mode, source.educator, database_now())
        first = models.CourseVersion.objects.get(course=addition.course, version_number=1)
        require(qualify("default", lo, actor, circle) == proof)
        return Receipt(replay.curriculum.curriculum_uuid, replay.lineage_reference, course, first.lineage_reference)
    require(not models.Course.objects.filter(course_id=course).exists(), "Choose a new Course identity.")
    check_offer(not models.CourseVersion.objects.filter(actor=actor, idempotency_key=key).exists(),
                "This request already records a different Course change.", operation="Course save")
    if curriculum is None:
        require(expected is None)
        if bound.anchor is None:
            # Serialised by the registered organisation mutex. Preserve any
            # occupied historical anchor, even when its grant has ended.
            occupied = models.Curriculum.objects.filter(organisation=lo, free_slot=True).exists()
            anchor = models.Curriculum.objects.create(organisation=lo, free_slot=not occupied)
            current = None
        else:
            anchor = _anchor(lo, bound.anchor.curriculum_uuid)
            current = _owned(anchor, circle)
            require(current.pk == bound.revision.pk, "The curriculum has changed.")
    else:
        anchor = _anchor(lo, curriculum)
        bound.matches(anchor)
        current = _owned(anchor, circle)
        require(expected == current.lineage_reference, "The curriculum has changed.")
    entries = _entries(current)
    name, description = _names(lo, circle) if current is None else (None, None)
    row = _revision(anchor, current, circle, actor, key, digest, proof, len(entries) + 1, reason,
                    name=name, description=description)
    version = _definition(scope, lo, actor, circle, row, course, source, key, digest)
    placement = models.CoursePlacement.objects.create(course=version.course, introduced_in=row)
    _place(row, entries + [placement])
    _detail(placement, version, source, circle, operation="Course save")
    require(qualify("default", lo, actor, circle) == proof)
    return Receipt(anchor.curriculum_uuid, row.lineage_reference, course, version.lineage_reference)


def _tip(root, alias="default"):
    version = root.current_version
    erased = models.CourseVersionDisposition.objects.using(alias).filter(
        version=version, kind="ERASE").values_list("reference", flat=True).first()
    if erased:
        return _digest([version.lineage_reference, erased])
    return version.lineage_reference


@transaction.atomic
def editing_state(*, scope, course):
    from src.intevia.services.education_course_read_service import EducationCourseReadService

    require(type(course) is UUID)
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    placement = models.CoursePlacement.objects.filter(
        introduced_in__curriculum__organisation=lo, course__course_id=course).first()
    require(placement)
    current = _owned(placement.introduced_in.curriculum, circle)
    if not current.entries.filter(placement=placement).exists():
        require(qualify("default", lo, actor, circle) == proof)
        return None, None
    root = _draft_snapshot.rows(models.Course.objects).get(pk=placement.course_id)
    token = _tip(root)
    if not models.CourseVersionDetail.objects.filter(placement=placement).exists():
        require(qualify("default", lo, actor, circle) == proof)
        return token, None
    reader = EducationCourseReadService(clock=database_now)
    visible = reader.get_current_course(credential=scope.credential, course_id=course)
    require(qualify("default", lo, actor, circle) == proof)
    return token, visible


@transaction.atomic
def append_definition(*, scope, request, course, source, expected, reason):
    require(type(course) is UUID and type(source) is Definition and type(reason) is str and reason.strip())
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    anchor = delivery(lo, circle, database_now()).anchor
    require(anchor)
    anchor = _anchor(lo, anchor.curriculum_uuid)
    placement = models.CoursePlacement.objects.select_for_update(of=("self",)).filter(
        course__course_id=course, introduced_in__curriculum=anchor).first()
    require(placement)
    root = models.Course.objects.select_for_update().get(pk=placement.course_id)
    current = _owned(anchor, circle)
    require(current.entries.filter(placement=placement).exists())
    key, digest = _intent(scope, request, "append", grant=proof, course=course,
                          source=_definition_input(source, operation="Course append"), reason=reason, expected=expected)
    check_offer(not _prior(actor, key, digest, operation="Course append"),
                "This request already records a curriculum change.", operation="Course append")
    prior = models.CourseVersion.objects.filter(actor=actor, idempotency_key=key).first()
    if prior:
        choice(lo, circle, source.delivery_mode, source.educator, database_now())
        check_offer(prior.course_id == root.pk and prior.actor_access_epoch == actor.access_epoch
                    and prior.authority_reference.endswith(":" + digest),
                    "This request already records a different Course change.", operation="Course append")
        require(qualify("default", lo, actor, circle) == proof)
        return Receipt(anchor.curriculum_uuid, prior.authority_reference.rsplit(":", 2)[-2],
                       course, prior.lineage_reference)
    require(_tip(root) == expected, "The Course has changed.")
    version = _definition(scope, lo, actor, circle, current, course, source, key, digest, root.current_version, reason, expected)
    _detail(placement, version, source, circle, operation="Course append")
    require(qualify("default", lo, actor, circle) == proof)
    return Receipt(anchor.curriculum_uuid, current.lineage_reference, course, version.lineage_reference)


@transaction.atomic
def change_order(*, scope, request, curriculum, expected, order, reason):
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    anchor = _anchor(lo, curriculum)
    current = _owned(anchor, circle)
    order = tuple(order)
    require(all(type(k) is UUID for k in order))
    key, digest = _intent(scope, request, "order", grant=proof, curriculum=curriculum, expected=expected,
                          order=order, reason=reason)
    replay = _prior(actor, key, digest, operation="Course order change")
    if replay:
        require(qualify("default", lo, actor, circle) == proof)
        return Receipt(curriculum, replay.lineage_reference)
    require(current.lineage_reference == expected, "Compare the latest order before saving.")
    entries = {p.course.course_id: p for p in _entries(current)}
    require(len(order) == len(entries) and set(order) == entries.keys(), "Include every Course once.")
    require(not models.CourseVersion.objects.filter(actor=actor, idempotency_key=key).exists())
    row = _revision(anchor, current, circle, actor, key, digest, proof, len(order), reason)
    _place(row, [entries[k] for k in order])
    require(qualify("default", lo, actor, circle) == proof)
    return Receipt(curriculum, row.lineage_reference)


def succession_wording(organisation, curriculum, expected, old_circle, new_circle, reason, *, grant):
    return (f"Transfer curriculum {curriculum} in organisation {organisation} at revision {expected} "
            f"from Circle {old_circle} to Circle {new_circle} under grant {grant}. Reason: {reason}")


def _decision(scope, lo, actor, vote, wording):
    from src.intevia.services import cq_reads
    from src.intevia.services.discussion import DiscussionUnavailable

    required, proof = settings_route(lo, actor, presenting=vote is not None)
    if not required:
        require(vote is None, "A settings decision must be made directly.")
        return proof, f"coordinator:{_digest([proof, wording])}"
    require(type(vote) is Vote and type(vote.thread) is UUID and type(vote.result) is UUID,
            "A carried organisation vote is required.")
    try:
        result = cq_reads.result_post(credential=scope.credential, organism_uuid=lo.organism_id,
                                      thread_uuid=vote.thread, result_uuid=vote.result, detail=True)
    except DiscussionUnavailable as exc:
        raise CourseRefused("Decision unavailable.") from exc
    require(result.get("carried_no_attached_act") and result.get("wording") == wording,
            "The vote did not approve this exact transfer.")
    return proof, f"vote:{vote.thread}:{vote.result}"


@transaction.atomic
def management_state(*, scope, curriculum):
    lo, actor, old = lock_scope(scope)
    route = settings_route(lo, actor, presenting=True)
    current = _owned(_anchor(lo, curriculum), old)
    available = unmanaged(lo, old)
    require(settings_route(lo, actor, presenting=True) == route)
    return current.lineage_reference, available


@transaction.atomic
def succeed(*, scope, request, curriculum, expected, new_circle, reason, vote=None):
    lo, actor, old = lock_scope(scope, successor=new_circle)
    require(type(new_circle) is UUID and new_circle != old.circle_uuid and type(reason) is str
            and reason.strip() and type(expected) is str and (vote is None or type(vote) is Vote))
    anchor = _anchor(lo, curriculum)
    successor = models.Circle.objects.filter(parent_organism=lo, circle_uuid=new_circle).first()
    require(successor)
    at = database_now()
    operating("default", lo, successor, at)
    grant = delivery(lo, successor, at).reference
    key, digest = _intent(scope, request, "succession", grant=grant, curriculum=curriculum, expected=expected,
                          new_circle=new_circle, reason=reason, vote=asdict(vote) if vote else None)
    wording = succession_wording(lo.organism_id, curriculum, expected, old.circle_uuid, new_circle, reason, grant=grant)
    proof, decision = _decision(scope, lo, actor, vote, wording)
    replay = _prior(actor, key, digest, operation="Curriculum transfer")
    if replay:
        require(destination(lo, successor, database_now(), replay=anchor) == grant)
        require(replay.succession_reference == decision and replay.owner_id == successor.pk)
        require(_decision(scope, lo, actor, vote, wording) == (proof, decision))
        return Receipt(curriculum, replay.lineage_reference)
    current = _owned(anchor, old)
    require(current.lineage_reference == expected and unmanaged(lo, old))
    require(destination(lo, successor, database_now()) == grant)
    operating("default", lo, successor, database_now())
    require(not models.CourseVersion.objects.filter(actor=actor, idempotency_key=key).exists())
    entries = _entries(current)
    row = _revision(anchor, current, successor, actor, key, digest, f"{proof}:grant:{grant}", len(entries), reason,
                    decision=decision)
    _place(row, entries)
    operating("default", lo, successor, database_now())
    require(destination(lo, successor, database_now(), replay=anchor) == grant)
    require(unmanaged(lo, old) and _decision(scope, lo, actor, vote, wording) == (proof, decision))
    return Receipt(curriculum, row.lineage_reference)


def _curriculum_refusal(code, message):
    refusal = CourseRefused(message)
    refusal.reason_code = code
    raise refusal


def _check_curriculum_text(name, description, reason):
    require(name is None or type(name) is str)
    require(description is None or type(description) is str)
    name = name.strip() if name is not None else None
    description = description.strip() if description is not None else None
    if name is not None:
        require("\x00" not in name)
        if not name:
            _curriculum_refusal("CURRICULUM_NAME_BLANK", "Give the curriculum a name.")
        if len(name) > 90:
            _curriculum_refusal("CURRICULUM_NAME_LONG", "Use up to 90 characters for the curriculum name.")
    if description is not None:
        require("\x00" not in description)
        if len(description) > 240:
            _curriculum_refusal("CURRICULUM_DESCRIPTION_LONG",
                                "Use up to 240 characters for the curriculum description.")
    require(type(reason) is str and reason.strip() and "\x00" not in reason, "Give a reason for this change.")
    return name, description


@transaction.atomic
def start_curriculum(*, scope, request, reason, name=None, description=None):
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    name, description = _check_curriculum_text(name, description, reason)
    key, digest = _intent(scope, request, "start_curriculum", name=name, description=description, reason=reason)
    replay = _prior(actor, key, digest, operation="Curriculum creation")
    if replay:
        anchor = _anchor(lo, replay.curriculum.curriculum_uuid)
        delivery(lo, circle, database_now()).matches(anchor)
        _owned(anchor, circle)
        row = replay
    else:
        _curriculum_refusal("CURRICULUM_FIRST_COURSE",
                            "Save the first Course to create a curriculum for an authorised Circle.")
    require(qualify("default", lo, actor, circle) == proof)
    return Receipt(anchor.curriculum_uuid, row.lineage_reference)


@transaction.atomic
def revise_curriculum(*, scope, request, curriculum, expected, reason, name=None, description=None):
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    anchor = _anchor(lo, curriculum)
    current = _owned(anchor, circle)
    name, description = _check_curriculum_text(name, description, reason)
    require(type(expected) is str and expected)
    key, digest = _intent(scope, request, "revise_curriculum", grant=proof, curriculum=curriculum, expected=expected,
                          name=name, description=description, reason=reason)
    row = _prior(actor, key, digest, operation="Curriculum revision")
    if row is None:
        require(expected == current.lineage_reference, "The curriculum has changed.")
        require(not models.CourseVersion.objects.filter(actor=actor, idempotency_key=key).exists())
        if ((name is None or name == current.name)
                and (description is None or description == current.description)):
            _curriculum_refusal("CURRICULUM_UNCHANGED", "Nothing has changed.")
        entries = _entries(current)
        row = _revision(anchor, current, circle, actor, key, digest, proof, len(entries), reason,
                        name=name, description=description)
        _place(row, entries)
    require(qualify("default", lo, actor, circle) == proof)
    return Receipt(curriculum, row.lineage_reference)
