"""Save, preview and publish an exact Library document version and its declaration."""

from dataclasses import dataclass, replace
from datetime import datetime
import json
from hashlib import sha256
from uuid import UUID, uuid4

from django.contrib.auth.models import User
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import Error, connection, transaction

from core import models
from core.root_publication_contract import DECLARATION_REQUIRED, DECLARATION_NEXT_STEP
from src.intevia.services import _draft_snapshot
from src.intevia.services import library_how_pages
from src.intevia.services.contribution_authority import ContributionAuthority, NotAuthorised
from src.intevia.services.library_service import LibraryService, LibraryServiceError
from src.intevia.services.clock import database_now
from src.intevia.services.person_names import shown_name, shown_name_sql
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism

AUTHOR_DECLARATION = "I declare my authorship of this exact version and confirm I am its sole author."
SHARING_DECLARATION = "I confirm I may share this exact version with the members of this organisation."
PUBLIC_SHARING_DECLARATION = "I confirm I may share this exact version publicly."
# For a version that builds on another person's words. It names nobody: the record of the versions says who they are.
FOLLOWING_DECLARATION = ("I declare that I wrote this exact version from the version before it, which holds another person's words, "
                         "with the leave that the author of the document gave.")
DECLARATIONS = {"OWN": AUTHOR_DECLARATION, "SHARED": SHARING_DECLARATION}
ORGANISATION, AUTHOR = "ORGANISATION", "AUTHOR"
RESERVED_DOCUMENT_SEGMENTS = frozenset({"v", "page", "leaf", "contents", "note"})
CORRECTION = "Only the member who added this document can publish a correction. You can publish a new document instead."
_UNAVAILABLE = "This version is unavailable to you in this organisation."
_AUTHORITY = "You need the current Organisation Coordinator role, or the Founder Steward role at INTEVIA."
_STALE = "The current version or its publishing details have changed."
_CAUSES = {
    "KEY_REQUIRED": "The document needs a permanent address.",
    "HOME_IMMUTABLE": "The document must stay in its original home.",
    "RESOURCE_REQUIRED": "The underlying Library record is missing.",
    "RESOURCE_KIND_CONFLICT": "A document cannot also be a Policy or a law.",
    "PRIOR_PUBLICATION": "A previously published Library record cannot become a new document.",
    "CIRCLE_ORGANISATION": "Choose a Circle in this organisation.",
    "HOME_REQUIRED": "The document has no recorded home.",
    "VERSION_REQUIRED": "The document version is missing.",
    "VERSION_HOME": "That version belongs to another document or organisation.",
    "VERSION_REASSIGNED": "A version cannot move to another document.",
    "EMPTY_HOME": "The document needs its first version.",
    "INCOMPLETE_HOME": "Some versions have no document details.",
    "GRAMMAR_REQUIRED": "Choose a supported document format.",
    "TITLE_REQUIRED": "Enter a title.",
    "CREDIT_REQUIRED": "Say who wrote the document.",
    "SOURCE_REQUIRED": "Say where the document came from.",
    "DIGEST_MISMATCH": "The text or its details differ from the recorded version.",
    "DETAIL_IMMUTABLE": "Saved details cannot change. Save a new version.",
    "DETAIL_REQUIRED": "The version needs its title, author credit and source.",
    "TEXT_IMMUTABLE": "Saved text cannot change. Save a new version.",
    "REQUIRES_READ_COMMITTED": "The current database settings cannot safely record this document.",
    "PREDECESSOR_AUTHOR_REQUIRED": "The preceding version was added by another member or has no declaration. " + CORRECTION,
    "AUTHOR_DECLARATION_REQUIRED": "Confirm the declaration for this version and the work you are adding.",
    "AUTHOR_AUTHORITY_CHANGED": "Your authority changed while saving the declaration.",
    "PUBLICATION_AUTHORITY": "The member who added this version needs authority to publish it.",
    "PUBLISHER_NAME_REQUIRED": "Set your display name before publishing this document.",
    "PUBLICATION_AUTHORITY_CHANGED": "Your authority changed while publishing.",
    "ROOT_DECLARATION_REQUIRED": DECLARATION_REQUIRED,
    "AUDIENCE_DECLARATION_REQUIRED": "Review a new version and confirm that you may share it publicly.",
    "ROOT_DECLARATION_SCOPE": "The standing declaration belongs to INTEVIA alone.",
    "PUBLICATION_PAIR_REQUIRED": "The acceptance and publication must agree.",
    "PUBLICATION_FACT_REQUIRED": "The publication needs both its acceptance and its publication record.",
    "EXACT_TRANSITION_REQUIRED": "The publication does not match the change to this exact version.",
    "KEEPER_AUTHOR": "Only the author of this document can say who looks after it, while they are a member here.",
    "KEEPER_SHARED": "This is somebody else's work. It stays with the member who added it.",
    "KEEPER_SETTLED": "Another member has written a version of this document, so the organisation goes on looking after it.",
    "TRANSACTION_DATABASE_ASSIGNED": "Only the database can mark which changes belong together.",
}


# INTEVIA's own guides take each version from an adopted release (guide_release). A version by hand would stop the next one.
GUIDES = frozenset(library_how_pages.PAGES) | frozenset(library_how_pages.RELEASE_PAGES)


class DocumentRefused(ValueError):
    """Explain why a document request failed, its effect and what the person can do next."""
    def __init__(self, code, cause, next_step="Open the Library and check the latest version.", *, uncertain=False):
        """Keep the code, the cause and the next step, and write the message. It says that nothing was changed,
        unless ``uncertain`` is true: then it asks the person to check. Which of the two is true is for the caller
        to know."""
        self.code = code
        self.cause = cause
        self.next_step = next_step
        outcome = ("Check whether your change was recorded before trying again." if uncertain
                   else "This attempt made no change.")
        support = "" if next_step == DECLARATION_NEXT_STEP else " If you still need help, ask INTEVIA Support."
        super().__init__(f"The Library could not complete your request. {cause} {outcome} {next_step}{support}")


def _known_refusal(reason):
    if reason == "ROOT_DECLARATION_REQUIRED":
        return DocumentRefused("LIBRARY_DOCUMENT_" + reason, _CAUSES[reason], DECLARATION_NEXT_STEP)
    return DocumentRefused("LIBRARY_DOCUMENT_" + reason, _CAUSES[reason])


def _refuse(reason):
    raise _known_refusal(reason)


def _failure(error):
    driver = error.__cause__
    diag = getattr(driver, "diag", None)
    primary = getattr(diag, "message_primary", "") or ""
    state = getattr(driver, "sqlstate", None) or getattr(driver, "pgcode", None)
    reason = primary.removeprefix("LIBRARY_DOCUMENT_")
    if reason in _CAUSES:
        return _known_refusal(reason)
    if state in ("P0002", "23503"):
        return DocumentRefused("MISSING_RECORD", "A required version, home or declaration is missing.")
    if state == "23505":
        if "document_key" in (getattr(diag, "constraint_name", "") or ""):
            return DocumentRefused("DUPLICATE_KEY", "This permanent address is already in use.",
                                   "Start a new document to get a fresh address.")
        return DocumentRefused("CONFLICT", "This request or version already has a record.")
    if state == "23514":
        return DocumentRefused("PROTECTED", "A protected Library record cannot be changed this way.")
    return DocumentRefused("UNCONFIRMED", "The Library could not confirm the result.", uncertain=True)


@dataclass(frozen=True)
class Draft:
    """Hold the proposed text, credit, source, declaration and optional Circle."""
    title: str
    author_credit: str = ""
    source: str = ""
    content: str = ""
    declaration: str = ""
    owning_circle_id: int | None = None
    declaration_kind: str = "OWN"


@dataclass(frozen=True)
class Preview:
    """Bind an exact saved version to its author, publishing authority and intended audience."""
    document_key: UUID
    version_id: int
    version_number: int
    digest: str
    organism_uuid: UUID
    actor_uuid: UUID
    actor_epoch: int
    authority: str
    audience: str
    root_declaration_id: int | None
    draft: Draft
    grammar: str


@dataclass(frozen=True)
class Receipt:
    """Identify the accepted and published version, its paired facts and the original receipt time."""
    operation_uuid: UUID
    document_key: UUID
    version_id: int
    acceptance: UUID
    publication: UUID
    received_at: datetime


def document_address(document_key):
    """Return the organisation-independent relative address for a permanent document key."""
    if type(document_key) is not UUID:
        _refuse("KEY_REQUIRED")
    return f"documents/{document_key}/"


def find_document(document_key, *, admitted=None):
    """Return the document within the admitted set or None for an unavailable or failed lookup."""
    if type(document_key) is not UUID or admitted is None:
        return None
    try:
        return admitted.filter(document_key=document_key).first()
    except Error:
        return None


def _query(statement, params=()):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall() if cursor.description else []


class _Inactive(Exception):
    pass


@dataclass(frozen=True)
class _Act:
    actor: models.Identity
    home: models.LivingOrganism
    received: datetime
    source: str
    reference: str
    declaration_id: int | None


def _begin(credential, organism_uuid, root):
    if (not isinstance(credential, User) or not credential.pk or not credential.is_active
            or credential._state.db != "default" or type(organism_uuid) is not UUID or type(root) is not bool):
        raise _Inactive
    received = _query("SELECT public.intevia_clock_statement()")[0][0]
    actor = _lock_actor(database_alias="default", credential=credential, unavailable=_Inactive)
    if not models.LivingOrganism.objects.filter(organism_id=organism_uuid).exists():
        raise _Inactive
    _lock_registered_organism("default", organism_uuid)
    lo = _draft_snapshot.rows(models.LivingOrganism.objects, no_key=True).get(organism_id=organism_uuid)
    if lo.platform_root != root:
        raise _Inactive
    return _authority(actor, lo, received)


def _authority(actor, lo, received):
    root = lo.platform_root
    source, reference, current, founder, still_founder = _query("""
        SELECT basis::text, 'lib-document:' || basis::text,
               public.lib_document_source(%s,%s,cut,cut)::text,
               CASE WHEN %s THEN public.r_founder_office(%s,%s,%s,%s) END,
               CASE WHEN %s THEN public.r_founder_office(%s,%s,cut,cut) END
        FROM (SELECT public.lib_document_source(%s,%s,%s,%s) AS basis,
                     public.intevia_clock_statement() AS cut) AS authority_row
    """, [lo.pk, actor.pk, root, lo.pk, actor.pk, received, received,
          root, lo.pk, actor.pk, lo.pk, actor.pk, received, received])[0]
    if not source or source != current or (root and founder != still_founder):
        raise _Inactive
    declaration_id = None
    if root and founder:
        declaration_id = models.RootPublicationDeclaration.objects.filter(
            living_organism=lo, actor=actor, effective_at__lte=received, recorded_at__lte=received,
        ).values_list("pk", flat=True).first()
    return _Act(actor, lo, received, source, reference, declaration_id)


def may_add_document(*, credential, organism_uuid, root):
    try:
        with transaction.atomic():
            _begin(credential, organism_uuid, root)
    except _Inactive:
        return False
    return True


def keeping(document_key, reader=None):
    # Who looks after a document, who wrote it, and what the reader may choose. Nothing is locked.
    rows = _query(f"""
        SELECT public.lib_document_keeper(d.resource_id), wrote.person, {shown_name_sql("wrote.person")},
               EXISTS (SELECT FROM public.core_librarydocumentkeeper k WHERE k.document_id=d.resource_id),
               public.lib_document_others(d.resource_id, wrote.person, NULL),
               claim.declaration_kind
          FROM public.core_librarydocument d JOIN public.core_libraryresource r ON r.id=d.resource_id
          CROSS JOIN LATERAL (SELECT public.lib_document_author(d.resource_id) AS person) wrote
          LEFT JOIN public.core_libdocumentauthorclaim claim ON claim.version_id=r.current_version_id
         WHERE d.document_key=%s
    """, [document_key])
    if not rows:
        return None
    keeper, author, name, asked, others, kind = rows[0]
    own = author is not None and author == reader and kind == "OWN" and document_key not in GUIDES
    return dict(keeper=keeper, author=author, author_name=name, asked=asked, others=others, chooses=own and not others)


def begun_by(document_key):
    return shown_name(models.LibraryDocument.objects.values_list("resource__current_version__created_by_id", flat=True).get(document_key=document_key))


def office_names(organism_uuid):
    # Whoever holds the office that writes the next version of what the organisation looks after.
    return [name for name, in _query(f"""
        SELECT {shown_name_sql("m.identity_id")} FROM public.core_organismmembership m
          JOIN public.core_livingorganism lo ON lo.id=m.living_organism_id AND lo.organism_id=%s
         WHERE public.lib_document_source(lo.id,m.identity_id,public.intevia_clock_statement(),public.intevia_clock_statement())->>'route'='COORDINATOR_ROUTE'
         ORDER BY m.id""", [organism_uuid])]


def _others(resource_id, person, before=None):
    return _query("SELECT public.lib_document_others(%s,%s,%s)", [resource_id, person, before])[0][0]


def own_declaration(document_key, person):
    others = document_key is not None and models.LibraryResourceVersion.objects.filter(
        resource__document__document_key=document_key).exclude(created_by_id=person).exists()
    return FOLLOWING_DECLARATION if others else AUTHOR_DECLARATION


def _keep(person, resource_id, keeper):
    if keeper not in (ORGANISATION, AUTHOR):
        raise DocumentRefused("REQUEST", "Choose who looks after this document.")
    newest = models.LibraryDocumentKeeper.objects.filter(document_id=resource_id).order_by("-pk").first()
    if newest is None or newest.keeper != keeper:
        models.LibraryDocumentKeeper.objects.create(document_id=resource_id, keeper=keeper, chosen_by=person, chosen_at=database_now())
        if keeper == ORGANISATION:
            from src.intevia.services import information_requests
            information_requests.close(resource_id)


def choose_keeper(*, credential, document_key, keeper):
    # The author's own choice from the document's page. It needs no office: an author who has handed the office on can
    # still let the organisation look after what they wrote.
    try:
        with transaction.atomic():
            actor = _lock_actor(database_alias="default", credential=credential, unavailable=_Inactive)
            found = models.LibraryDocument.objects.filter(document_key=document_key).first()
            if found is None or document_key in GUIDES:
                raise _Inactive
            _draft_snapshot.rows(models.LibraryResource.objects).get(pk=found.pk)
            _keep(actor, found.pk, keeper)
    except _Inactive:
        raise DocumentRefused("UNAVAILABLE", _UNAVAILABLE) from None
    except Error as error:
        raise _failure(error) from None


def next_version(*, credential, organism_uuid, root, document_key):
    # What a publisher can do now with a published document: begin its next version, or go on with their draft of it.
    # None for everybody else.
    # Ask the database first whether this person may write here. No reader waits for the locks of a publisher.
    if document_key in GUIDES or not _query("""
        SELECT 1 FROM public.core_librarydocument d
          JOIN public.core_livingorganism lo ON lo.id=d.organisation_id AND lo.organism_id=%s
          JOIN public.core_libraryresource r ON r.id=d.resource_id
          JOIN public.core_libraryresourceversion v ON v.id=r.current_version_id
          JOIN public.core_identity i ON i.credential_id=%s
         WHERE d.document_key=%s AND (v.created_by_id=i.id OR (public.lib_document_keeper(d.resource_id)='ORGANISATION'
           AND public.lib_document_source(lo.id,i.id,public.intevia_clock_statement(),public.intevia_clock_statement()) IS NOT NULL))
    """, [organism_uuid, credential.pk, document_key]):
        return None
    try:
        with transaction.atomic():
            act = _begin(credential, organism_uuid, root)
            tip = models.LibraryDocument.objects.values_list("resource__current_version_id", flat=True).get(
                document_key=document_key, organisation=act.home)
            resource, _, version, _, _ = _load(act, document_key, tip, following=True)
            in_force = _query("SELECT max(e.number) FROM public.lib_document_editions(%s) e", [resource.pk])[0][0]
            if in_force is None or resource.state not in ("draft", "published"):
                return None
            mine = version.created_by_id == act.actor.pk
            return dict(number=in_force + 1, in_force=in_force, version_id=version.pk,
                        draft=version.version_number if resource.state == "draft" and mine else None, saved_at=version.created_at,
                        begun_by=shown_name(version.created_by_id) if resource.state == "draft" and not mine else None)
    except (_Inactive, DocumentRefused, ObjectDoesNotExist, Error):
        return None


class _DocumentAuthority(ContributionAuthority):
    def __init__(self, act, command, target):
        self.act, self.command, self.target = act, command, target

    def evaluate(self, *, identity, action, target, timestamp):
        act = self.act
        if (identity is not act.actor.credential or action != self.command or timestamp != act.received
                or type(target) is not type(self.target) or target != self.target
                or (isinstance(target, models.LibraryResource)
                    and (target.resource_id != self.target.resource_id
                         or target.current_version_id != self.target.current_version_id))):
            raise _Inactive
        return act.actor, act.reference


def _service(act, command, target):
    return LibraryService(authority=_DocumentAuthority(act, command, target))


def sharing_declaration(root):
    return PUBLIC_SHARING_DECLARATION if root else SHARING_DECLARATION


def _claim(version_id):
    rows = _query("SELECT author_id, digest, declaration, declaration_kind FROM public.core_libdocumentauthorclaim "
                  "WHERE version_id=%s", [version_id])
    if not rows:
        raise DocumentRefused("MISSING_CLAIM", "The saved version has no author declaration.",
                              "Ask support to check the record or start a new document.")
    return rows[0]


def _load(act, key, version_id, *, following=False):
    # With ``following``, for the next version alone: where the organisation looks after the document and its newest version is
    # another writer's unpublished draft, the words given are those of the version that readers have. The draft stays unread.
    doc = find_document(key, admitted=models.LibraryDocument.objects.filter(organisation=act.home))
    if not doc or type(version_id) is not int or not 0 < version_id < 2**63:
        raise DocumentRefused("UNAVAILABLE", _UNAVAILABLE)
    resource = _draft_snapshot.rows(models.LibraryResource.objects).get(pk=doc.pk)
    version = _draft_snapshot.rows(models.LibraryResourceVersion.objects).filter(
        pk=version_id, resource=resource,
    ).first()
    if version is None:
        raise DocumentRefused("UNAVAILABLE", _UNAVAILABLE)
    author, digest, declaration, kind = _claim(version_id)
    words = version
    if author != act.actor.pk or version.created_by_id != act.actor.pk:
        root_exception = json.loads(act.source).get("route") == "ROOT_EXCEPTION"
        published = _query("SELECT e.version_id FROM public.lib_document_editions(%s) e ORDER BY e.number DESC", [doc.pk])
        if (author != version.created_by_id or root_exception or not published
                or _query("SELECT public.lib_document_keeper(%s)", [doc.pk])[0][0] != ORGANISATION
                or not (following or (version_id,) in published)):
            raise DocumentRefused("AUTHOR_ONLY", CORRECTION, "Choose Add a document.")
        if (version_id,) not in published:
            words = models.LibraryResourceVersion.objects.get(pk=published[0][0])
            _, digest, declaration, kind = _claim(words.pk)
    detail = models.LibraryDocumentVersion.objects.filter(document=doc, version=words).first()
    if not detail:
        _refuse("DETAIL_REQUIRED")
    if digest != detail.digest or digest != detail.compute_digest():
        _refuse("DIGEST_MISMATCH")
    # Keep the exact words on a pre-0155 root version for review, correction and receipt replay.
    if kind not in DECLARATIONS or (declaration != DECLARATIONS[kind] and not (kind == "OWN" and declaration == FOLLOWING_DECLARATION) and not
            (kind == "SHARED" and act.home.platform_root and declaration == PUBLIC_SHARING_DECLARATION)):
        _refuse("AUTHOR_DECLARATION_REQUIRED")
    draft = Draft(detail.title, detail.author_credit, detail.source, words.content,
                  declaration, doc.owning_circle_id, kind)
    return resource, doc, version, detail, draft


def _preview(act, doc, version, detail, draft):
    return Preview(doc.document_key, version.pk, version.version_number, detail.digest,
                   act.home.organism_id, act.actor.identity_id, act.actor.access_epoch,
                   act.source, "Members only",
                   act.declaration_id, draft, detail.grammar)


def _save(act, draft, previous, *, editing=False, seed_key=None):
    follows = previous is not None and _others(previous[1].pk, act.actor.pk)
    if (type(draft) is not Draft or not isinstance(draft.declaration_kind, str)
            or draft.declaration_kind not in DECLARATIONS
            or draft.declaration != (sharing_declaration(json.loads(act.source).get("route") == "ROOT_EXCEPTION")
                                     if draft.declaration_kind == "SHARED" else FOLLOWING_DECLARATION if follows else AUTHOR_DECLARATION)):
        _refuse("AUTHOR_DECLARATION_REQUIRED")
    if draft.declaration_kind == "OWN":
        if not act.actor.display_name.strip():
            _refuse("PUBLISHER_NAME_REQUIRED")
        draft = replace(draft, author_credit=act.actor.display_name, source="The version before it" if follows else "My own work")
    for value, cause in ((draft.title, "TITLE_REQUIRED"), (draft.source, "SOURCE_REQUIRED"),
                         (draft.author_credit, "CREDIT_REQUIRED")):
        if not isinstance(value, str) or not value.strip():
            _refuse(cause)
    if not isinstance(draft.content, str) or not draft.content.replace("\ufeff", "").strip():
        raise DocumentRefused("EMPTY_TEXT", "The document needs some text.", "Enter the text and preview it.")
    circle = draft.owning_circle_id
    if circle is not None and (type(circle) is not int or not 0 < circle < 2**63 or not
            models.Circle.objects.filter(pk=circle, parent_organism=act.home).exists()):
        _refuse("CIRCLE_ORGANISATION")
    if editing and draft == previous[4] and previous[2].created_by_id == act.actor.pk:
        _, doc, version, detail, _ = previous
        return _preview(act, doc, version, detail, draft)
    claim = uuid4()
    args = dict(identity=act.actor.credential, occurred_at=act.received,
                content=draft.content, exact_content=True, evidence_reference=f"document-claim:{claim}")
    if previous is None:
        reference = "document-" + uuid4().hex
        service = _service(act, "create_library_resource", reference)
        resource = service.create_resource(resource_id=reference, **args)
        doc = models.LibraryDocument.objects.create(
            resource=resource, organisation=act.home, owning_circle_id=circle,
            **({"document_key": seed_key} if seed_key else {}),
        )
        version = resource.current_version
    else:
        resource, doc, prior, _, _ = previous
        if circle != doc.owning_circle_id:
            _refuse("HOME_IMMUTABLE")
        service = _service(act, "create_library_resource_version", resource)
        version = service.create_successor_version(resource_id=resource.resource_id, **args)
    version.refresh_from_db()
    detail = models.LibraryDocumentVersion.objects.create(
        document=doc, version=version, title=draft.title, author_credit=draft.author_credit,
        source=draft.source, **({"grammar": previous[3].grammar} if editing else {}),
    )
    # The database made this version's key and digest as it recorded the row. Read back the
    # digest alone: the key stays on its row and is in no statement sent from here.
    detail.digest = models.LibraryDocumentVersion.objects.values_list("digest", flat=True).get(pk=version.pk)
    _query("""
        INSERT INTO public.core_libdocumentauthorclaim
          (claim_uuid, version_id, author_id, actor_epoch, digest, declaration, authority_source, received_at,
           declaration_kind)
        VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s)
    """, [claim, version.pk, act.actor.pk, act.actor.access_epoch, detail.digest,
          draft.declaration, act.source, act.received, draft.declaration_kind])
    return _preview(act, doc, version, detail, draft)


def _fact(act, preview, operation, kind, transition_id=None):
    key = uuid4()
    _query("""
        INSERT INTO public.core_libdocumentpublicationfact
          (fact_uuid, operation_uuid, kind, version_id, organisation_id, actor_id, actor_epoch,
           digest, authority_source, root_declaration_id, transition_id,
           self_accepted, independent_review, received_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,true,false,%s)
    """, [key, operation, kind, preview.version_id, act.home.pk, act.actor.pk,
          act.actor.access_epoch, preview.digest, act.source, act.declaration_id,
          transition_id, act.received])
    return key


def _retry(act, preview, operation):
    rows = _query("""
        SELECT kind, fact_uuid, received_at, version_id, organisation_id, actor_id, actor_epoch,
               digest, authority_source::text, root_declaration_id, self_accepted, independent_review
          FROM public.core_libdocumentpublicationfact WHERE operation_uuid=%s ORDER BY kind
    """, [operation])
    if not rows:
        return None
    expected = (preview.version_id, act.home.pk, act.actor.pk, act.actor.access_epoch,
                preview.digest, act.source, act.declaration_id, True, False)
    if ([row[0] for row in rows] != ["ACCEPTANCE", "PUBLICATION"]
            or rows[0][2] != rows[1][2] or any(row[3:] != expected for row in rows)):
        raise DocumentRefused("INTENT_CONFLICT", "That request already records a different publication.",
                              "Review the current version and start a fresh request.")
    return Receipt(operation, preview.document_key, preview.version_id, rows[0][1], rows[1][1], rows[0][2])


def editions(document_key):
    return _query("""SELECT coalesce(max(e.number),0) FROM public.core_librarydocument d
        CROSS JOIN LATERAL public.lib_document_editions(d.resource_id) e WHERE d.document_key=%s""", [document_key])[0][0]


def published_before(document_key):
    return editions(document_key) > 0


def _publish(act, resource, preview, operation, what_changed=""):
    if act.home.platform_root and json.loads(act.source).get("route") == "ROOT_EXCEPTION" and act.declaration_id is None:
        _refuse("ROOT_DECLARATION_REQUIRED")
    old = _retry(act, preview, operation)
    if old is not None:
        return old
    if resource.current_version_id != preview.version_id or resource.state != "draft":
        raise DocumentRefused("STALE", _STALE)
    if (preview.draft.declaration_kind == "SHARED"
            and preview.draft.declaration != sharing_declaration(json.loads(act.source).get("route") == "ROOT_EXCEPTION")):
        _refuse("AUDIENCE_DECLARATION_REQUIRED")
    acceptance = _fact(act, preview, operation, "ACCEPTANCE")
    service = _service(act, "publish_library_resource", resource)
    step = service.transition_resource(
        identity=act.actor.credential, resource_id=resource.resource_id,
        command="publish_library_resource", evidence_reference=f"document-publication:{operation}",
        occurred_at=act.received,
    )
    with transaction.atomic():
        publication = _fact(act, preview, operation, "PUBLICATION", step.pk)
        if what_changed:
            models.LibraryDocumentChange.objects.create(version_id=preview.version_id, words=what_changed)
        guide = library_how_pages.PAGES.get(preview.document_key)
        old_guide = (act.home.platform_root and act.declaration_id and guide
                and preview.draft == root_guide_draft(guide[0], preview.draft.content)
                and sha256(preview.draft.content.encode("utf-8")).hexdigest() == guide[2]
                and preview.version_number == 1)
        if old_guide or _approved_release_publication(act, preview, operation):
            models.LibraryPublicRelease.objects.create(document_id=resource.pk, version_id=preview.version_id,
                approved_by=act.actor, approved_at=act.received, digest=preview.digest)
    return Receipt(operation, preview.document_key, preview.version_id, acceptance, publication, act.received)


def root_guide_draft(title, content, owning_circle_id=None):
    return Draft(title=title, content=content, author_credit="INTEVIA", source="INTEVIA platform guide",
                 declaration_kind="SHARED", declaration=sharing_declaration(True), owning_circle_id=owning_circle_id)


def _release_refused():
    raise DocumentRefused("SEED_INPUT", "The adopted release or its existing edition could not be checked.",
                          "Check the root, Circle, existing versions and exact adopted sources.")


def _release_homes(act):
    from src.intevia.services.root_circles import INVENTORY
    if (not act.home.platform_root or json.loads(act.source).get("route") != "ROOT_EXCEPTION"
            or not models.LOBirthingSnapshot.objects.filter(living_organism=act.home,
                effective_at__lte=act.received, received_at__lte=act.received, recorded_at__lte=act.received).exists()):
        _release_refused()
    batch = models.RootCircleBatch.objects.filter(living_organism=act.home, effective_at__lte=act.received,
                                                   recorded_at__lte=act.received).first()
    if batch is None or not isinstance(batch.circles, list):
        _release_refused()
    try:
        homes = {item["name"]: UUID(item["circle_uuid"]) for item in batch.circles}
    except (KeyError, TypeError, ValueError, AttributeError):
        _release_refused()
    if len(batch.circles) != len(INVENTORY) or set(homes) != {name for name, _ in INVENTORY}:
        _release_refused()
    circles = dict(models.Circle.objects.filter(parent_organism=act.home,
                  circle_uuid__in=homes.values()).values_list("circle_uuid", "pk"))
    if len(circles) != len(homes) or models.CircleStateEvent.objects.filter(
            circle_id__in=circles.values(), sequence=1, effective_at__lte=act.received,
            recorded_at__lte=act.received, received_at__lte=act.received).count() != len(homes):
        _release_refused()
    return circles[homes["INTEVIA Support"]]


def _release_draft(key, draft, support):
    page = library_how_pages.RELEASE_PAGES.get(key)
    home = support if key in library_how_pages.SUPPORT_PAGES else None
    if (page is None or type(draft) is not Draft or not isinstance(draft.content, str)
            or library_how_pages.approved_page(key, draft.content) != page):
        _release_refused()
    expected = root_guide_draft(page[0], draft.content, home)
    if draft != root_guide_draft(page[0], draft.content) and draft != expected:
        _release_refused()
    return expected


def _approved_release_publication(act, preview, operation):
    key = preview.document_key
    if (not act.home.platform_root or not act.declaration_id
            or key not in library_how_pages.RELEASE_PAGES
            or operation != library_how_pages.release_operation(key)):
        return False
    support = _release_homes(act)
    return preview.draft == _release_draft(key, preview.draft, support)


def _release_plan(act, key, draft, support):
    draft = _release_draft(key, draft, support)
    existing = models.LibraryDocument.objects.filter(document_key=key).first()
    if existing is None:
        return "new", draft, None
    if existing.organisation_id != act.home.pk or existing.owning_circle_id != draft.owning_circle_id:
        _release_refused()
    resource = existing.resource
    if resource.archived_at is not None or resource.state not in ("draft", "published"):
        _release_refused()
    ids = list(models.LibraryResourceVersion.objects.filter(resource=resource)
               .order_by("version_number").values_list("pk", flat=True))
    if not ids or len(ids) > 2 or resource.current_version_id != ids[-1]:
        _release_refused()
    loaded = _load(act, key, ids[-1])
    if loaded[4] == draft:
        if len(ids) == 2:
            old = _load(act, key, ids[0])
            prior = library_how_pages.PAGES.get(key)
            if (not prior or library_how_pages.approved_page(key, old[4].content) != prior
                    or old[4] != root_guide_draft(prior[0], old[4].content)
                    or not models.LibraryPublicRelease.objects.filter(version_id=ids[0], ended_at__isnull=True).exists()):
                _release_refused()
        if resource.state == "published":
            if not models.LibraryPublicRelease.objects.filter(document=existing, version_id=ids[-1],
                    ended_at__isnull=True, digest=loaded[3].digest).exists():
                _release_refused()
            # A same-text but differently published edition is not the command's receipt.
            _retry_result = _retry(act, _preview(act, loaded[1], loaded[2], loaded[3], loaded[4]),
                                   library_how_pages.release_operation(key))
            if _retry_result is None:
                _release_refused()
            return "published", draft, loaded
        return "resume draft", draft, loaded
    prior = library_how_pages.PAGES.get(key)
    if (len(ids) != 1 or resource.state != "published" or not prior
            or library_how_pages.approved_page(key, loaded[4].content) != prior
            or loaded[4] != root_guide_draft(prior[0], loaded[4].content)
            or not models.LibraryPublicRelease.objects.filter(document=existing, version_id=ids[0],
                   ended_at__isnull=True, digest=loaded[3].digest).exists()):
        _release_refused()
    return "successor", draft, loaded


def guide_release(*, credential, organism_uuid, drafts, key=None):
    if set(drafts) != set(library_how_pages.RELEASE_PAGES) or (key is not None and key not in drafts):
        _release_refused()
    if connection.in_atomic_block or not connection.get_autocommit():
        _release_refused()
    try:
        with transaction.atomic(durable=True):
            act = _begin(credential, organism_uuid, True)
            support = _release_homes(act)
            if not act.declaration_id and models.RootPublicationDeclaration.objects.filter(living_organism=act.home).exists():
                _release_refused()
            plans = {k: _release_plan(act, k, drafts[k], support) for k in library_how_pages.RELEASE_ORDER}
            if key is None:
                return [(k, state, draft.owning_circle_id,
                         loaded[2].version_number if loaded else None)
                        for k, (state, draft, loaded) in plans.items()]
            if not act.declaration_id:
                _release_refused()
            state, draft, loaded = plans[key]
            if state in ("new", "successor"):
                return _save(act, draft, loaded, seed_key=key if loaded is None else None)
            _, doc, version, detail, saved = loaded
            return _preview(act, doc, version, detail, saved)
    except (_Inactive, NotAuthorised, ObjectDoesNotExist, ValidationError, LibraryServiceError):
        _release_refused()
    except Error as error:
        raise _failure(error) from None


def _seed_preview(act, key, draft):
    page = library_how_pages.PAGES.get(key)
    if (not act.home.platform_root or not act.declaration_id or not page or type(draft) is not Draft
            or draft != root_guide_draft(page[0], draft.content)
            or not isinstance(draft.content, str) or sha256(draft.content.encode("utf-8")).hexdigest() != page[2]):
        raise DocumentRefused("SEED_INPUT", "The adopted root page or its standing declaration could not be checked.")
    existing = models.LibraryDocument.objects.filter(document_key=key).first()
    if existing is None:
        return _save(act, draft, None, seed_key=key)
    version_id = models.LibraryResourceVersion.objects.values_list("pk", flat=True).get(resource_id=existing.pk, version_number=1)
    _, doc, version, detail, saved = _load(act, key, version_id)
    if saved != draft:
        raise DocumentRefused("SEED_INPUT", "The existing first version differs from the adopted root page.")
    return _preview(act, doc, version, detail, saved)


def document(*, action, credential, organism_uuid, root=False, draft=None, document_key=None,
             version_id=None, preview=None, operation_uuid=None, accept=False, alias="default", seed_key=None,
             what_changed="", keeper=""):
    """Save or preview an exact document version, or confirm publication and return its receipt."""
    if alias != "default":
        raise DocumentRefused("R_DATABASE_ROUTE_UNAVAILABLE", "This Library is unavailable here.")
    if seed_key is not None and (type(seed_key) is not UUID or action != "add" or document_key is not None or not root):
        raise DocumentRefused("REQUEST", "An adopted seed key belongs to a new root document.")
    if action == "publish":
        if (type(operation_uuid) is not UUID or type(preview) is not Preview or accept is not True
                or draft is not None or document_key is not None or version_id is not None):
            raise DocumentRefused("CONFIRM", "Publication needs your acceptance of one exact preview.",
                                  "Review the document and choose Accept and publish.")
        document_key, version_id = preview.document_key, preview.version_id
    elif (action not in ("add", "edit", "preview") or operation_uuid is not None or preview is not None
          or accept is not False or (action == "preview" and draft is not None)
          or (action == "edit" and document_key is None)
          or (document_key is None) != (version_id is None)):
        raise DocumentRefused("REQUEST", "Choose one version and one action.")
    if connection.in_atomic_block:
        raise DocumentRefused("TRANSACTION", "Another change is still in progress.",
                              "Finish that change and try again.")
    try:
        if not connection.get_autocommit():
            raise DocumentRefused("TRANSACTION", "Finish the current change before using the Library.")
        with transaction.atomic(durable=True):
            act = _begin(credential, organism_uuid, root)
            if seed_key is not None:
                return _seed_preview(act, seed_key, draft)
            if action == "add" and document_key is None:
                saved = _save(act, draft, None)
                if keeper:
                    _keep(act.actor, models.LibraryDocument.objects.values_list("pk", flat=True).get(document_key=saved.document_key), keeper)
                return saved
            loaded = _load(act, document_key, version_id, following=action in ("add", "edit"))
            resource, doc, version, detail, saved_draft = loaded
            if _authority(act.actor, act.home, act.received) != act:
                raise _Inactive
            if action in ("add", "edit", "publish") and resource.transitions.filter(occurred_at__gt=act.received).exists():
                raise DocumentRefused("STALE", _STALE)
            current = _preview(act, doc, version, detail, saved_draft)
            if action == "publish":
                if (current != preview or type(preview.actor_epoch) is not int
                        or type(preview.version_number) is not int
                        or type(preview.root_declaration_id) is not type(current.root_declaration_id)
                        or type(preview.draft.owning_circle_id) is not type(doc.owning_circle_id)):
                    raise DocumentRefused("STALE", _STALE)
                return _publish(act, resource, current, operation_uuid, what_changed)
            if resource.current_version_id != version.pk or resource.state not in ("draft", "published"):
                raise DocumentRefused("STALE", _STALE)
            if action == "preview":
                return current
            if action == "edit" and resource.state != "draft":
                raise DocumentRefused("STALE", _STALE)
            saved = _save(act, draft, loaded, editing=action == "edit")
            if keeper:
                _keep(act.actor, doc.pk, keeper)
            return saved
    except (_Inactive, NotAuthorised):
        raise DocumentRefused("AUTHORITY", _AUTHORITY, "Check your account and organisation.") from None
    except ObjectDoesNotExist:
        raise DocumentRefused("UNAVAILABLE", _UNAVAILABLE) from None
    except (ValidationError, LibraryServiceError, UnicodeError):
        raise DocumentRefused("INVALID", "The document or its details could not be saved.",
                              "Check the text, title, author and source.") from None
    except Error as error:
        raise _failure(error) from None
