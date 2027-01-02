from django.contrib.auth.models import User
from django.db import Error, transaction

from core import models
from src.intevia.services import library_documents as documents
from src.intevia.services.clock import database_now
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism
from src.intevia.services.person_names import shown_name


MESSAGES = {
    "HOLDER": "Only the person who looks after this document can change whether it is on the list.",
    "UNPUBLISHED": "This document has not been published.",
    "STALE": "The document's place on the list has changed. Open the document again.",
    "COURSE": "A Course uses this document, or used it before. It must stay on the list.",
    "LAW": "A Policy or law names this document, or named it before, or the Board has been asked to confirm it. It must stay on the list.",
    "REASON": "Enter a reason in one line, of up to 200 characters.",
}


def _refuse(code):
    raise documents.DocumentRefused("LISTING_" + code, MESSAGES[code])


def status(resource_id, reader, at):
    holder, = documents._query("SELECT public.lib_document_listing_holder(%s,%s,%s)",
                               [resource_id, reader, at])[0]
    newest = models.LibraryDocumentListing.objects.filter(document_id=resource_id).order_by("-pk")
    current = newest.values("pk", "listed", "changed_at").first()
    result = dict(holder=holder, listed=current is None or current["listed"],
                  since=current["changed_at"] if current else None, predecessor=current["pk"] if current else 0)
    if holder:
        result["history"] = [
            dict(at=step.changed_at, strong="Put back on the list" if step.listed else "Taken off the list",
                 sentences=[f"By {shown_name(step.actor_id)}."] + ([step.reason] if not step.listed else []))
            for step in newest
        ]
    return result


def is_off(resource_id):
    return documents._query("SELECT public.lib_document_off_list(%s)", [resource_id])[0][0]


def change(*, credential, document_key, listed, predecessor, reason=""):
    if not isinstance(credential, User) or not credential.pk or not credential.is_active or credential._state.db != "default":
        _refuse("HOLDER")
    if type(listed) is not bool or type(predecessor) is not int:
        _refuse("STALE")
    if not isinstance(reason, str):
        _refuse("REASON")
    reason = reason.strip()
    if (not listed and (not reason or len(reason) > 200 or len(reason.splitlines()) != 1)) or (listed and reason):
        _refuse("REASON")
    try:
        with transaction.atomic():
            actor = _lock_actor(database_alias="default", credential=credential, unavailable=documents._Inactive)
            doc = models.LibraryDocument.objects.select_related("organisation").filter(document_key=document_key).first()
            if doc is None or document_key in documents.GUIDES:
                _refuse("HOLDER")
            _lock_registered_organism("default", doc.organisation.organism_id)
            models.LibraryResource.objects.select_for_update().get(pk=doc.pk)
            current = status(doc.pk, actor.pk, database_now())
            if not current["holder"]:
                _refuse("HOLDER")
            if current["predecessor"] != predecessor or current["listed"] == listed:
                _refuse("STALE")
            if not listed:
                use, = documents._query("SELECT public.lib_document_listing_use(%s)", [doc.pk])[0]
                if use:
                    _refuse(use)
            models.LibraryDocumentListing.objects.create(document=doc, actor=actor, listed=listed,
                                                         reason=reason, changed_at=database_now())
    except documents._Inactive:
        _refuse("HOLDER")
    except Error as error:
        primary = getattr(getattr(error.__cause__, "diag", None), "message_primary", "") or ""
        code = primary.removeprefix("LIBRARY_DOCUMENT_LISTING_")
        if code in MESSAGES:
            _refuse(code)
        raise documents.DocumentRefused("LISTING_FAILED", "The Library could not confirm the change.", uncertain=True) from None
