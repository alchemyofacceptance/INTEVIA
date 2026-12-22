"""Confirm and erase one placed definition or remove a whole draft under current Circle authority."""

from dataclasses import asdict, dataclass
from uuid import UUID

from django.core.signing import BadSignature, Signer
from django.db import transaction

from core import models
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, Scope, lock_scope, qualify, require
from src.intevia.services.education_curriculum_commands import (
    _anchor, _curriculum_prior, _digest, _entries, _intent, _owned, _place, _revision, _tip,
)
from src.intevia.services.education_delivery_mode import check_offer


@dataclass(frozen=True)
class Deletion:
    curriculum: UUID
    revision: str
    course: UUID
    expected_tip: str
    version: str | None
    request: UUID
    reason: str


@dataclass(frozen=True)
class DeletionReceipt:
    course: UUID
    version: str | None
    reference: str


def _binding(scope, target):
    require(isinstance(scope, Scope))
    require(type(target) is Deletion and type(target.course) is UUID and type(target.curriculum) is UUID)
    require(all(type(value) is str and value.strip()
                for value in (target.revision, target.expected_tip, target.reason)))
    require(target.version is None or (type(target.version) is str and target.version.strip()))
    values = asdict(target)
    request = values.pop("request")
    return _intent(scope, request, "remove-course" if target.version is None else "erase-version", **values)


def _locked(scope, target):
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    anchor = _anchor(lo, target.curriculum)
    current = _owned(anchor, circle)
    placement = models.CoursePlacement.objects.select_for_update(of=("self",)).filter(
        course__course_id=target.course, introduced_in__curriculum=anchor).first()
    require(placement)
    root = models.Course.objects.select_for_update().get(pk=placement.course_id)
    return lo, actor, circle, proof, current, placement, root


def _eligible(current, placement, root, target):
    require(current.lineage_reference == target.revision and current.entries.filter(placement=placement).exists()
            and _tip(root) == target.expected_tip, "The draft has changed. Check it again.")
    decisions = models.CourseVersionDisposition.objects.filter(version__course=root)
    if target.version is None:
        require(not decisions.filter(kind="RETAIN").exists()
                and not models.CourseRelease.objects.filter(placement=placement).exists()
                and not models.SessionAct.objects.filter(session__placement=placement, kind="RETAIN").exists(),
                "A released Course must be kept.")
        return None
    version = models.CourseVersion.objects.select_for_update().filter(
        course=root, lineage_reference=target.version).first()
    require(version)
    require(not decisions.filter(version=version).exists()
            and not models.CourseRelease.objects.filter(definition=version).exists(),
            "This version has already been kept or deleted.")
    detail = models.CourseVersionDetail.objects.filter(placement=placement, version=version).first()
    require(detail)
    return detail


def _signer():
    return Signer(salt="intevia.education.draft-deletion.v1")


@transaction.atomic
def prepare_deletion(*, scope, target):
    _, digest = _binding(scope, target)
    lo, actor, circle, proof, current, placement, root = _locked(scope, target)
    _eligible(current, placement, root, target)
    token = _signer().sign(_digest([digest, proof]))
    require(qualify("default", lo, actor, circle) == proof)
    return token


@transaction.atomic
def confirm_deletion(*, scope, target, confirmation, confirmed, csrf_checked):
    # Only the trusted form handler can attest to CSRF validation. Never bind
    # csrf_checked from a submitted field.
    require(confirmed is True and csrf_checked is True and type(confirmation) is str,
            "Confirm this deletion.")
    key, digest = _binding(scope, target)
    lo, actor, circle, proof, current, placement, root = _locked(scope, target)
    try:
        require(_signer().unsign(confirmation) == _digest([digest, proof]), "Confirm the exact draft again.")
    except BadSignature as exc:
        raise CourseRefused("Confirm the exact draft again.") from exc
    prior = models.CourseVersionDisposition.objects.filter(actor=actor, erasure_key=key).first()
    if prior:
        check_offer(prior.erasure_digest == digest and prior.kind == "ERASE"
                    and prior.version.course_id == root.pk and prior.version.lineage_reference == target.version,
                    "This request already records a different deletion.", operation="Draft deletion")
        require(qualify("default", lo, actor, circle) == proof)
        return DeletionReceipt(target.course, target.version, str(prior.reference))
    # The actor lock is held and the erasure lookup above has already resolved this key.
    replay = _curriculum_prior(actor, key, digest, operation="Draft deletion")
    if replay:
        check_offer(target.version is None and replay.removals.filter(placement=placement).exists(),
                    "This request already records a different change.", operation="Draft deletion")
        require(qualify("default", lo, actor, circle) == proof)
        return DeletionReceipt(target.course, None, replay.lineage_reference)
    check_offer(not models.CourseVersion.objects.filter(actor=actor, idempotency_key=key).exists(),
                "This request already records a Course change.", operation="Draft deletion")
    detail = _eligible(current, placement, root, target)
    if detail is None:
        remaining = [p for p in _entries(current) if p.pk != placement.pk]
        revision = _revision(current.curriculum, current, circle, actor, key, digest, proof,
                             len(remaining), target.reason, removal=placement)
        _place(revision, remaining)
        models.CourseRemoval.objects.create(placement=placement, revision=revision)
        reference = revision.lineage_reference
    else:
        receipt = models.CourseVersionDisposition.objects.create(
            version_id=detail.version_id, kind="ERASE", actor=actor, occurred_at=database_now(),
            detail_fingerprint=detail.payload_fingerprint, erasure_key=key, erasure_digest=digest,
            erasure_authority=f"{proof}:epoch:{actor.access_epoch}:revision:{target.revision}",
            erasure_reason=target.reason)
        reference = str(receipt.reference)
    require(qualify("default", lo, actor, circle) == proof)
    return DeletionReceipt(target.course, target.version, reference)
