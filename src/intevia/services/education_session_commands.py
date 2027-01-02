"""Qualify Circle decisions and confirm exact Session erasures and Course Releases."""

from dataclasses import asdict, dataclass, replace
from uuid import UUID

from django.core.signing import BadSignature, Signer
from django.db import IntegrityError, connection, transaction
from django.db.models import Q

from core import models
from src.intevia.services import education_authority as allocation, education_delivery_mode as mode
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import (
    CourseRefused, Scope, lock_scope, qualify, require,
)
from src.intevia.services.education_curriculum_commands import _digest, _owned
from src.intevia.services.education_releases import (
    Reading, ReleaseConflict, _seal_authority, _store_clearance, _store_collection, seal_release,
)
from src.intevia.services.education_sessions import SessionConflict, SessionSource, normal_uuid, record_session
from src.intevia.services.library_document_reads import admitted_document_links
from src.intevia.services.text_display import _Links, _blocks


@dataclass(frozen=True)
class Heads:
    course: UUID
    release: UUID | None
    collection: UUID | None


@dataclass(frozen=True)
class Selection:
    version: UUID
    tip: UUID


@dataclass(frozen=True)
class Lesson:
    session: UUID
    version: UUID
    number: int
    tip: UUID
    source: SessionSource
    authors: tuple[UUID, ...]
    actor: UUID
    composer: UUID | None
    enterer: UUID


@dataclass(frozen=True)
class Proposal:
    course: UUID
    definition: str
    definition_number: int
    title: str
    description: str
    objectives: str
    audience: str
    delivery_mode: str
    educator: UUID | None
    grammar: str
    evaluation_purpose: str
    collection: UUID
    readings: tuple
    sessions: tuple[Lesson, ...]
    previous: UUID | None
    number: int
    confirmation: str
    places: allocation.Places | None
    offer_dates: tuple


def _id(value, optional=False):
    return normal_uuid(value, CourseRefused, optional=optional)


def _words(text):
    return type(text) is str and bool(text.strip()) and "\x00" not in text


def _locked(scope, heads, request, reason, *, operation, clearing=False):
    require(operation in ("LIST", "SAVE", "SEAL", "ERASE"))
    require(isinstance(scope, Scope) and type(heads) is Heads and (clearing or _words(reason)))
    scope = replace(scope, circle=_id(scope.circle), organisation=_id(scope.organisation), identity=_id(scope.identity))
    request = _id(request)
    course = _id(heads.course)
    lo, actor, circle = lock_scope(scope)
    proof = qualify("default", lo, actor, circle)
    placement = models.CoursePlacement.objects.filter(
        course__course_id=course, introduced_in__curriculum__organisation=lo).first()
    require(placement)
    models.Curriculum.objects.select_for_update().get(pk=placement.introduced_in.curriculum_id)
    models.CoursePlacement.objects.select_for_update().get(pk=placement.pk)
    current = _owned(placement.introduced_in.curriculum, circle)
    require(current.entries.filter(placement=placement).exists())
    models.Course.objects.select_for_update().get(pk=placement.course_id)

    if operation == "SEAL":
        mode.office("default", placement, actor, circle, database_now())
    if clearing:
        _clear_office(placement, actor, circle)
        require(_words(reason) and len(reason) <= 999, "Give a reason of up to 999 characters.")

    # Editing one Session does not depend on an unrelated list or Release.
    revision = expected = retry = previous = collection = None
    list_retry = False
    if operation != "SAVE":
        collection = _id(heads.collection, True)
        revision = models.CourseCollectionRevision.objects.select_for_update().filter(
            placement=placement).order_by("-number").first()
        list_retry = (operation == "LIST" and revision is not None
                      and revision.actor_id == actor.pk and revision.request == request)
        current_list = revision.predecessor if list_retry else revision
        require((current_list.reference if current_list else None) == collection, "The Collection has changed.")

    used = dict(actor=actor, request=request)
    if operation in ("SEAL", "ERASE"):
        previous = _id(heads.release, True)
        last = models.CourseRelease.objects.select_for_update().filter(
            placement=placement).order_by("-number").first()
        if operation == "SEAL" and last and last.actor_id == actor.pk and last.request == request:
            retry = last
        expected = retry.predecessor if retry else last
        require((expected.reference if expected else None) == previous, "The Release has changed.")

    if operation in ("LIST", "SEAL"):
        require(not models.SessionAct.objects.filter(**used).exists())
    require(list_retry or not models.CourseCollectionRevision.objects.filter(**used).exists(),
            "This reading-list request is no longer current.")
    require(retry or not models.CourseRelease.objects.filter(**used).exists(),
            "This Release request is no longer current.")
    # A Course elsewhere in the Curriculum cannot change this composition.
    basis = _digest([course, placement.pk, actor.identity_id, actor.access_epoch,
                     proof, previous, collection, request, reason])
    fields = dict(actor_id=actor.pk, enterer_id=actor.pk, composer_id=None, request=request,
                  authority=f"{proof}:{basis}", reason=reason, clock=database_now, placement_id=placement.pk)
    return lo, actor, circle, proof, placement, revision, expected, retry, fields


def _check_signature(signature, digest, confirmed, csrf_checked):
    require(confirmed is True and csrf_checked is True and type(signature) is str, "Confirm this change.")
    try:
        require(_signer().unsign(signature) == digest, "Review the exact change again.")
    except BadSignature as error:
        raise CourseRefused("Review the exact change again.") from error


def _signer():
    return Signer(salt="intevia.education.session-confirmation.v1")


def _session(placement, fields, session, previous, target, kind):
    session, previous, target = _id(session), _id(previous, True), _id(target, True)
    root = models.CourseSession.objects.select_for_update().filter(
        session_uuid=session, placement=placement).first()
    acts = models.SessionAct.objects
    tip = acts.filter(session=root).order_by("-sequence").first() if root else None
    retry = acts.filter(actor_id=fields["actor_id"], request=fields["request"]).first()
    if retry:
        require(retry.kind == kind and retry.session_id == getattr(root, "pk", None) and retry == tip,
                "The Session has changed.")
        tip = retry.previous
    require((tip.reference if tip else None) == previous, "The Session has changed.")
    saves = acts.filter(session=root, kind="SAVE")
    if retry:
        saves = saves.filter(sequence__lt=retry.sequence)
    if kind == "SAVE":
        bound = saves.order_by("-version_number").first()
        require((bound.reference if bound else None) == target, "Check the previous Session Version.")
    else:
        bound = saves.filter(reference=target).first()
        require(bound and (retry or (hasattr(bound, "body") and not bound.targeting_acts.filter(
            kind__in=("RETAIN", "ERASE")).exists())), "This Session Version must be kept or is unavailable.")
    fields.update(session_uuid=session, previous=previous, target=target, kind=kind)
    return bound


def _credits(bound, authors, none_survives):
    require(isinstance(authors, (list, tuple)) and authors and isinstance(none_survives, (list, tuple)))
    credited = tuple(_id(person) for person in authors)
    dropped = {}
    for entry in none_survives:
        require(isinstance(entry, (list, tuple)) and len(entry) == 2 and _words(entry[1]),
                "Give a reason for each contribution that no longer survives.")
        person = _id(entry[0])
        require(person not in dropped)
        dropped[person] = entry[1]
    prior = set(bound.credits.filter(survives=True).values_list("person__identity_id", flat=True)) if bound else set()
    require(len(set(credited)) == len(credited) and prior - set(credited) == dropped.keys(),
            "Keep each earlier author or explain why none of their work survives.")
    from core.demonstration import made_up_ids
    people = dict(models.Identity.objects.exclude(pk__in=made_up_ids()).filter(identity_id__in=set(credited) | dropped.keys()).values_list(
        "identity_id", "pk"))
    require(len(people) == len(credited) + len(dropped), "Check each contributor.")
    return tuple(people[key] for key in credited), tuple((people[key], why) for key, why in dropped.items())


@transaction.atomic
def save_session(*, scope, heads, session, previous, target, request, reason, source, authors,
                 none_survives=(), source_release=None, permission_reference=""):
    lo, actor, circle, proof, place, _, _, _, fields = _locked(scope, heads, request, reason, operation="SAVE")
    require(type(source) is SessionSource and all(type(v) is str and "\x00" not in v for v in asdict(source).values()))
    require(all(_words(v) for v in (source.title, source.objective, source.teaching_text, source.evidence_expected)),
            "Complete the Session and state what evidence is expected.")
    # Derivation is not enabled in v1.0. Do not let a submitted pair grant a reuse right.
    require(source_release is None and permission_reference == "", "A new source Release cannot be assigned here.")
    bound = _session(place, fields, session, previous, target, "SAVE")
    credited, omissions = _credits(bound, authors, none_survives)
    fields["composer_id"] = actor.pk
    try:
        receipt = record_session(**fields, source=source, authors=credited, none_survives=omissions)
    except (SessionConflict, ReleaseConflict) as error:
        raise CourseRefused(str(error)) from error
    require(qualify("default", lo, actor, circle) == proof)
    return receipt


def _erasure(scope, heads, session, previous, target, request, reason, confirmation):
    lo, actor, circle, proof, place, _, _, _, fields = _locked(scope, heads, request, reason, operation="ERASE")
    _session(place, fields, session, previous, target, "ERASE")
    digest = _digest(["ERASE", fields["authority"], fields["session_uuid"], fields["previous"], fields["target"]])
    if confirmation is None:
        token = _signer().sign(digest)
        require(qualify("default", lo, actor, circle) == proof)
        return token
    _check_signature(confirmation[0], digest, *confirmation[1:])
    try:
        receipt = record_session(**fields)
    except (SessionConflict, ReleaseConflict) as error:
        raise CourseRefused(str(error)) from error
    require(qualify("default", lo, actor, circle) == proof)
    return receipt


@transaction.atomic
def prepare_session_erasure(*, scope, heads, session, previous, target, request, reason):
    return _erasure(scope, heads, session, previous, target, request, reason, None)


@transaction.atomic
def erase_session_version(*, scope, heads, session, previous, target, request, reason,
                          confirmation, confirmed, csrf_checked):
    return _erasure(scope, heads, session, previous, target, request, reason,
                    (confirmation, confirmed, csrf_checked))


def _check_readings(lo, credential, readings, texts, *, refusal="Replace unavailable readings before sealing."):
    targets = {(key, None) for key, _, _ in readings}
    for text in texts:
        decisions = {}
        links = _Links(public=False, decisions=decisions, teaching=True)
        for _ in _blocks(text.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff"), links):
            pass
        require(all(value is not None for value in decisions.values()), "Check the links before sealing.")
        targets.update(links.targets - {(None, None)})
    if targets:
        keys = {key for key, _ in targets}
        allowed = models.LibraryDocument.objects.filter(
            Q(organisation=lo) | Q(organisation__platform_root=True), document_key__in=keys)
        require(allowed.count() == len(keys) and admitted_document_links(targets, credential=credential, listed_only=True) == targets,
                refusal)


@transaction.atomic
def save_reading_list(*, scope, heads, readings, request, reason):
    """Save an ordered Collection against its current head under the owning Circle's authority."""
    lo, actor, circle, proof, _, _, _, _, fields = _locked(scope, heads, request, reason, operation="LIST")
    require(isinstance(readings, (tuple, list)), "Check the reading list.")
    items = []
    for item in readings:
        require(type(item) is Reading and item.level in ("REQUIRED", "RECOMMENDED"), "Check the reading.")
        try:
            document = _id(item.document)
        except CourseRefused:
            raise CourseRefused("Document unavailable.") from None
        require(item.interest is None or (type(item.interest) is str and item.interest in ("AUTHOR", "WITHDRAW")),
                "Check the declaration.")
        items.append(Reading(document, item.level, _id(item.session, True), item.interest))
    _check_readings(lo, actor.credential, [(item.document, item.level, item.session) for item in items],
                    (), refusal="Document unavailable.")
    require(len({item.document for item in items}) == len(items), "Choose each document once.")
    fields["composer_id"] = actor.pk
    try:
        receipt = _store_collection(**fields, previous=heads.collection, readings=items, declarer=actor)
    except ReleaseConflict as error:
        raise CourseRefused(str(error)) from error
    require(qualify("default", lo, actor, circle) == proof)
    return receipt


def _clear_office(placement, actor, circle):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.edu_clear_office(%s,%s,public.intevia_clock_statement())",
                       [placement.pk, actor.pk])
        require(cursor.fetchone()[0] == circle.circle_uuid, "Only the owning Circle’s Coordinator can clear this.")


@transaction.atomic
def clear_reading_declaration(*, scope, heads, document, declarer, request, reason):
    """Record one reasoned removal by the current owning Circle’s Coordinator on a new Collection revision."""
    lo, actor, circle, proof, place, latest, _, _, fields = _locked(
        scope, heads, request, reason, operation="LIST", clearing=True)
    document, declarer = _id(document), _id(declarer)
    require(declarer != actor.identity_id, "Withdraw your own declaration instead.")
    require(latest is not None)
    previous = latest.predecessor if latest.reference != _id(heads.collection, True) else latest
    require(previous is not None and previous.reference == _id(heads.collection))
    fields["composer_id"] = actor.pk
    try:
        receipt = _store_clearance(**fields, previous=previous, document=document, declarer=declarer,
                                   circle=circle.circle_uuid)
    except ReleaseConflict as error:
        raise CourseRefused(str(error)) from error
    except IntegrityError as error:
        if getattr(getattr(error.__cause__, "diag", None), "constraint_name", None) != "edu_col_clear":
            raise
        raise CourseRefused("The declaration could not be cleared.") from error
    _clear_office(place, actor, circle)
    require(qualify("default", lo, actor, circle) == proof)
    return receipt


def _composition(place, revision, definition, versions, retry):
    require(revision and _words(definition) and isinstance(versions, (list, tuple)) and versions,
            "Choose the definition, reading list and Sessions.")
    require(all(type(item) is Selection for item in versions))
    selected = tuple(Selection(_id(item.version), _id(item.tip)) for item in versions)
    keys = tuple(item.version for item in selected)
    acts = models.SessionAct.objects
    chosen = acts.filter(reference__in=keys, kind="SAVE", session__placement=place)
    ids = set(chosen.values_list("session_id", flat=True))
    require(len(ids) == len(selected), "Choose one exact version of each selected Session.")
    list(models.CourseSession.objects.select_for_update().filter(placement=place, pk__in=ids).order_by("pk"))
    course = models.CourseVersion.objects.select_for_update().filter(
        course_id=place.course_id, lineage_reference=definition).first()
    require(course and models.CourseVersionDetail.objects.filter(placement=place, version=course).exists(),
            "Check the Course definition and its detail.")
    rows = {row.reference: row for row in chosen.select_for_update(of=("self",)).select_related(
        "session", "body", "actor", "enterer", "composer").prefetch_related(
            "credits__person").order_by("session_id", "pk")}
    readings = tuple(revision.items.order_by("position").values_list("document_id", "level", "session__session_uuid"))
    require(len(readings) == revision.size)
    items, texts = [], [course.course_description, course.course_learning_objectives, course.detail.audience]
    for item in selected:
        row = rows[item.version]
        tip = acts.filter(session_id=row.session_id).order_by("-sequence").first()
        if retry and tip.kind == "RETAIN" and tip.target_id == row.pk and tip.authority == retry.authority:
            tip = tip.previous
        require(tip and tip.reference == item.tip, "The Session has changed.")
        require(hasattr(row, "body") and _words(row.body.evidence_expected), "Check the Session text and evidence.")
        require(row.source_release is None and not row.permission_reference, "Check the source permission.")
        credits = tuple(sorted(c.person.identity_id for c in row.credits.all() if c.survives))
        require(credits, "Check the Session authors.")
        source = SessionSource(**{name: getattr(row.body, name) for name in SessionSource.__dataclass_fields__})
        texts.extend(asdict(source).values())
        items.append(Lesson(row.session.session_uuid, row.reference, row.version_number, item.tip, source, credits,
                            row.actor.identity_id, row.composer.identity_id if row.composer_id else None,
                            row.enterer.identity_id))
    included = {lesson.session for lesson in items}
    require(all(session is None or session in included for _, _, session in readings),
            "A reading names a Session outside the proposed Release.")
    return course, readings, tuple(items), texts


def _release(scope, heads, definition, versions, request, reason, confirmation,
             opens_on, available_until):
    lo, actor, circle, proof, place, revision, previous, retry, fields = _locked(
        scope, heads, request, reason, operation="SEAL")
    course, readings, items, texts = _composition(place, revision, definition, versions, retry)
    context = mode.release_context("default", place, actor, course.detail)
    dates = mode.availability(course.detail, opens_on, available_until)
    _check_readings(lo, actor.credential, readings, texts)
    number = previous.number + 1 if previous else 1
    predecessor = previous.reference if previous else None
    digest = _digest(["SEAL", fields["authority"], context, definition, revision.reference, readings, number,
                      [(row.version, row.tip) for row in items]])
    fields["authority"] += ":" + digest
    if retry:
        require(retry.authority == _seal_authority(fields["authority"], context),
                "This request already records another composition.")
    # Keep composition identity stable on replay. Bind the first confirmation
    # separately to the count, current authority, head and entitlement.
    places = None if retry else allocation.project_locked(
        lo, actor, circle, place.introduced_in.curriculum, course.course.course_id, "RELEASE", database_now())
    # Sign the actual terms shown. Preserve existing undated led confirmations.
    terms = "|" + "|".join(str(item or "") for item in dates) if any(dates) else ""
    composition = digest + terms
    signed = composition if retry else composition + "." + _digest(vars(places))
    if confirmation is None:
        proposal = Proposal(course.course.course_id, definition, course.version_number, course.course_name,
                        course.course_description, course.course_learning_objectives, course.detail.audience,
                        course.detail.delivery_mode,
                        course.detail.educator.identity_id if course.detail.educator_id else None,
                        course.detail.grammar, course.detail.evaluation_purpose,
                        revision.reference, readings, items, predecessor, number, _signer().sign(signed), places, dates)
        require(qualify("default", lo, actor, circle) == proof)
        require(mode.release_context("default", place, actor, course.detail) == context)
        return proposal
    if retry and type(confirmation[0]) is str:
        try:
            original = _signer().unsign(confirmation[0])
        except BadSignature as error:
            raise CourseRefused("Review the exact change again.") from error
        mode.check_offer(original.partition(".")[0] == composition, "Review the exact change again.")
        signed = original
    _check_signature(confirmation[0], signed, *confirmation[1:])
    if not retry:
        require(not places.refusal, places.refusal)
        # A later outside reader cannot provision the Circle's board. The actual
        # sealer is present and qualified here. Provision and seal commit together.
        from .education_questions import prepare_board
        prepare_board(lo, actor, circle, _id(request))
    try:
        receipt = seal_release(**fields, reviewed_places=places, reviewed_context=context,
                               opens_on=opens_on, available_until=available_until,
                               definition_id=course.pk, collection=revision.reference,
                               versions=tuple(row.version for row in items), previous=predecessor)
    except (SessionConflict, ReleaseConflict) as error:
        raise CourseRefused(str(error)) from error
    require(qualify("default", lo, actor, circle) == proof)
    return receipt


@transaction.atomic
def prepare_release(*, scope, heads, definition, versions, request, reason, opens_on=None, available_until=None):
    return _release(scope, heads, definition, versions, request, reason, None, opens_on, available_until)


@transaction.atomic
def confirm_release(*, scope, heads, definition, versions, request, reason, confirmation, confirmed, csrf_checked,
                    opens_on=None, available_until=None):
    return _release(scope, heads, definition, versions, request, reason, (confirmation, confirmed, csrf_checked),
                    opens_on, available_until)
