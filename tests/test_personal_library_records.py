"""Database witnesses for private Library records and their removable writing."""

from datetime import timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, TransactionTestCase

from core import models
from src.intevia.services import personal_library as personal
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reading


def request_for(person):
    request = RequestFactory().post("/")
    request.user = person.credential
    return request


def published_source():
    org, owner = laws.ordinary_birth()
    saved = reading._publish(publishing._args(org, owner))
    return org, owner, saved, dict(document_key=saved.document_key, version_number=saved.version_number)


def bind(person):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.library_bind_personal_login(%s)", [person.credential.pk])


class PersonalRecordTests(TransactionTestCase):
    def test_creation_and_orphan(self):
        """U6-REC-01. Nested CREATE has a reproducible metadata fingerprint and an orphan cannot commit."""
        _, owner, saved, source = published_source()
        request = request_for(owner)
        key = uuid4()
        counts = models.LibraryDocumentViewCount.objects.filter(
            document__document_key=saved.document_key,
        ).values_list("views", flat=True)
        before = list(counts.all())
        args = dict(note_key=key, words="  **One**\r\nTwo  ", **source)
        for attempt in ("first", "retry"):
            with self.subTest(attempt=attempt):
                self.assertEqual(personal.create_note(request, **args), key, "Both submissions must return the same note.")
        self.assertEqual(list(counts), before, "Checking the publication for a note must not count a view.")
        acts = models.StudyNoteAct.objects.filter(note_id=key)
        self.assertEqual(acts.count(), 1, "The nested writer must append exactly one act across both submissions.")
        act = acts.get()
        self.assertEqual((act.actor_id, act.action, act.note.source_version_id), (owner.pk, "CREATE", saved.version_id),
                         "The act must name the owner and the exact original publication.")
        stamp = act.recorded_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        canonical = "|".join(("study-note-act-v1", str(act.pk), "CREATE", str(key), str(owner.pk),
                              str(saved.version_id), stamp))
        self.assertEqual(act.fingerprint, sha256(canonical.encode("utf-8")).hexdigest(),
                         "The receipt must be reproducible without the learner’s words.")
        with transaction.atomic():
            bind(owner)
            with self.assertRaises(DatabaseError, msg="An anchor without a creation act must fail.") as refused:
                with transaction.atomic():
                    models.StudyNote.objects.create(owner=owner, source_version_id=saved.version_id)
                    publishing._sql("SET CONSTRAINTS study_note_creation_required IMMEDIATE")
            self.assertIn("creation act", refused.exception.__cause__.diag.message_primary,
                          "The deferred creation guard itself must refuse the orphan.")
        self.assertEqual(models.StudyNote.objects.filter(owner=owner).count(), 1, "The rejected orphan must be absent.")

    def test_takedown_and_ledger(self):
        """U6-REC-02. Edit, no-op, rollback and removal preserve immutable receipts and prevent resurrection."""
        _, owner, saved, source = published_source()
        request = request_for(owner)
        key = personal.create_note(request, note_key=uuid4(), words="First", **source)
        acts = models.StudyNoteAct.objects.filter(note_id=key)
        body = models.StudyNoteBody.objects.filter(note_id=key)
        with transaction.atomic():
            personal.edit_note(request, note_key=key, words="Temporary", expected_revision=1)
            personal.remove_note(request, note_key=key)
            self.assertFalse(body.exists(), "The removal must erase the body in the same transaction.")
            self.assertEqual(acts.count(), 3, "The edit and removal must each append an act before rollback.")
            transaction.set_rollback(True)
        self.assertEqual((body.get().words, acts.count()), ("First", 1), "Rollback must restore both text and history.")
        for revision in (1, 1, 2):
            self.assertEqual(personal.edit_note(request, note_key=key, words="Second", expected_revision=revision),
                             key, "Retry and identical save must identify the same note.")
        self.assertEqual((body.get().words, acts.count()), ("Second", 2), "One real edit must produce one new act.")
        with self.assertRaises(personal.PersonalLibraryRefused, msg="A stale edit must not overwrite newer writing.") as stale:
            personal.edit_note(request, note_key=key, words="Late", expected_revision=1)
        self.assertEqual(stale.exception.code, "STALE", "Only a stale revision proves this refusal.")
        for attempt in ("first", "retry"):
            with self.subTest(attempt=attempt):
                self.assertEqual(personal.remove_note(request, note_key=key), key, "Removal must return a stable result.")
        self.assertFalse(body.exists(), "No note body may remain after removal.")
        self.assertCountEqual(acts.values_list("action", flat=True), ["CREATE", "EDIT", "REMOVE"],
                              "The complete history must contain one act per change.")
        with transaction.atomic():
            bind(owner)
            with self.assertRaises(DatabaseError, msg="A terminal note must never regain a body.") as refused:
                with transaction.atomic():
                    models.StudyNoteBody.objects.create(note_id=key, words="Again")
            self.assertIn("cannot be restored", refused.exception.__cause__.diag.message_primary,
                          "The resurrection guard must refuse a fresh body for the removed note.")
            with self.assertRaises(DatabaseError, msg="An actor cannot manufacture an act directly.") as direct:
                with transaction.atomic():
                    models.StudyNoteAct.objects.create(act_key=uuid4(), actor=owner, action="EDIT", note_id=key,
                                                       recorded_at=publishing._now(), fingerprint="0" * 64)
            self.assertIn("body change", direct.exception.__cause__.diag.message_primary,
                          "The act trigger must reject a direct receipt.")
            for label, change in (("overwrite", lambda: acts.update(action="EDIT")), ("delete", acts.delete)):
                with self.subTest(change=label), self.assertRaises(DatabaseError, msg="Past acts must be immutable.") as mutation:
                    with transaction.atomic():
                        change()
                self.assertEqual(mutation.exception.__cause__.diag.message_primary,
                                 "S015 immutable or append-only row mutation refused",
                                 "The immutable act trigger must reject both mutations.")
        self.assertEqual(acts.count(), 3, "Refused history mutations must leave every act in place.")

    def test_manual_list_and_clock(self):
        """U6-REC-03. Unique personal entries keep their original version and Clock stamps through manual changes."""
        org, owner, saved, source = published_source()
        request = request_for(owner)
        entry_key = personal.add_to_list(request, **source)
        entry = models.ReadingListEntry.objects.get(pk=entry_key)
        start = entry.added_at
        self.assertEqual(entry.status, "NOT_STARTED", "Adding a document must not assert any reading.")
        later = reading._publish(publishing._args(org, owner), saved)
        self.assertEqual(personal.add_to_list(request, document_key=saved.document_key,
                                              version_number=later.version_number), entry_key,
                         "Adding the same document again must preserve the original entry.")
        for status in ("READING", "FINISHED"):
            personal.set_reading_status(request, entry_key=entry_key, status=status)
            entry.refresh_from_db()
            self.assertEqual((entry.status, entry.status_source, entry.status_set_by_id, entry.added_version_id,
                              entry.added_at), (status, "PERSON", owner.pk, saved.version_id, start),
                             "Status changes must preserve provenance, added publication and time.")
        self.assertFalse(models.StudyNoteAct.objects.exists(), "Reading status must never produce a note act.")
        with transaction.atomic():
            bind(owner)
            entries = models.ReadingListEntry.objects.filter(pk=entry_key)
            for label, values in (("version", {"added_version_id": later.version_id}),
                                  ("time", {"added_at": start - timedelta(days=1)}),
                                  ("automatic", {"status_source": "AUTOMATIC"})):
                with self.subTest(field=label), self.assertRaises(DatabaseError, msg="The entry guard must refuse this change.") as guard:
                    with transaction.atomic():
                        entries.update(**values)
                expected = ("Choose a personal reading status." if label == "automatic"
                            else "The original Reading List entry cannot be rewritten.")
                self.assertEqual(guard.exception.__cause__.diag.message_primary, expected,
                                 "Each prohibited change must reach its own guard.")
            with self.assertRaises(DatabaseError, msg="The database must refuse a duplicate owner/document pair.") as duplicate:
                with transaction.atomic():
                    models.ReadingListEntry.objects.create(owner=owner, document_id=saved.document_key,
                                                          added_version_id=later.version_id, status_set_by=owner)
            self.assertEqual(duplicate.exception.__cause__.diag.constraint_name, "reading_list_owner_document",
                             "Only the owner/document uniqueness constraint proves this refusal.")
            personal.remove_from_list(request, entry_key=entry_key)
            supplied = start - timedelta(days=1)
            note = models.StudyNote.objects.create(owner=owner, source_version_id=saved.version_id, created_at=supplied)
            models.StudyNoteBody.objects.create(note=note, words="My note")
            added = models.ReadingListEntry.objects.create(owner=owner, document_id=saved.document_key,
                                                           added_version_id=saved.version_id, status_set_by=owner,
                                                           added_at=supplied)
            note.refresh_from_db()
            added.refresh_from_db()
            after = publishing._now()
            for stamped in (note.created_at, added.added_at):
                self.assertTrue(start <= stamped <= after and stamped != supplied,
                                "The Clock must replace both supplied times with times inside the observed interval.")
        personal.remove_from_list(request, entry_key=added.pk)
        self.assertFalse(models.ReadingListEntry.objects.filter(owner=owner).exists(), "The list must now be empty.")
        self.assertEqual((note.body.words, note.acts.count()), ("My note", 1),
                         "Taking a document off the list must preserve its independent note and sole creation act.")

    def test_truncate(self):
        """U6-REC-04. Each personal table independently refuses truncation at its own guardian."""
        # PostgreSQL requires both referencing tables in the same statement.
        # Check the anchor binding independently, then put it first in the explicit set.
        guardian = publishing._sql("""
            SELECT tgname FROM pg_trigger
             WHERE tgrelid='public.core_studynote'::regclass AND tgtype=34 AND tgenabled IN ('O','A')
               AND tgfoid='public.s015_refuse_row_mutation()'::regprocedure
        """)
        self.assertEqual([r[0] for r in guardian], ["study_note_keep_anchors"],
                         "A child guardian cannot stand in for the note's own BEFORE TRUNCATE guardian.")
        for model in (models.ReadingListEntry, models.StudyNoteBody, models.StudyNoteAct, models.StudyNote):
            table = connection.ops.quote_name(model._meta.db_table)
            if model is models.StudyNote:
                table += ", core_studynotebody, core_studynoteact"
            with self.subTest(table=table):
                with self.assertRaises(DatabaseError, msg="Bulk removal must be refused.") as caught:
                    with transaction.atomic():
                        publishing._sql(f"TRUNCATE TABLE {table}")
                self.assertEqual(caught.exception.__cause__.diag.message_primary,
                                 "S015 immutable or append-only row mutation refused",
                                 "The refusal must come from the immutable record guard.")
