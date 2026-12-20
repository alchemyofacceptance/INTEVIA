"""Persist authorised Session changes and return content-free receipts under the Course lock."""

import hashlib
import json
from dataclasses import asdict, dataclass
from uuid import UUID

from django.db import transaction

from core.models import Course, CoursePlacement, CourseRemoval, CourseSession, SessionAct, SessionBody, SessionCredit
from .education_grant import placed_write


@dataclass(frozen=True)
class SessionSource:
    title: str
    objective: str
    teaching_text: str
    sequence_context: str
    materials: str
    source_references: str
    evidence_expected: str


@dataclass(frozen=True)
class SessionReceipt:
    reference: UUID
    sequence: int
    version_number: int
    fingerprint: str


class SessionConflict(ValueError):
    pass


def _receipt(act):
    return SessionReceipt(act.reference, act.sequence, act.version_number, act.fingerprint)


def normal_uuid(value, conflict, *, optional=False):
    if type(value) is UUID or (optional and value is None):
        return value
    if type(value) is str:
        try:
            return UUID(value)
        except ValueError:
            pass
    raise conflict("Check the supplied identifier.")


@placed_write(SessionConflict)
def record_session(*, placement_id, session_uuid, previous, request, actor_id, enterer_id,
                   authority, reason, clock, kind, composer_id=None, target=None,
                   source=None, authors=(), none_survives=(), source_release=None,
                   permission_reference="", alias="default"):
    session_uuid = normal_uuid(session_uuid, SessionConflict)
    request = normal_uuid(request, SessionConflict)
    previous = normal_uuid(previous, SessionConflict, optional=True)
    target = normal_uuid(target, SessionConflict, optional=True)
    source_release = normal_uuid(source_release, SessionConflict, optional=True)
    if kind not in ("SAVE", "RETAIN", "ERASE"):
        raise SessionConflict("Choose a recognised Session action.")
    if (type(permission_reference) is not str or "\x00" in permission_reference
            or (source_release is None and permission_reference != "")
            or (source_release is not None and (kind != "SAVE" or not permission_reference.strip()))):
        raise SessionConflict("Check the source Release and its permission.")
    authors = sorted(authors)
    omissions = sorted(none_survives)
    if kind == "SAVE":
        if not isinstance(source, SessionSource) or not authors:
            raise SessionConflict("Provide the source and its authors.")
        persons = authors + [person for person, _ in omissions]
        if len(set(persons)) != len(persons):
            raise SessionConflict("Each contributor needs one credit row.")
    elif source is not None or authors or omissions or target is None:
        raise SessionConflict("Name one exact version for this action.")
    words = asdict(source) if source is not None else {}
    if any(type(value) is not str for value in words.values()):
        raise SessionConflict("Session source fields must be text.")
    fields = dict(kind=kind, actor_id=actor_id, composer_id=composer_id, enterer_id=enterer_id,
                  authority=authority, reason=reason,
                  source_release=source_release, permission_reference=permission_reference,
                  grammar="simple Markdown 1" if source else "")
    payload = dict(fields, placement=placement_id, session=session_uuid, previous=previous,
                   target=target, words=words, authors=authors, omissions=omissions,
                   request=request)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         default=str).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    acts = SessionAct.objects.using(alias)
    with transaction.atomic(using=alias):
        placement = CoursePlacement.objects.using(alias).get(pk=placement_id)
        Course.objects.using(alias).select_for_update().get(pk=placement.course_id)
        prior = acts.filter(actor_id=actor_id, request=request).first()
        if prior:
            if prior.fingerprint != digest:
                raise SessionConflict("This request already records a different change.")
            return _receipt(prior)
        if CourseRemoval.objects.using(alias).filter(placement=placement).exists():
            raise SessionConflict("The Course has been removed.")
        sessions = CourseSession.objects.using(alias)
        session = sessions.select_for_update().filter(placement=placement, session_uuid=session_uuid).first()
        if session is None:
            if previous is not None or kind != "SAVE" or sessions.filter(session_uuid=session_uuid).exists():
                raise SessionConflict("No matching Session.")
            session = sessions.create(session_uuid=session_uuid, placement=placement)
        history = acts.filter(session=session)
        tip = history.order_by("-sequence").first()
        if previous != (tip.reference if tip else None):
            raise SessionConflict("The Session has changed.")
        saves = history.filter(kind="SAVE")
        if kind == "SAVE":
            bound = saves.order_by("-version_number").first()
            if target != (bound.reference if bound else None):
                raise SessionConflict("The version has changed.")
            number = bound.version_number + 1 if bound else 1
        else:
            bound = saves.filter(reference=target).first()
            if not bound:
                raise SessionConflict("No matching version.")
            number = bound.version_number
        act = acts.create(**fields, session=session, sequence=tip.sequence + 1 if tip else 1,
                          previous=tip, target=bound, version_number=number, request=request,
                          fingerprint=digest, occurred_at=clock(),
                          credit_count=len(authors) + len(omissions),
                          source_bytes=sum(len(value.encode("utf-8")) for value in words.values()))
        if source:
            SessionBody.objects.using(alias).create(version=act, **words)
            SessionCredit.objects.using(alias).bulk_create(
                [SessionCredit(version=act, person_id=person, survives=True) for person in authors]
                + [SessionCredit(version=act, person_id=person, survives=False, evidence=proof)
                   for person, proof in omissions]
            )
        return _receipt(act)
