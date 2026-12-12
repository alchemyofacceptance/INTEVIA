"""Authority, privacy, validation and concurrency witnesses for personal Library commands."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.db import DatabaseError, connection, connections, transaction
from django.test import RequestFactory, TransactionTestCase, override_settings

from core import models
from core.text_editor_field import TextEditorField
from src.intevia.services import organism_membership_service as memberships
from src.intevia.services import personal_library as personal
from tests import cq_authority_support, s015_0021_support as support, test_c1b_departure
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing
from tests.test_personal_library_records import bind, published_source, request_for


class PersonalCommandTests(TransactionTestCase):
    def refused(self, code, command, request, **kwargs):
        with self.assertLogs(personal._log, level="WARNING") as logged:
            with self.assertRaises(personal.PersonalLibraryRefused, msg="The personal command must be refused.") as error:
                command(request, **kwargs)
        self.assertEqual(error.exception.code, code, "The refusal must come from the intended guard.")
        self.assertTrue(logged.output, "A refusal must give a safe console cause.")
        return logged.output

    def test_other_owner(self):
        """U6-CMD-01. Two signed-in people can write independently but cannot target each other’s rows."""
        org, first, _, source = published_source()
        second = laws.add_member(org)
        mine = request_for(first)
        theirs = RequestFactory().post("/", {"owner": first.pk, "credential": first.credential.pk})
        theirs.user = second.credential
        key = personal.create_note(mine, note_key=uuid4(), words="Private original", **source)
        entry = personal.add_to_list(mine, **source)
        other = personal.add_to_list(theirs, **source)
        self.assertNotEqual(entry, other, "The second person must be able to add the same document independently.")
        self.assertTrue(models.ReadingListEntry.objects.filter(owner=second, pk=other).exists(),
                        "Posted owner fields must not select the writer.")
        for command, data in (
            (personal.set_reading_status, dict(entry_key=entry, status="FINISHED")),
            (personal.remove_from_list, dict(entry_key=entry)),
            (personal.edit_note, dict(note_key=key, words="Private replacement", expected_revision=1)),
            (personal.remove_note, dict(note_key=key)),
        ):
            with self.subTest(command=command.__name__):
                lines = self.refused("UNAVAILABLE", command, theirs, **data)
                for line in lines:
                    self.assertFalse(any(value in line for value in ("Private original", "Private replacement",
                                                                     str(key), str(entry), str(first.identity_id))),
                                     "The console must not disclose personal text or keys.")
        collision = self.refused("CONFLICT", personal.create_note, theirs, note_key=key,
                                 words="Other text", **source)
        self.assertTrue(any("23505" in line for line in collision), "Key collision must identify the unique violation.")
        self.assertFalse(any(str(key) in line or "Other text" in line for line in collision),
                         "Database diagnostics must exclude keys and writing.")
        with patch.object(personal, "_locked_note", return_value=models.StudyNote.objects.get(pk=key)), \
                patch.object(personal, "_owned_body", return_value=models.StudyNoteBody.objects.filter(note_id=key)):
            denied_lines = self.refused("OWNER", personal.remove_note, theirs, note_key=key)
        self.assertTrue(any("42501" in line for line in denied_lines), "The owner trigger must log its SQLSTATE.")
        with transaction.atomic():
            bind(second)
            self.assertEqual(publishing._sql("SELECT public.library_private_actor()")[0][0], second.pk,
                             "The second login must bind successfully before checking the owner trigger.")
            with self.assertRaises(DatabaseError, msg="Direct changes to another person’s note must fail.") as denied:
                with transaction.atomic():
                    models.StudyNoteBody.objects.filter(note_id=key).update(words="Attempt")
            self.assertIn("Study Note is unavailable", denied.exception.__cause__.diag.message_primary,
                          "The database must reject the wrong owner independently of the service.")
            with self.assertRaises(DatabaseError, msg="An unrelated login must not set a reading status.") as entry_error:
                with transaction.atomic():
                    models.ReadingListEntry.objects.filter(pk=entry).update(status="READING", status_set_by=second)
            self.assertIn("Reading List entry is unavailable", entry_error.exception.__cause__.diag.message_primary,
                          "The entry owner guard must reject the other login.")
        self.assertEqual(models.StudyNoteBody.objects.get(note_id=key).words, "Private original",
                         "The first learner’s writing must survive every refused change.")
        self.assertEqual(models.ReadingListEntry.objects.get(pk=entry).status, "NOT_STARTED",
                         "The first learner’s list must survive every refused change.")
        self.assertEqual(personal.remove_note(mine, note_key=key), key, "The original owner must retain control.")

    def test_sign_in_and_severance(self):
        """U6-CMD-02. A missing login or a severance receipt closes personal access even with a stale link."""
        _, owner, _, source = published_source()
        signed_in = request_for(owner)
        key = personal.create_note(signed_in, note_key=uuid4(), words="Retained", **source)
        missing = RequestFactory().post("/")
        self.refused("LOGIN", personal.remove_note, missing, note_key=key)
        missing.user = AnonymousUser()
        self.refused("LOGIN", personal.remove_note, missing, note_key=key)
        with transaction.atomic():
            publishing._sql("INSERT INTO public.core_identityresolutionsevered (identity_id) VALUES (%s)", [owner.pk])
            self.refused("LOGIN", personal.remove_note, signed_in, note_key=key)
            self.assertTrue(models.StudyNoteBody.objects.filter(note_id=key).exists(),
                            "The severed connection must not authorise removing the writing.")
            transaction.set_rollback(True)

    def test_source_lost(self):
        """U6-CMD-03. Departure blocks fresh admissions but preserves control over existing personal writing."""
        org, _, saved, source = published_source()
        reader = laws.add_member(org)
        request = request_for(reader)
        key = personal.create_note(request, note_key=uuid4(), words="While a member", **source)
        self.assertFalse(models.ReadingListEntry.objects.filter(owner=reader).exists(),
                         "Writing a note must never add a document automatically.")
        membership = models.OrganismMembership.objects.get(living_organism=org, identity=reader)
        service = memberships.OrganismMembershipService(authority=cq_authority_support.authority(),
                                                        clock=support.database_now)
        service.leave_organism(test_c1b_departure.DepartureTests().command(membership))
        self.assertEqual(personal.create_note(request, note_key=key, words="While a member", **source),
                         key, "A retry after departure must acknowledge the original save.")
        self.assertEqual(models.StudyNoteAct.objects.filter(note_id=key).count(), 1,
                         "A retry after departure must never duplicate the receipt.")
        self.refused("SOURCE", personal.create_note, request, note_key=uuid4(), words="After leaving", **source)
        self.refused("SOURCE", personal.add_to_list, request, **source)
        personal.edit_note(request, note_key=key, words="My own correction", expected_revision=1)
        note = models.StudyNote.objects.get(pk=key)
        self.assertEqual((note.source_version_id, note.body.words), (saved.version_id, "My own correction"),
                         "A former member can edit a note without changing its exact source.")
        personal.remove_note(request, note_key=key)
        self.assertCountEqual(note.acts.values_list("action", flat=True), ["CREATE", "EDIT", "REMOVE"],
                              "A former member must retain the same takedown right.")

    def test_editor_boundary(self):
        """U6-CMD-04. Blank, malformed and oversized input cannot replace valid lossless Markdown."""
        _, owner, _, source = published_source()
        request = request_for(owner)
        self.assertEqual(settings.DATA_UPLOAD_MAX_MEMORY_SIZE, 2621440,
                         "Review the deployed request boundary if Django’s inherited setting changes.")
        text = "  **Café**\r\n"
        key = personal.create_note(request, note_key=uuid4(), words=text, **source)
        field = TextEditorField()
        bad = field.widget.value_from_datadict({"words": "{", "words__encoding": "json-string"}, {}, "words")
        for case, value in (("blank", " \ufeff\n"), ("nul", "a\x00b"), ("surrogate", chr(0xD800)),
                            ("transport", bad), ("non-text", 42)):
            with self.subTest(case=case):
                self.refused("TEXT", personal.edit_note, request, note_key=key, words=value, expected_revision=1)
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=len(text.encode("utf-8"))):
            personal.edit_note(request, note_key=key, words=text, expected_revision=1)
            self.refused("TEXT", personal.create_note, request, note_key=uuid4(), words=text + "a", **source)
        body = models.StudyNoteBody.objects.get(note_id=key)
        self.assertEqual((body.words, body.grammar), (field.clean(text), "simple Markdown 1"),
                         "Whitespace and Unicode must survive the shared field and storage.")
        self.assertEqual(models.StudyNoteAct.objects.filter(actor=owner).count(), 1,
                         "Invalid requests and unchanged text must append no act.")
        with patch.object(personal, "_publication", side_effect=DatabaseError("sensitive database parameters")):
            lines = self.refused("DATABASE", personal.add_to_list, request, **source)
        self.assertFalse(any("sensitive database parameters" in line for line in lines),
                         "A database refusal must not log its underlying parameters.")

    def test_competing_edit_remove(self):
        """U6-CMD-05. A second connection removing a note waits for an uncommitted edit and records both acts."""
        _, owner, _, source = published_source()
        request = request_for(owner)
        key = personal.create_note(request, note_key=uuid4(), words="First", **source)
        worker_pid = Queue()

        def remove():
            try:
                with transaction.atomic():
                    publishing._sql("SET LOCAL lock_timeout = '10s'")
                    worker_pid.put(publishing._sql("SELECT pg_backend_pid()")[0][0])
                    # Take the note lock before any identity lock in this competing transaction.
                    bind(owner)
                    personal._locked_note(owner, key)
                    return personal.remove_note(request_for(owner), note_key=key)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                personal.edit_note(request, note_key=key, words="Committed first", expected_revision=1)
                pending = pool.submit(remove)
                pid = worker_pid.get(timeout=5)
                pause = Event()
                for _ in range(200):
                    if publishing._sql("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])[0][0]:
                        break
                    if pending.done():
                        pending.result()
                        self.fail("Removal completed while the edit still held the note.")
                    pause.wait(0.02)
                else:
                    self.fail("The competing removal must be observed waiting for this edit.")
            self.assertEqual(pending.result(timeout=10), key, "Removal must complete after edit commit.")
        self.assertFalse(models.StudyNoteBody.objects.filter(note_id=key).exists(), "A concurrent edit cannot revive text.")
        self.assertCountEqual(models.StudyNoteAct.objects.filter(note_id=key).values_list("action", flat=True),
                              ["CREATE", "EDIT", "REMOVE"], "The committed edit and removal must each leave one act.")

    def test_word_limit(self):
        """U6-CMD-06. Both saves count visible words, refuse the first excess word and protect the console."""
        _, owner, _, source = published_source()
        request = request_for(owner)
        exact = "# **Private**\n- " + "word " * 24998 + "end"
        key = personal.create_note(request, note_key=uuid4(), words=exact, **source)
        revised = exact.replace("Private", "Changed")
        personal.edit_note(request, note_key=key, words=revised, expected_revision=1)
        for command, args in ((personal.create_note, dict(note_key=uuid4(), **source)),
                              (personal.edit_note, dict(note_key=key, expected_revision=2))):
            lines = self.refused("WORDS", command, request, words=exact + " sentinel", **args)
            self.assertEqual([line.split(":")[-1] for line in lines],
                             ["Personal Library request refused. A Study Note can be up to 25,000 words."],
                             "The console must contain only the fixed limit cause.")
        self.assertEqual(models.StudyNoteBody.objects.get(note_id=key).words, revised,
                         "The exact limit must be accepted on edit and the excess must leave it unchanged.")
        self.assertEqual(models.StudyNoteAct.objects.filter(actor=owner).count(), 2,
                         "Only the two boundary saves may leave receipts.")
