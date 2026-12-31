"""Check which curriculum a Circle may manage under its current authority to deliver Courses."""
from dataclasses import dataclass
from functools import wraps
from uuid import UUID

from django.db import transaction

from core import models
from . import _draft_snapshot
from .education_circle_authority import (
    CourseRefused, checked_result, lock_placed_authority, require,
)
from .organism_command_support import _lock_actor


_PERMISSION = "This Circle needs permission to deliver Courses. Ask the organisation’s decision maker."
_LAPSE = "Confirm the Circle and curriculum to keep on the free plan before making changes."
_OWNER = "Check which Circle owns this curriculum before making changes."


@dataclass(frozen=True)
class Binding:
    reference: UUID
    anchor: object
    revision: object
    tier: str

    def matches(self, anchor):
        require(self.anchor is not None and self.anchor.pk == anchor.pk, _OWNER)


def delivery(lo, circle, at, *, alias="default", state=None):
    from .education_authority import _read

    require(circle.parent_organism_id == lo.pk)
    if state is None:
        state = _read(lo, at, alias)
    return _binding(lo, circle, state, alias=alias)


def _binding(lo, circle, state, *, alias="default", owners=None):
    require(circle.parent_organism_id == lo.pk)
    key = str(circle.circle_uuid)
    grants = state["grants"]
    tier = state["package"]["tier"]
    require(tier in {"FREE", "BETA", "SUBSCRIBER", "ROOT"})
    if not grants:
        # Only a live, undelegated Board inherits delivery from activation.
        require(state["authority"]["route"] == "BOARD" and state["delivery_default"] == key,
                _PERMISSION)
        reference = state["authority"]["epoch"]
    else:
        grant = grants.get(key)
        require(grant and grant["operating"], _PERMISSION)
        if tier == "FREE":
            require(len(grants) == 1 and grant["tier"] == "FREE", _LAPSE)
        reference = grant["decision"]

    # The physical free flag records allocation history only. Never pick an
    # arbitrary first row, including when the caller supplied an explicit ID.
    if owners is None:
        owners = models.CurriculumVersion.objects.using(alias).filter(
            curriculum__organisation=lo).order_by("curriculum_id", "-number").distinct("curriculum_id")
    matches = [row for row in owners if row.owner_id == circle.pk]
    require(len(matches) <= 1, _OWNER)
    if not matches:
        return Binding(UUID(reference), None, None, tier)
    current = matches[0]
    return Binding(UUID(reference), current.curriculum, current, tier)


def deliveries(lo, circles, at, *, alias="default"):
    from .education_authority import _read

    circles = list(circles)
    if not circles:
        return {}
    try:
        state = _read(lo, at, alias)
    except CourseRefused as exc:
        return {circle.pk: exc for circle in circles}
    owners = list(models.CurriculumVersion.objects.using(alias).filter(
        curriculum__organisation=lo).order_by("curriculum_id", "-number")
        .distinct("curriculum_id").select_related("curriculum"))
    result = {}
    for circle in circles:
        try:
            result[circle.pk] = _binding(lo, circle, state, alias=alias, owners=owners)
        except CourseRefused as exc:
            result[circle.pk] = exc
    return result


def destination(lo, circle, at, *, replay=None):
    bound = delivery(lo, circle, at)
    if replay is None:
        require(bound.anchor is None, "This Circle already manages a curriculum.")
    else:
        bound.matches(replay)
    return bound.reference


def paused_reason(exc):
    if str(exc) in {_LAPSE, _PERMISSION, _OWNER}:
        return str(exc)
    return "We can’t confirm permission to change these courses. Check with your organisation."


def _admit_placement(alias, fields, conflict):
    from .education_course_service import EducationCourseNotFound

    identity = models.Identity.objects.using(alias).select_related("credential").filter(
        pk=fields["actor_id"]).first()
    require(identity and identity.credential_id)
    actor = _lock_actor(database_alias=alias, credential=identity.credential, unavailable=CourseRefused)
    require(actor.pk == identity.pk)
    course = models.CoursePlacement.objects.using(alias).filter(
        pk=fields["placement_id"]).values_list("course__course_id", flat=True).first()
    require(course)
    try:
        placed = lock_placed_authority(alias, actor, course, writing=True)
    except EducationCourseNotFound as exc:
        raise conflict("The Course has been removed.") from exc
    require(placed)
    proof = placed[2]
    evidence = fields["authority"]
    require(type(evidence) is str and evidence.strip())
    if not evidence.startswith(proof + ":"):
        # Lower-level callers supply evidence. Current permission comes from storage.
        fields["authority"] = f"{proof}:{evidence}"
    return actor, placed


def placed_write(conflict):
    def decorate(command):
        @wraps(command)
        def guarded(**fields):
            alias = fields.get("alias", "default")
            require(not _draft_snapshot.active(alias))
            with transaction.atomic(using=alias):
                actor, placed = _admit_placement(alias, fields, conflict)
                result = command(**fields)
                return checked_result(alias, actor, placed, result)
        return guarded
    return decorate
