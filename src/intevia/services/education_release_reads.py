"""Project committed Course Releases and exact Sessions through the current reader's Library access."""

import hashlib
import json
import logging
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.db import Error, connection, transaction
from django.db.models import BooleanField, Q
from django.db.models.expressions import RawSQL

from core import models
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, active, head, people, require, standing
from src.intevia.services.education_sessions import SessionSource
from src.intevia.services.library_document_reads import admitted_document_links
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism
from src.intevia.services.organism_entitlement_service import S015EntitlementTechnicalFailure, entitlement_effective
from src.intevia.services.text_display import _Links, _blocks, teaching_text


_log = logging.getLogger(__name__)


def _refuse(cause):
    _log.warning("Course read refused. %s", cause)
    return None


def _committed(query):
    # A visible row whose inserting transaction is still in progress is our own
    # unfinished work, at any savepoint depth, released or not.
    xmin = query.model._meta.db_table + ".xmin::text::bigint"
    # The top-level xid is assigned before any of its subxids. Count
    # forward across zero, within PostgreSQL's live half-range. Older visible
    # rows cannot be ours. Reading without an assigned xid creates no xid.
    top = "pg_catalog.pg_current_xact_id_if_assigned()::text::numeric"
    delta = f"pg_catalog.mod({xmin} - pg_catalog.mod({top}, 4294967296) + 4294967296, 4294967296)"
    return query.filter(RawSQL(
        f"""CASE WHEN {top} IS NULL OR {xmin} < 3 OR {delta} >= 2147483648 THEN TRUE
                 ELSE pg_catalog.pg_xact_status(({top} + {delta})::text::xid8)
                      IS DISTINCT FROM 'in progress' END""",
        (), output_field=BooleanField()))


def _bundle(row, payload):
    previous = row.predecessor
    require((row.number == 1 and previous is None) or
            (previous and previous.placement_id == row.placement_id and previous.number + 1 == row.number))
    fields = dict(placement_id=row.placement_id, actor_id=row.actor_id, enterer_id=row.enterer_id,
                  composer_id=row.composer_id, authority=row.authority, reason=row.reason, request=row.request,
                  size=row.size, previous=previous.reference if previous else None,
                  payload=payload, kind=row._meta.model_name)
    encoded = json.dumps(fields, sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":"))
    require(hashlib.sha256(encoded.encode()).hexdigest() == row.fingerprint)


def _ordered(row, entries):
    result = list(entries.order_by("position"))
    require(len(result) == row.size and all(x.position == i for i, x in enumerate(result, 1)))
    return result


def _readings(revision, included):
    entries = _ordered(revision, revision.items.select_related("session"))
    require(len({x.document_id for x in entries}) == len(entries))
    require(all(x.level in ("REQUIRED", "RECOMMENDED") and
                (x.session_id is None or x.session_id in included) for x in entries))
    payload = [dict(document=x.document_id, level=x.level, session=x.session.session_uuid if x.session_id else None)
               for x in entries]
    for entry, item in zip(entries, payload):
        require(type(entry.declarations) is dict)
        if entry.declarations:
            for key, mark in entry.declarations.items():
                require(type(mark) is dict and set(mark) == {"kind", "revision"} and mark["kind"] == "AUTHOR"
                        and type(mark["revision"]) is str and str(UUID(key)) == key
                        and str(UUID(mark["revision"])) == mark["revision"])
            item["declarations"] = entry.declarations
    signed = dict(clearance=revision.clearance, readings=payload) if revision.clearance is not None else payload
    _bundle(revision, signed)
    return payload


def _session(item, placement):
    version, pin = item.version, item.retention
    require(item.session.placement_id == placement.pk and version.session_id == pin.session_id == item.session_id)
    require(version.kind == "SAVE" and pin.kind == "RETAIN" and pin.target_id == version.pk
            and pin.version_number == version.version_number and pin.sequence > version.sequence)
    require(version.grammar == "simple Markdown 1" and not version.source_release and not version.permission_reference)
    require(not version.targeting_acts.filter(kind="ERASE").exists())
    body = version.body
    require(body.version_id == version.pk and body.evidence_expected.strip())
    words = {name: getattr(body, name) for name in SessionSource.__dataclass_fields__}
    require(sum(len(value.encode()) for value in words.values()) == version.source_bytes)
    credits = list(version.credits.all())
    require(len(credits) == version.credit_count and any(c.survives for c in credits))
    return dict(session=item.session.session_uuid, version=version.reference, number=version.version_number,
                grammar=version.grammar, text=words)


def _admit(lo, credential, readings, fields, *, formatted=False):
    targets = {(item["document"], None) for item in readings}
    checks = []
    for values in fields:
        for name, source in values.items():
            decisions = {}
            links = _Links(public=False, decisions=decisions, teaching=True)
            for _ in _blocks(source.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff"), links):
                pass
            keys = links.targets - {(None, None)}
            targets.update(keys)
            checks.append((values, name, keys, any(x is None for x in decisions.values())))
    # Limit scope before asking the Library. Never take a foreign organisation lock.
    homes = set(models.LibraryDocument.objects.filter(
        Q(organisation=lo) | Q(organisation__platform_root=True),
        document_key__in={key for key, _ in targets}).values_list("document_key", flat=True))
    local = {target for target in targets if target[0] in homes}
    allowed = admitted_document_links(local, credential=credential)
    for values, name, keys, invalid in checks:
        if formatted and name != "title":
            values[name] = teaching_text(values[name], allowed)
        elif invalid or not keys.issubset(allowed):
            values[name] = "Document unavailable"
    return tuple(item for item in readings if (item["document"], None) in allowed)


def _composition(row, credential, formatted=False, *, admit=_admit):
    place, detail, pin = row.placement, row.definition.detail, row.retention
    require(row.size > 0 and row.definition.course_id == place.course_id and detail.placement_id == place.pk)
    require(pin.kind == "RETAIN" and pin.version_id == row.definition_id
            and pin.detail_fingerprint == detail.payload_fingerprint and detail.grammar == "simple Markdown 1")
    revision = _committed(models.CourseCollectionRevision.objects).get(pk=row.collection_id, placement=place)
    items = _ordered(row, row.items.select_related("session", "retention", "version__body").prefetch_related(
        "version__credits"))
    included = {item.session_id for item in items}
    require(len(included) == row.size)
    _bundle(row, (row.definition_id, revision.reference, tuple(item.version.reference for item in items)))
    readings = _readings(revision, included)
    lessons = tuple(_session(item, place) for item in items)
    definition = dict(title=row.definition.course_name, description=row.definition.course_description,
                      objectives=row.definition.course_learning_objectives, audience=detail.audience)
    visible = admit(place.introduced_in.curriculum.organisation, credential, readings,
                     [definition] + [lesson["text"] for lesson in lessons], formatted=formatted)
    return dict(course=place.course.course_id, release=row.reference, number=row.number,
                definition=row.definition.lineage_reference, grammar=detail.grammar, text=definition,
                sessions=lessons, readings=visible)


def _audience(lo, circle, actor):
    at = database_now()
    standing("default", lo, actor, at)
    require(active("default", "core_circle", circle, at) and circle.parent_organism_id == lo.pk)
    if people("default", lo, circle, at, actor):
        return True
    # Do not skip a pending OFF to reveal the previous ON. Neither pending
    # choice may grant access before the deferred CQ checks have succeeded.
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT v.facts#>>'{domain_plan,choice}'='ON'
               AND v.facts#>>'{domain_plan,circle}'=%s
               AND v.execution_xid IS DISTINCT FROM pg_current_xact_id_if_assigned()
              FROM public.edu_visibility_version(%s,%s,%s) v
        """, [str(circle.circle_uuid), lo.pk, circle.pk, at])
        visibility = cursor.fetchone()
    require(visibility and visibility[0] is True)
    require(entitlement_effective(lo.organism_id, "COURSE_MEMBER_VISIBILITY", at=at))
    return False


def _read(credential, course, release, *, collection=False, formatted=False):
    if type(course) is not UUID or type(release) is not UUID:
        return _refuse("not found")
    require(getattr(credential, "pk", None) is not None)
    actor = _lock_actor(database_alias="default", credential=credential, unavailable=CourseRefused)
    place = models.CoursePlacement.objects.select_related("introduced_in__curriculum__organisation").get(
        course__course_id=course)
    anchor = place.introduced_in.curriculum
    lo = anchor.organisation
    _lock_registered_organism("default", lo.organism_id)
    current = head(anchor)
    # Never use an earlier owner if a newer head is pending.
    require(current and _committed(anchor.versions.all()).filter(pk=current.pk).exists())
    require(_committed(current.entries.all()).filter(placement=place).exists())
    inside = _audience(lo, current.owner, actor)
    row = _committed(models.CourseRelease.objects).get(reference=release, placement=place)
    try:
        result = _composition(row, actor.credential, formatted)
    except (CourseRefused, ObjectDoesNotExist, ValueError):
        return _refuse("incomplete")
    still_inside = _audience(lo, current.owner, actor)
    if not (collection and inside and still_inside):
        for item in result["readings"]:
            item.pop("declarations", None)
    return result


def _project(credential, course, release, *, collection=False, formatted=False):
    try:
        with transaction.atomic():
            return _read(credential, course, release, collection=collection, formatted=formatted)
    except CourseRefused:
        return _refuse("not authorised")
    except ObjectDoesNotExist:
        return _refuse("not found")
    except (Error, S015EntitlementTechnicalFailure):
        return _refuse("database error")
    except ValueError:
        return _refuse("incomplete")


def read_release(*, credential, course, release):
    return _project(credential, course, release)


def read_session(*, credential, course, release, version):
    result = read_release(credential=credential, course=course, release=release)
    if result is None:
        return None
    for lesson in result["sessions"]:
        if type(version) is UUID and lesson["version"] == version:
            return lesson
    return _refuse("not found")


def read_collection(*, credential, course, release):
    result = _project(credential, course, release, collection=True)
    return result["readings"] if result else None
