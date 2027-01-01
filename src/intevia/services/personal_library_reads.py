"""Read a signed-in person's Reading List and Study Notes without recording a view."""

import logging

from django.db import connection
from django.db.models import Count, F, Func, IntegerField, OuterRef, Q, Subquery
from django.urls import reverse
from django.db.models.functions import Substr

from core import models
from core.paging import page_list
from src.intevia.services import _draft_snapshot
from src.intevia.services import library_document_reads as library, text_display
from src.intevia.services.clock import database_now
from src.intevia.services.personal_library import PersonalLibraryRefused, _VisibleWords, _key, _scope
from src.intevia.services.text_display import render_text

_log = logging.getLogger(__name__)
PAGE = 10  # The usual length of a page of the Reading List.

# Match Unit 5 link admission, including its membership locks. Rank complete
# publications only. Both the pinned and the latest row must pass admission.
_SOURCES = """
    WITH scope AS (
        SELECT lo.id AS owner, lo.platform_root AS root, %s::bigint AS reader,
               %s::timestamptz AS moment, doc.document_key AS wanted, NULL::integer AS number
          FROM public.core_librarydocument doc
          JOIN public.core_livingorganism lo ON lo.id=doc.organisation_id
         WHERE doc.document_key=ANY(%s::uuid[]) AND (lo.platform_root OR lo.id=ANY(%s::bigint[]))
    )
""" + library._AUDIENCE + """
    , admitted AS (
        SELECT h.document_key, v.id AS edition,
               row_number() OVER (PARTITION BY h.resource_id ORDER BY v.version_number DESC, t.id DESC) AS position
""" + library._PUBLICATIONS + """
    )
    SELECT a.document_key, a.edition, public.lib_document_publication_number(a.edition),
           detail.title, a.position=1, public.lib_document_off_list(detail.document_id)
      FROM admitted a JOIN public.core_librarydocumentversion detail ON detail.version_id=a.edition
     WHERE a.position=1 OR a.edition=ANY(%s::bigint[])
"""


def _sources(owner, pairs):
    if not pairs:
        return {}
    keys, editions = zip(*pairs)
    from core.demonstration import private_ids
    homes = models.LivingOrganism.objects.exclude(pk__in=private_ids(closed=True)).filter(
        library_documents__document_key__in=keys, platform_root=False,
        pk__in=models.OrganismMembership.objects.filter(identity=owner).values("living_organism_id"),
    ).order_by("organism_id").values_list("pk", "organism_id").distinct()
    current = {}
    pinned = {}
    with connection.cursor() as cursor:
        organisations = []
        if homes:
            ids, addresses = zip(*homes)
            organisations = list(ids)
            if not _draft_snapshot.active():
                cursor.execute("SELECT public.s015_lock_organisms(%s::uuid[])", [list(addresses)])
        cursor.execute(_SOURCES, [owner.pk, database_now(), list(keys), organisations, list(editions)])
        for key, edition, number, title, latest, off_list in cursor.fetchall():
            if number is not None:
                pinned[key, edition] = (number, title, off_list)
                if latest:
                    current[key] = (number, title)
    visible = {}
    for pair in pairs:
        key, _ = pair
        if pair in pinned and key in current:
            number, title, off_list = pinned[pair]
            latest, latest_title = current[key]
            visible[pair] = (number, title, latest, latest_title, off_list)
    if len(visible) != len(pairs):
        _log.warning("Personal Library source unavailable. No admitted publication for this reader.")
    return visible


STATUS = dict(models.ReadingListEntry.Status.choices, NOT_STARTED="To read")


def marks(request, *, document_keys):
    # What this person alone has on each document of one page: one question to the database for them all.
    with _scope(request) as owner:
        entry = models.ReadingListEntry.objects.filter(owner=owner, document_id=OuterRef("document_key"))
        notes = models.StudyNote.objects.filter(
            owner=owner, body__isnull=False, source_version__document__document_key=OuterRef("document_key"),
        ).order_by().values("owner").annotate(number=Count("pk")).values("number")
        rows = models.LibraryDocument.objects.filter(document_key__in=document_keys).values_list(
            "document_key", Subquery(entry.values("status")), Subquery(notes))
        return {key: _mark(status, number or 0) for key, status, number in rows if status or number}


def _mark(status, notes):
    return dict(status=status, status_words=STATUS.get(status, ""), begun=status in ("READING", "FINISHED"), notes=notes)


def on_document(request, *, document_key):
    # The caller has admitted the document. Its card says what this person has on it.
    with _scope(request) as owner:
        entries = models.ReadingListEntry.objects.filter(owner=owner)
        entry = entries.filter(document_id=_key(document_key)).first()
        notes = models.StudyNote.objects.filter(
            owner=owner, body__isnull=False, source_version__document__document_key=document_key).order_by("-created_at", "note_key")
        total = notes.count()
        found = _mark(entry.status if entry else None, total)
        if entry:
            before = entries.filter(Q(added_at__gt=entry.added_at) | Q(added_at=entry.added_at, entry_key__lt=entry.pk)).count()
            found.update(entry_key=entry.pk, added_at=entry.added_at, page=before // PAGE + 1)
        if total:
            key, at, words, grammar, version = notes.values_list(
                "note_key", "created_at", Substr("body__words", 1, _PREFIX + 1), "body__grammar",
                Func(F("source_version_id"), function="public.lib_document_publication_number", output_field=IntegerField()))[0]
            found["newest"] = dict(key=key, at=at, opening=_opening(words, grammar), version=version)
        return found


def _entry(entry, sources):
    row = dict(entry_key=entry.pk, added_at=entry.added_at, status=entry.status,
               title="Document unavailable", available=False)
    source = sources.get((entry.document_id, entry.added_version_id))
    if source:
        added, _, current, title, off_list = source
        row.update(available=True, title=title, added_version=added, current_version=current,
                   address=reverse("library_document", args=[entry.document_id]),
                   notice=(f"Added at Version {added}. Current version: {current}."
                           if current > added else ""))
        if off_list:
            row["notice"] = "This document was taken off the list."
    return row


def reading_entry(request, *, entry_key):
    """Resolve one owned entry for confirmation, even after its source becomes unavailable."""
    with _scope(request) as owner:
        entry = models.ReadingListEntry.objects.filter(owner=owner, pk=_key(entry_key)).first()
        if entry is None:
            raise PersonalLibraryRefused("UNAVAILABLE", "This list entry is unavailable.")
        return _entry(entry, _sources(owner, {(entry.document_id, entry.added_version_id)}))


def reading_list(request, *, after_removal=False):
    """Page the owner's entries by added date and stable key, then resolve just that page."""
    with _scope(request) as owner:
        entries = models.ReadingListEntry.objects.filter(owner=owner).order_by("-added_at", "entry_key")
        query = {k: request.GET[k] for k in ("page", "size") if k in request.GET}
        rows = list(entries)
        options = dict(page_key="page", size_key="size", anchor="reading-list", label="Reading List entries")
        page = page_list(rows, query, **options)
        if after_removal and query.get("page", "").isascii() and query.get("page", "").isdigit():
            if query["page"] == str(page["pages"] + 1):
                page = page_list(rows, dict(query, page=str(page["pages"])), **options)
        sources = _sources(owner, {(e.document_id, e.added_version_id) for e in page["rows"]})
        page["rows"] = [_entry(entry, sources) for entry in page["rows"]]
        page["last"] = page["start"] + len(page["rows"])
        return page


def _notes(owner):
    return models.StudyNote.objects.filter(owner=owner, body__isnull=False).annotate(
        revision=Count("acts", filter=Q(acts__actor=owner)),
    ).order_by("-created_at", "note_key")


def _source(key, source):
    if not source:
        return dict(available=False, title="Document unavailable")
    number, title, current, _, off_list = source
    return dict(available=True, title=title, off_list=off_list, version=number, current_version=current, document_key=key,
                newer_address=(reverse("library_document_version", args=[key, current]) if current > number else ""),
                address=reverse("library_document_version", args=[key, number]))


def admitted_source(request, *, document_key, version_number=None, own_notes=False):
    """Read only admitted source metadata under this person's current sign-in. Somebody's own notes keep the document's name off the list."""
    with _scope(request) as owner:
        row = library.read_document(credential=request.user, document_key=_key(document_key),
                                    version_number=version_number,
                                    for_topic=own_notes and _notes(owner).filter(source_version__document__document_key=document_key).exists())
        if row is None:
            raise PersonalLibraryRefused("SOURCE", "This document is unavailable.")
        return dict(available=True, document_key=document_key, title=row["title"], version=row["version_number"],
                    address=(reverse("library_document", args=[document_key]) if version_number is None else
                             reverse("library_document_version", args=[document_key, version_number])))


def notes_on_document(request, *, document_key):
    """Return the owner's live note keys, revisions and openings grouped by visible publication."""
    with _scope(request) as owner:
        key = _key(document_key)
        notes = list(_notes(owner).filter(source_version__document__document_key=key).annotate(
            prefix=Substr("body__words", 1, _PREFIX + 1),
        ).values("note_key", "created_at", "revision", "source_version_id", "prefix", "body__grammar"))
        for note in notes:
            # Each note opens with its own words, as on My Study Notes (C1-929, capture AA).
            note["opening"] = _opening(note.pop("prefix"), note.pop("body__grammar"))
        visible = _sources(owner, {(key, n["source_version_id"]) for n in notes})
        groups = {}
        for note in notes:
            source = visible.get((key, note.pop("source_version_id")))
            # Hide even the number of distinct inaccessible publications.
            version = source[0] if source else None
            if version not in groups:
                groups[version] = dict(_source(key, source), group_key=version,
                                       open=bool(source and version == source[2]), notes=[], count=0)
            group = groups[version]
            group["notes"].append(note)
            group["count"] += 1
        return dict(total=len(notes), groups=sorted(groups.values(), key=lambda g: g["group_key"] or 0,
                                                     reverse=True))


def read_note(request, *, note_key):
    """Render one live note privately, preserving its source text for the owner's editor."""
    with _scope(request) as owner:
        note = _notes(owner).filter(pk=_key(note_key)).values(
            "note_key", "created_at", "revision", "body__grammar", "body__words",
            "source_version_id", "source_version__document__document_key",
        ).first()
        if note is None:
            raise PersonalLibraryRefused("UNAVAILABLE", "This item is unavailable.")
        key = note.pop("source_version__document__document_key")
        pair = (key, note.pop("source_version_id"))
        note["source"] = _source(key, _sources(owner, {pair}).get(pair))
        note["words"] = note.pop("body__words")
        note["grammar"] = note.pop("body__grammar")
        note["opening"] = _opening(note["words"], note["grammar"])
        note["html"] = render_text(note["words"], grammar=note["grammar"], public=False, credential=request.user)
        return note


_PREFIX = 4096


class _Labels:
    """Only the learner's label belongs in an opening. Never resolve its destination."""

    @staticmethod
    def token(literal, label, raw):
        return text_display._prose(label)


def _opening(words, grammar):
    prefix = words[:_PREFIX].replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff")
    if grammar == text_display.SIMPLE_MARKDOWN_1:
        plain = _VisibleWords()
        for token in text_display._blocks(prefix, _Labels()):
            plain.feed(token)
        plain.close()
        prefix = "".join(plain.parts)
    text = " ".join(prefix.split())
    if not text:
        return ""
    if len(text) > 120 or len(words) > _PREFIX:
        return text[:119].rstrip() + "…"
    return text


def my_study_notes(request):
    """Page all live notes belonging to this login, newest first, including notes without list entries."""
    with _scope(request) as owner:
        live = models.StudyNote.objects.filter(owner=owner, body__isnull=False).order_by("-created_at", "note_key")
        query = {k: request.GET[k] for k in ("page", "size") if k in request.GET}
        page = page_list(range(live.count()), query,
                         page_key="page", size_key="size", anchor="study-notes", label="Study Notes")
        # The house pager slices positions. Fetch only the selected bodies, even on a long list.
        positions = page["rows"]
        selected = live.annotate(prefix=Substr("body__words", 1, _PREFIX + 1))[positions.start:positions.stop].values_list(
            "note_key", "created_at", "source_version__document__document_key",
            "source_version_id", "prefix", "body__grammar",
        )
        rows = []
        pairs = []
        for key, created, document, edition, words, grammar in selected.iterator(chunk_size=8):
            rows.append(dict(note_key=key, created_at=created, opening=_opening(words, grammar)))
            pairs.append((document, edition))
        visible = _sources(owner, set(pairs))
        for row, pair in zip(rows, pairs):
            row["source"] = _source(pair[0], visible.get(pair))
        page["rows"] = rows
        return page
