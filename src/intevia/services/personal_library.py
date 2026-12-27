"""Owner-scoped commands for personal Reading Lists and Study Notes."""

import logging
import re
from html.parser import HTMLParser
from contextlib import contextmanager
from uuid import UUID

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import Error, connection, transaction

from core import models
from src.intevia.services import _draft_snapshot
from src.intevia.services import text_display
from core.text_editor_field import TextEditorField
from src.intevia.services import library_document_reads
from src.intevia.services.organism_command_support import _lock_actor

_log = logging.getLogger(__name__)


class PersonalLibraryRefused(ValueError):
    def __init__(self, code, cause, next_step="Check your list or notes and try again.", *, uncertain=False):
        """Write the message, and one line of the log with the cause. It says that nothing was changed, unless
        ``uncertain`` is true: then it asks the person to check. Which of the two is true is for the caller to know."""
        self.code = code
        self.uncertain = uncertain
        outcome = "Check whether your change was saved before trying again." if uncertain else "Nothing was changed."
        _log.warning("Personal Library request refused. %s", cause)
        super().__init__(f"The Library could not complete your request. {cause} {outcome} "
                         f"{next_step} If you still need help, ask INTEVIA Support.")


class _Inactive(Exception):
    pass


@contextmanager
def _scope(request, *, writing=False):
    login = getattr(request, "user", None)
    if not (isinstance(login, User) and login.is_authenticated and login.is_active
            and login.pk and login._state.db == "default" and not login._state.adding):
        raise PersonalLibraryRefused("LOGIN", "An active sign-in is required.", "Sign in and try again.")
    try:
        with transaction.atomic():
            actor = _lock_actor(database_alias="default", credential=login, unavailable=_Inactive)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT identity_id FROM public.core_identityresolution "
                    "WHERE identity_id = %s AND credential_link = %s "
                    "AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered s "
                    "WHERE s.identity_id = core_identityresolution.identity_id)"
                    + ("" if not writing and _draft_snapshot.active() else " FOR UPDATE"),
                    [actor.pk, login.pk],
                )
                if cursor.fetchone() is None:
                    raise _Inactive
                if writing:
                    cursor.execute("SELECT public.library_bind_personal_login(%s)", [login.pk])
                    cursor.execute("SELECT public.library_private_actor()")
                    if cursor.fetchone()[0] != actor.pk:
                        raise _Inactive
            yield actor
    except _Inactive:
        raise PersonalLibraryRefused("LOGIN", "Your sign-in could not be verified.", "Sign in again.") from None
    except Error as error:
        state = getattr(error.__cause__, "sqlstate", None) or getattr(error.__cause__, "pgcode", None)
        if not isinstance(state, str) or not re.fullmatch("[A-Z0-9]{5}", state):
            state = "unknown"
        _log.warning("Personal Library database refusal. SQLSTATE %s", state)
        if state == "42501":
            raise PersonalLibraryRefused("OWNER", "The database could not confirm ownership.") from None
        if not writing:
            raise PersonalLibraryRefused("DATABASE", "The database could not open your list or notes.") from None
        if state and state.startswith("23"):
            raise PersonalLibraryRefused("CONFLICT", "The saved record conflicts with this change.") from None
        raise PersonalLibraryRefused("DATABASE", "The database could not confirm this change.",
                                     "Reopen your list or notes.", uncertain=True) from None


def _writing(request):
    return _scope(request, writing=True)


def _key(value):
    if type(value) is not UUID:
        raise PersonalLibraryRefused("UNAVAILABLE", "This item is unavailable.")
    return value


def _publication(request, document_key, number):
    if type(number) is not int or not 1 <= number <= 2147483647:
        raise PersonalLibraryRefused("SOURCE", "This document is unavailable.")
    row = library_document_reads.read_document(
        credential=request.user, document_key=_key(document_key), version_number=number,
    )
    if row is None:
        raise PersonalLibraryRefused("SOURCE", "This document is unavailable.")
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT e.version_id FROM public.core_librarydocument AS d
            CROSS JOIN LATERAL public.lib_document_editions(d.resource_id) AS e
            WHERE d.document_key = %s AND e.number = %s
        """, [row["document_key"], row["version_number"]])
        version = cursor.fetchone()
    if version is None:
        raise PersonalLibraryRefused("SOURCE", "This document is unavailable.")
    return version[0]


def add_to_list(request, *, document_key, version_number):
    with _writing(request) as owner:
        version = _publication(request, document_key, version_number)
        entry, _ = models.ReadingListEntry.objects.get_or_create(
            owner=owner, document_id=document_key,
            defaults={"added_version_id": version, "status_set_by": owner},
        )
        return entry.pk


def set_reading_status(request, *, entry_key, status):
    with _writing(request) as owner:
        if status not in models.ReadingListEntry.Status.values:
            raise PersonalLibraryRefused("STATUS", "Choose a listed reading status.")
        changed = models.ReadingListEntry.objects.filter(owner=owner, pk=_key(entry_key)).update(
            status=status, status_source="PERSON", status_set_by=owner,
        )
        if not changed:
            raise PersonalLibraryRefused("UNAVAILABLE", "This list entry is unavailable.")
        return entry_key


def remove_from_list(request, *, entry_key):
    with _writing(request) as owner:
        removed, _ = models.ReadingListEntry.objects.filter(owner=owner, pk=_key(entry_key)).delete()
        if not removed:
            raise PersonalLibraryRefused("UNAVAILABLE", "This list entry is unavailable.")
        return entry_key


class _VisibleWords(HTMLParser):
    """Keep inline runs together and separate displayed blocks, excluding list markers."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.item_start = False

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "li", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append(" ")
            self.item_start = tag == "li"

    def handle_data(self, data):
        if self.item_start:
            data = re.sub(r"^(?:•|[0-9]+\.) ", "", data)
            self.item_start = False
        self.parts.append(data)


def _words(value, login):
    try:
        if isinstance(value, str) and value.replace("\ufeff", "").strip():
            limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
            size = len(value.encode("utf-8"))
            if limit is None or size <= limit:
                text = TextEditorField().clean(value)
                plain = _VisibleWords()
                plain.feed(text_display.render_text(text, grammar=text_display.SIMPLE_MARKDOWN_1,
                                                    public=False, credential=login))
                plain.close()
                if len("".join(plain.parts).split(None, 25000)) > 25000:
                    raise PersonalLibraryRefused("WORDS", "A Study Note can be up to 25,000 words.",
                                                 "Shorten the note and preview it again.")
                return text
    except (ValidationError, UnicodeError):
        pass
    raise PersonalLibraryRefused("TEXT", "The note is empty, invalid or too large.",
                                 "Check the words and preview the note again.")


def _owned_body(owner, note_key):
    return models.StudyNoteBody.objects.filter(note__owner=owner, note_id=note_key)


def create_note(request, *, note_key, document_key, version_number, words):
    with _writing(request) as owner:
        text = _words(words, request.user)
        existing = models.StudyNote.objects.filter(owner=owner, pk=_key(note_key)).first()
        if existing is not None:
            # A retry confirms only the owner's existing words and original address.
            if (type(version_number) is int and type(document_key) is UUID
                    and existing.source_version.document.document_key == document_key
                    and library_document_reads.publication_number(existing.source_version_id) == version_number
                    and _owned_body(owner, note_key).filter(words=text).exists()):
                return existing.pk
            raise PersonalLibraryRefused("CONFLICT", "This note has already changed.")
        version = _publication(request, document_key, version_number)
        note = models.StudyNote.objects.create(owner=owner, note_key=note_key, source_version_id=version)
        models.StudyNoteBody.objects.create(note=note, words=text)
        return note.pk


def _locked_note(owner, note_key):
    note = models.StudyNote.objects.select_for_update().filter(owner=owner, pk=_key(note_key)).first()
    if note is None:
        raise PersonalLibraryRefused("UNAVAILABLE", "This note is unavailable.")
    return note


def edit_note(request, *, note_key, words, expected_revision):
    with _writing(request) as owner:
        note = _locked_note(owner, note_key)
        text = _words(words, request.user)
        body = _owned_body(owner, note.pk)
        current = body.values_list("words", flat=True).first()
        if current is None:
            raise PersonalLibraryRefused("UNAVAILABLE", "This note is unavailable.")
        if current == text:
            return note.pk
        revision = models.StudyNoteAct.objects.filter(note=note, actor=owner).count()
        if type(expected_revision) is not int or revision != expected_revision:
            raise PersonalLibraryRefused("STALE", "This note changed while you were writing.",
                                         "Open the saved note before editing again.")
        if body.update(words=text) != 1:
            raise PersonalLibraryRefused("UNAVAILABLE", "This note is unavailable.")
        return note.pk


def remove_note(request, *, note_key):
    with _writing(request) as owner:
        note = _locked_note(owner, note_key)
        removed, _ = _owned_body(owner, note.pk).delete()
        if not removed and not models.StudyNoteAct.objects.filter(note=note, actor=owner, action="REMOVE").exists():
            raise PersonalLibraryRefused("UNAVAILABLE", "This note is unavailable.")
        return note.pk
