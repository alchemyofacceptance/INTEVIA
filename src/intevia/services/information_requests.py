"""A question to one named person and their answer. Its first use asks an author to hand a document over (direction 788)."""
from datetime import timedelta

from django.db import Error, transaction

from core import models
from src.intevia.services import _draft_snapshot, library_documents as documents
from src.intevia.services._record_names import organisation_labels
from src.intevia.services.discussion import _rows
from src.intevia.services.organism_command_support import _lock_actor
from src.intevia.services.person_names import shown_name_sql

Outcome = models.InformationRequest.Outcome
WAIT = timedelta(days=30)
NOTE = 300
REFUSED = "This document cannot be asked for now. Nothing was sent."
GONE = "This request is closed already. Nothing was changed."


class Refused(ValueError):
    pass


# The newest published title is the one that both people read. A request stands while both are here and the author still
# looks after the document. One that no longer stands is closed when somebody next asks, and is shown to nobody before that.
_REQUESTS = f"""
    SELECT r.id, r.request_uuid AS key, r.note, r.asked_at, r.outcome, r.ended_at, r.living_organism_id AS owner,
           org.organism_id AS org, d.document_key, {shown_name_sql("r.asked_by_id")} AS asker, {shown_name_sql("r.asked_id")} AS author,
           public.information_request_trustee(org.id, r.asked_by_id, clock.cut) AS trustee,
           public.circle_lo_office(org.id, r.asked_by_id, clock.cut, clock.cut) IS NOT NULL AS coordinator,
           (SELECT detail.title FROM public.lib_document_editions(d.resource_id) e
              JOIN public.core_librarydocumentversion detail ON detail.version_id=e.version_id ORDER BY e.number DESC LIMIT 1) AS title,
           public.lib_document_to_hand_over(d.resource_id) AND public.information_request_here(org.id, r.asked_by_id, clock.cut)
             AND public.information_request_here(org.id, r.asked_id, clock.cut) AS stands
      FROM public.core_informationrequest r JOIN public.core_librarydocument d ON d.resource_id=r.document_id
      JOIN public.core_livingorganism org ON org.id=r.living_organism_id
      CROSS JOIN (SELECT public.intevia_clock_statement() AS cut) clock
"""


def waiting(person, at):
    rows = [row for row in _rows(_REQUESTS + " WHERE r.asked_id=%s AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=r.living_organism_id AND d.closed IS NOT NULL) AND r.outcome='' ORDER BY r.asked_at, r.id", [person.pk]) if row["stands"]]
    labels = organisation_labels(owner_ids={row["owner"] for row in rows}, cut=at) if rows else {}
    return [dict(row, kind="handover", handover=row["key"], at=row["asked_at"], organisation=labels[row["owner"]][0],
                 short=labels[row["owner"]][1]) for row in rows]


def asking(document_key, reader):
    # What a trustee or an Organisation Coordinator can do about a document that its author alone looks after. None for others.
    rows = _rows(f"""
        SELECT d.resource_id, wrote.person AS author_id, {shown_name_sql("wrote.person")} AS author,
               public.information_request_here(d.organisation_id, wrote.person, clock.cut) AS here
          FROM public.core_librarydocument d CROSS JOIN LATERAL (SELECT public.lib_document_author(d.resource_id) AS person) wrote
          CROSS JOIN (SELECT public.intevia_clock_statement() AS cut) clock
         WHERE d.document_key=%s AND wrote.person<>%s AND public.lib_document_to_hand_over(d.resource_id)
           AND public.information_request_office(d.organisation_id, %s, clock.cut)""", [document_key, reader, reader])
    if not rows or document_key in documents.GUIDES:
        return None
    row = rows[0]
    if not row["here"]:
        return dict(row, state="gone")
    last = next(iter(_rows(_REQUESTS + " WHERE r.document_id=%s AND r.outcome IN ('','KEPT') ORDER BY r.id DESC LIMIT 1", [row["resource_id"]])), None)
    if last and not last["outcome"] and last["stands"]:
        return dict(row, state="open", asker=last["asker"], at=last["asked_at"])
    if last and last["outcome"] == Outcome.KEPT:
        again = last["ended_at"] + WAIT
        if _rows("SELECT public.intevia_clock_statement() < %s AS waits", [again])[0]["waits"]:
            return dict(row, state="kept", again=again)
    return dict(row, state="ask")


def ask(*, credential, document_key, note):
    note = " ".join(note.split())
    if len(note) > NOTE:
        raise Refused(f"Use {NOTE} characters or fewer.")
    try:
        with transaction.atomic():
            actor = _lock_actor(database_alias="default", credential=credential, unavailable=Refused)
            doc = models.LibraryDocument.objects.filter(document_key=document_key).first()
            if doc is None:
                raise Refused(REFUSED)
            _draft_snapshot.rows(models.LibraryResource.objects).get(pk=doc.pk)
            found = asking(document_key, actor.pk)
            if found is None or found["state"] != "ask":
                raise Refused(REFUSED)
            close(doc.pk)
            return models.InformationRequest.objects.create(
                kind=models.InformationRequest.Kind.HAND_OVER, living_organism_id=doc.organisation_id, document=doc,
                asked_by=actor, asked_id=found["author_id"], note=note, asked_at=documents.database_now())
    except Error:
        raise Refused(REFUSED) from None


def close(document_id, outcome=Outcome.CLOSED):
    # The caller holds the document's lock.
    from core import home_notices

    for request in models.InformationRequest.objects.filter(document_id=document_id, outcome=""):
        request.outcome, request.ended_at = outcome, documents.database_now()
        request.save(update_fields=["outcome", "ended_at"])
        home_notices.tell("handover", request.pk)


def answer(*, credential, key, agree):
    try:
        with transaction.atomic():
            actor = _lock_actor(database_alias="default", credential=credential, unavailable=Refused)
            request = models.InformationRequest.objects.select_related("document").filter(request_uuid=key, asked=actor).first()
            if request is None:
                raise Refused("")
            _draft_snapshot.rows(models.LibraryResource.objects).get(pk=request.document_id)
            rows = _rows(_REQUESTS + " WHERE r.id=%s", [request.pk])
            if rows[0]["outcome"] or not rows[0]["stands"]:
                raise Refused(GONE)
            close(request.document_id, Outcome.AGREED if agree else Outcome.KEPT)
            documents.choose_keeper(credential=credential, document_key=request.document.document_key,
                                    keeper=documents.ORGANISATION if agree else documents.AUTHOR)
            return rows[0]
    except documents.DocumentRefused as error:
        raise Refused(error.cause + " Nothing was changed.") from None
    except Error:
        raise Refused(GONE) from None
