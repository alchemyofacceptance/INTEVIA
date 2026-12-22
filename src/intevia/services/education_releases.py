"""Record authorised Collection revisions and seal exact Course and Session versions atomically."""

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID, uuid4

from django.db import connections, transaction

from core import models
from .clock import database_now
from .education_grant import placed_write
from src.intevia.services.education_sessions import normal_uuid, record_session


class ReleaseConflict(ValueError):
    pass


@dataclass(frozen=True)
class Reading:
    document: UUID
    level: str
    session: UUID | None = None
    interest: str | None = None


@dataclass(frozen=True)
class BundleReceipt:
    reference: UUID
    number: int
    fingerprint: str


def _receipt(row):
    return BundleReceipt(row.reference, row.number, row.fingerprint)


def _lock_course(alias, placement_id):
    placement = models.CoursePlacement.objects.using(alias).get(pk=placement_id)
    models.Course.objects.using(alias).select_for_update().get(pk=placement.course_id)
    return placement


def _begin(model, alias, payload, previous, size, placement, actor_id, enterer_id,
           composer_id, authority, reason, request):
    placement_id = placement.pk
    records = model.objects.using(alias)
    fields = dict(placement_id=placement_id, actor_id=actor_id, enterer_id=enterer_id,
                  composer_id=composer_id, authority=authority, reason=reason, request=request, size=size)
    encoded = json.dumps(dict(fields, previous=previous, payload=payload, kind=model._meta.model_name),
                         default=str, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    prior = records.filter(actor_id=actor_id, request=request).first()
    if prior:
        if prior.fingerprint != digest:
            raise ReleaseConflict("Request already used for a different change.")
        return _receipt(prior), None
    if models.CourseRemoval.objects.using(alias).filter(placement_id=placement_id).exists():
        raise ReleaseConflict("Course removed.")
    last = records.filter(placement_id=placement_id).order_by("-number").first()
    if previous != (last.reference if last else None):
        raise ReleaseConflict("The previous revision has changed.")
    return None, dict(fields, fingerprint=digest, predecessor=last, number=last.number + 1 if last else 1)


def revise_collection(*, placement_id, readings, previous, actor_id, enterer_id, authority,
                      reason, request, clock, composer_id=None, alias="default"):
    readings = tuple(readings)
    if any(item.interest is not None for item in readings):
        raise ReleaseConflict("Declare interests through the reading-list command.")
    return _store_collection(placement_id=placement_id, readings=readings, previous=previous,
                             actor_id=actor_id, enterer_id=enterer_id, authority=authority,
                             reason=reason, request=request, clock=clock, composer_id=composer_id, alias=alias)


def _declared_items(alias, placement_id, previous, readings, declarer, reference):
    prior = {}
    restored = set()
    if previous and readings:
        number = models.CourseCollectionRevision.objects.using(alias).filter(
            placement_id=placement_id, reference=previous).values_list("number", flat=True).first()
        if number is None:
            raise ReleaseConflict("The previous revision has changed.")
        latest = models.CourseCollectionItem.objects.using(alias).filter(
            revision__placement_id=placement_id, revision__number__lte=number,
            document_id__in=[item.document for item in readings],
        ).order_by("document_id", "-revision__number").distinct("document_id").values_list(
            "document_id", "declarations", "revision__number")
        for document, declarations, last_number in latest:
            prior[document] = declarations
            if last_number < number:
                restored.add(document)
    payload = []
    for item in readings:
        marks = dict(prior.get(item.document, {}))
        if item.interest is not None:
            if declarer is None:
                raise ReleaseConflict("Declare interests through the reading-list command.")
            key = str(declarer.identity_id)
            if item.interest == "AUTHOR":
                if key not in marks:
                    marks[key] = {"kind": "AUTHOR", "revision": str(reference)}
                elif item.document not in restored:
                    raise ReleaseConflict("Check your declaration.")
            elif item.interest == "WITHDRAW" and key in marks:
                del marks[key]
            else:
                raise ReleaseConflict("Check your declaration.")
        entry = dict(document=item.document, level=item.level, session=item.session)
        if marks:
            entry["declarations"] = marks
        payload.append(entry)
    return payload


@placed_write(ReleaseConflict)
def _store_collection(*, placement_id, readings, previous, actor_id, enterer_id, authority,
                      reason, request, clock, composer_id=None, alias="default", declarer=None):
    previous = normal_uuid(previous, ReleaseConflict, optional=True)
    request = normal_uuid(request, ReleaseConflict)
    readings = tuple(Reading(normal_uuid(item.document, ReleaseConflict), item.level,
                             normal_uuid(item.session, ReleaseConflict, optional=True), item.interest)
                     for item in readings)
    with transaction.atomic(using=alias):
        placement = _lock_course(alias, placement_id)
        # A retry reconstructs the exact original snapshot from its predecessor.
        reference = models.CourseCollectionRevision.objects.using(alias).filter(
            actor_id=actor_id, request=request).values_list("reference", flat=True).first() or uuid4()
        payload = _declared_items(alias, placement_id, previous, readings, declarer, reference)
        prior, fields = _begin(
            models.CourseCollectionRevision, alias, payload, previous,
            len(readings), placement, actor_id, enterer_id, composer_id, authority, reason, request,
        )
        if prior:
            return prior
        keys = {item.session for item in readings if item.session is not None}
        sessions = dict(models.CourseSession.objects.using(alias).filter(
            placement_id=placement_id, session_uuid__in=keys,
        ).values_list("session_uuid", "pk"))
        if keys != sessions.keys():
            raise ReleaseConflict("A reading names a Session outside this Course.")
        revision = models.CourseCollectionRevision.objects.using(alias).create(
            **fields, reference=reference, occurred_at=clock())
        models.CourseCollectionItem.objects.using(alias).bulk_create([
            models.CourseCollectionItem(revision=revision, position=i, document_id=item.document,
                                        level=item.level, declarations=payload[i - 1].get("declarations", {}),
                                        session_id=sessions.get(item.session))
            for i, item in enumerate(readings, 1)
        ])
        return _receipt(revision)


@transaction.atomic
@placed_write(ReleaseConflict)
def _store_clearance(*, previous, document, declarer, circle, placement_id, actor_id, enterer_id,
                     composer_id, authority, reason, request, clock):
    placement = _lock_course("default", placement_id)
    entries = list(previous.items.select_related("session").order_by("position"))
    readings = []
    clearance = None
    for item in entries:
        marks = dict(item.declarations)
        if item.document_id == document and str(declarer) in marks:
            removed = marks.pop(str(declarer))
            clearance = dict(route="CIRCLE_COORDINATOR", circle=str(circle), document=str(document),
                             declarer=str(declarer), origin=removed["revision"])
        entry = dict(document=item.document_id, level=item.level,
                     session=item.session.session_uuid if item.session_id else None)
        if marks:
            entry["declarations"] = marks
        readings.append(entry)
    if clearance is None:
        raise ReleaseConflict("Choose a current declaration.")
    prior, fields = _begin(
        models.CourseCollectionRevision, "default", dict(clearance=clearance, readings=readings),
        previous.reference, len(entries), placement, actor_id, enterer_id, composer_id, authority, reason, request,
    )
    if prior:
        return prior
    # Consumed on header insert. The trigger independently resolves the current office.
    with connections["default"].cursor() as cursor:
        cursor.execute("SELECT set_config('intevia.clear_request',%s,true)", [str(request)])
    revision = models.CourseCollectionRevision.objects.create(**fields, clearance=clearance, occurred_at=clock())
    models.CourseCollectionItem.objects.bulk_create([
        models.CourseCollectionItem(revision=revision, position=item.position, document_id=item.document_id,
                                    level=item.level, declarations=entry.get("declarations", {}),
                                    session_id=item.session_id)
        for item, entry in zip(entries, readings)
    ])
    return _receipt(revision)


def _pin_session(save, session, fields, clock, alias):
    history = models.SessionAct.objects.using(alias).filter(session_id=session.pk)
    decision = history.filter(target=save, kind__in=("RETAIN", "ERASE")).first()
    if decision:
        if decision.kind != "RETAIN":
            raise ReleaseConflict("Session Version erased.")
        return decision
    tip = history.order_by("-sequence").first()
    receipt = record_session(
        placement_id=fields["placement_id"], session_uuid=session.session_uuid, previous=tip.reference,
        request=uuid4(), actor_id=fields["actor_id"], enterer_id=fields["enterer_id"],
        composer_id=fields["composer_id"], authority=fields["authority"], reason=fields["reason"],
        clock=clock, kind="RETAIN", target=save.reference, alias=alias,
    )
    return history.get(reference=receipt.reference)


def _release_readings(alias, actor, definition, detail, revision, saves):
    from .education_sessions import SessionSource
    from .education_session_commands import _check_readings
    from .education_circle_authority import require

    # The Library reader has one authority database. Never mix aliases.
    require(alias == "default")
    readings = tuple(revision.items.using(alias).values_list("document_id", "level", "session__session_uuid"))
    require(len(readings) == revision.size)
    texts = [definition.course_description, definition.course_learning_objectives, detail.audience]
    included = set()
    for save in saves:
        require(hasattr(save, "body") and (save.body.evidence_expected or "").strip(),
                "Check the Session text and evidence.")
        require(save.source_release is None and not save.permission_reference, "Check the source permission.")
        require(save.credits.filter(survives=True).exists(), "Check the Session authors.")
        included.add(save.session.session_uuid)
        texts.extend(getattr(save.body, name) for name in SessionSource.__dataclass_fields__)
    require(all(session is None or session in included for _, _, session in readings),
            "A reading names a Session outside the proposed Release.")
    _check_readings(revision.placement.introduced_in.curriculum.organisation, actor.credential, readings, texts)


def _seal_authority(authority, context):
    from .education_curriculum_commands import _digest

    # The receipt and any new Session pins share this historical evidence.
    # Readers can verify the bundle without consulting today's office or grant.
    return f"{authority}:delivery:{_digest(context)}"


@placed_write(ReleaseConflict)
def seal_release(*, placement_id, definition_id, collection, versions, previous,
                 actor_id, enterer_id, authority, reason, request, clock, composer_id=None, alias="default",
                 reviewed_places=None, reviewed_context=None, opens_on=None, available_until=None):
    previous = normal_uuid(previous, ReleaseConflict, optional=True)
    request = normal_uuid(request, ReleaseConflict)
    collection = normal_uuid(collection, ReleaseConflict)
    versions = tuple(normal_uuid(version, ReleaseConflict) for version in versions)
    if not versions or len(set(versions)) != len(versions):
        raise ReleaseConflict("Choose at least one distinct Session Version.")
    with transaction.atomic(using=alias):
        placement = _lock_course(alias, placement_id)
        from .education_circle_authority import head, require
        from .education_delivery_mode import (
            SELF,
            availability,
            check_offer,
            release_context,
        )

        actor = models.Identity.objects.using(alias).get(pk=actor_id)
        detail = models.CourseVersionDetail.objects.using(alias).filter(
            version_id=definition_id, version__course_id=placement.course_id, placement=placement,
        ).first()
        if detail is None:
            # Erasure removes the detail. Check the locked Course's scope before disclosing a decision.
            if not models.CourseVersion.objects.using(alias).filter(
                pk=definition_id, course_id=placement.course_id,
            ).exists():
                raise ReleaseConflict("Wrong Course version.")
            if models.CourseVersionDisposition.objects.using(alias).filter(
                version_id=definition_id, kind="ERASE",
            ).exists():
                raise ReleaseConflict("Course version erased.")
            raise ReleaseConflict("Missing or inconsistent Course detail.")
        context = release_context(alias, placement, actor, detail)
        availability(detail, opens_on, available_until)
        if reviewed_context is not None:
            require(context == reviewed_context, "Review the exact change again.")
        prior, fields = _begin(
            models.CourseRelease, alias, (definition_id, collection, versions), previous,
            len(versions), placement, actor_id, enterer_id, composer_id,
            _seal_authority(authority, context), reason, request,
        )
        if prior:
            if detail.delivery_mode == SELF:
                prior_offer = models.ScheduledCourse.objects.using(alias).filter(
                    starting_release__reference=prior.reference, actor=actor, request=request,
                    delivery_mode=SELF, calendar_zone="UTC").first()
                check_offer(prior_offer is not None and prior_offer.opens_on == opens_on
                            and prior_offer.available_until == available_until,
                            "The original availability is unknown or different. Review the release.")
            return prior
        # Rebuild the same count for a direct call. Never admit a warning
        # silently through storage. An exact prior receipt took no new place.
        from .education_authority import project_locked

        anchor = placement.introduced_in.curriculum
        current = head(anchor, alias)
        require(current)
        places = project_locked(anchor.organisation, actor, current.owner, anchor,
                                placement.course.course_id, "RELEASE", database_now(alias), alias=alias)
        require(not places.refusal, places.refusal)
        if places.warning or reviewed_places is not None:
            require(places == reviewed_places, "Check the Course places and confirm again.")
        # The Course lock also serialises new Collection revisions while we lock the head.
        revision = models.CourseCollectionRevision.objects.using(alias).select_for_update().filter(
            placement=placement,
        ).order_by("-number").first()
        if revision is None or revision.reference != collection:
            raise ReleaseConflict("Choose the latest Collection revision of this Course.")
        acts = models.SessionAct.objects.using(alias)
        targets = acts.filter(reference__in=versions, kind="SAVE", session__placement=placement)
        ids = set(targets.values_list("session_id", flat=True))
        if len(ids) != len(versions):
            raise ReleaseConflict("Each Session must belong to this Course and occur once.")
        sessions = {s.pk: s for s in models.CourseSession.objects.using(alias).select_for_update().filter(
            placement=placement, pk__in=ids,
        ).order_by("pk")}
        definition = models.CourseVersion.objects.using(alias).select_for_update().filter(
            pk=definition_id, course_id=placement.course_id,
        ).first()
        if definition is None:
            raise ReleaseConflict("Wrong Course version.")
        locked = list(targets.select_for_update(of=("self",)).order_by("session_id", "pk"))
        decisions = models.CourseVersionDisposition.objects.using(alias)
        protection = decisions.filter(version=definition).first()
        if protection is not None and protection.kind != "RETAIN":
            raise ReleaseConflict("Course version erased.")
        if protection and protection.detail_fingerprint != detail.payload_fingerprint:
            raise ReleaseConflict("Missing or inconsistent Course detail.")
        if protection is None:
            protection = decisions.create(version=definition, kind="RETAIN", actor_id=actor_id,
                                          occurred_at=clock(), detail_fingerprint=detail.payload_fingerprint)
        bindings = {}
        for save in locked:
            pin = _pin_session(save, sessions[save.session_id], fields, clock, alias)
            bindings[save.reference] = (save, pin)
        _release_readings(alias, actor, definition, detail, revision, locked)
        release = models.CourseRelease.objects.using(alias).create(
            **fields, definition=definition, retention=protection, collection=revision,
            delivery_grant=context[0], occurred_at=clock(),
        )
        items = []
        for position, key in enumerate(versions, 1):
            save, pin = bindings[key]
            items.append(models.CourseReleaseItem(release=release, position=position, session_id=save.session_id,
                                                  version=save, retention=pin))
        models.CourseReleaseItem.objects.using(alias).bulk_create(items)
        if detail.delivery_mode == SELF:
            # Bind this exact seal before commit. The later committed reader would reject it here.
            models.ScheduledCourse.objects.using(alias).create(
                actor=actor, enterer_id=enterer_id, composer_id=composer_id, authority=release.authority,
                occurred_at=release.occurred_at, request=request, starting_release=release,
                delivery_mode=SELF, release_policy="PINNED", release_setting="ALL_AT_ENROLMENT",
                audience="ORGANISATION_MEMBERS", evaluation_purpose=detail.evaluation_purpose,
                opens_on=opens_on, available_until=available_until, calendar_zone="UTC")
        require(release_context(alias, placement, actor, detail) == context, "Review the exact change again.")
        return _receipt(release)
