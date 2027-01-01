from uuid import UUID

from django.db import transaction

from core import models
from src.intevia.services import discussion, discussion_posts, library_document_reads as library, person_names

DOCUMENT = "DOCUMENT"


def document_home(key):
    # The discussion where a document's Topics live: its own Circle's, or the organisation's, which is the Board's.
    row = models.LibraryDocument.objects.filter(document_key=key).values_list(
        "organisation_id", "organisation__organism_id", "owning_circle__circle_uuid").first()
    if row is None:
        return None
    owner, org, circle = row
    circle = circle or models.Circle.objects.filter(
        parent_organism_id=owner, kind="GOVERNANCE").values_list("circle_uuid", flat=True).first()
    return (org, circle) if circle else None


def document(credential, key, number):
    # A published version that this person may read now, or None. A draft has no number and is never found.
    row = library.read_document(document_key=key, credential=credential, version_number=number)
    return row and dict(kind=DOCUMENT, key=str(key), version=row["version_number"], title=row["title"])


def chosen(credential, org, circle, key, number):
    # What a new Topic in this discussion may be about. Asked when the form opens, and again when it is sent.
    try:
        key, number = UUID(str(key)), int(str(number))
    except ValueError:
        raise discussion.DiscussionUnavailable() from None
    found = document(credential, key, number) if document_home(key) == (org, circle) else None
    if not found:
        raise discussion.DiscussionUnavailable()
    return found


def keep(thread, about):
    # Beside the Topic, in the transaction that opens it. The same form sent twice finds the same row.
    models.TopicSubject.objects.get_or_create(
        thread_uuid=thread, defaults=dict(kind=about["kind"], key=about["key"], version=about["version"]))


def read(credential, thread):
    row = models.TopicSubject.objects.filter(thread_uuid=thread).first()
    if row is None or row.kind != DOCUMENT:
        return None
    key = UUID(row.key)
    newest = document(credential, key, None)
    if not newest:
        return None
    if newest["version"] == row.version:
        return newest
    return dict(document(credential, key, row.version) or newest, newer=True)


def topics(*, credential, organism_uuid, circle_uuid, kind, key):
    # The Topics about one thing that this person could open in its discussion, newest activity first.
    # The discussion admits the reader (board_topics); nothing here judges it again.
    with transaction.atomic():
        about = dict(models.TopicSubject.objects.filter(kind=kind, key=str(key)).values_list("thread_uuid", "version"))
        listing = discussion_posts.board_topics(
            credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid, only=list(about))
        rows = [row for found in listing["topics"].values() for row in found
                if row["title"] is not None and not row["hidden"]]
        last = {row["thread_uuid"]: row for row in discussion._rows("""
            SELECT asked.thread AS thread_uuid, said.author_id, said.recorded_at, said.care, coalesce(said.replies,0) AS replies,
                   CASE WHEN opening.author_hidden OR opening.coordinator_hidden THEN NULL ELSE opening.author_id END AS opened_by
            FROM unnest(%s::uuid[]) AS asked(thread)
            JOIN public.discp_posts opening ON opening.thread_uuid=asked.thread AND opening.post_number=1
            LEFT JOIN LATERAL (
                SELECT p.author_id, p.recorded_at, a.authority_source->>'kind'='CARE_GUIDANCE' AS care, count(*) OVER () AS replies
                FROM public.discp_posts p JOIN public.core_discpostact a ON a.act_uuid=p.creation_act
                WHERE p.thread_uuid=asked.thread AND a.operation='REPLY' AND NOT p.author_hidden AND NOT p.coordinator_hidden
                ORDER BY p.post_number DESC LIMIT 1
            ) said ON true""", [[row["thread_uuid"] for row in rows]])} if rows else {}
        names = person_names.shown_names({who for row in last.values() for who in (row["author_id"], row["opened_by"]) if who})
        for row in rows:
            seen = last[row["thread_uuid"]]
            row.update(replies=seen["replies"], version=about[row["thread_uuid"]], last_at=seen["recorded_at"] or row["created_at"],
                       last_by="CARE" if seen["care"] else names.get(seen["author_id"] or seen["opened_by"], ""))
        rows.sort(key=lambda row: (row["last_at"], row["created_sequence"]), reverse=True)
        return dict(rows=rows, may_start=any(c["can_start_topic"] for c in listing["categories"]),
                    governance=listing["circle_kind"] == "GOVERNANCE", without_place=listing["reads_without_board_place"])
