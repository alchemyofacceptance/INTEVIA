"""Protect private Study Note routes, signed previews, pinned sources and owner takedown."""

import json
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, reading_list_pages
from src.intevia.services import personal_library as commands
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as library
from tests.test_personal_library_records import published_source, request_for
from tests.test_uc1_office_page import signed_in


def _write(saved):
    return reverse("study_note_write", args=[saved.document_key, saved.version_number])


def _preview(client, url, words):
    form = client.get(url)
    return client.post(url, {"state": form.context["state"], "action": "preview", "content": words})


def _save(preview):
    return dict(state=preview.context["state"], action="save", content=preview.context["encoded"],
                content__encoding="json-string")


class StudyNotePageTests(TransactionTestCase):
    def test_preview_and_retry(self):
        """U6-NOTE-01. Preview and returning to writing preserve escaped words without a save, then retry saves once."""
        _, person, saved, _ = published_source()
        client = signed_in(person)
        url = _write(saved)
        listing = reverse("my_study_notes")
        self.assertContains(client.get(listing), "You have no Study Notes yet.", msg_prefix="Start empty.")
        form = client.get(url)
        for marker in ("data-text-editor", "data-toolbar", 'name="content"', "You can write up to 25,000 words."):
            self.assertContains(form, marker, msg_prefix="The shared field must support visual and plain writing.")
        self.assertNotContains(form, "Read more")
        self.assertNotContains(form, "autofocus", msg_prefix="A focused plain field holds back the toolbar (capture AD).")
        words = "  **Opening**\r\n<script>Private</script>  "
        preview = _preview(client, url, words)
        self.assertContains(preview, "This is a preview.", msg_prefix="Make the unsaved state explicit.")
        self.assertContains(preview, "&lt;script&gt;", msg_prefix="Escape the preview.")
        self.assertNotContains(preview, "<script>Private", msg_prefix="Author text cannot become script.")
        post = _save(preview)
        self.assertEqual(json.loads(post["content"]), words, "Carry exact text through confirmation.")
        back = client.post(url, post | {"action": "edit"})
        self.assertContains(back, "Opening", msg_prefix="Return the text to the editor.")
        self.assertFalse(models.StudyNote.objects.exists(), "Preview and Edit must leave no anchor.")
        for _ in range(2):
            response = client.post(url, post)
            self.assertEqual(response.status_code, 302, "Both saves must return to the same note.")
            body = models.StudyNoteBody.objects.get()
            self.assertEqual(body.words, words, "Do not alter the submitted words.")
            detail = reverse("study_note", args=[body.note_id])
            self.assertEqual(response.url, detail + "#reading-result", "Return to the owner's saved note.")
            self.assertContains(client.get(detail), "Study Note saved.", msg_prefix="Announce the save.")
        self.assertEqual(models.StudyNoteAct.objects.count(), 1, "Retry must not duplicate the creation.")
        self.assertFalse(models.ReadingListEntry.objects.exists(), "No list entry is required or created.")

    def test_binding(self):
        """U6-NOTE-02. A preview cannot authorise altered words, another person, another publication or direct Save."""
        org, owner, first, _ = published_source()
        member = signed_in(laws.add_member(org))
        client = signed_in(owner)
        url = _write(first)
        second = library._publish(publishing._args(org, owner), first)
        state = client.get(url).context["state"]
        post = _save(_preview(client, url, "Reviewed"))
        for browser, path, data in ((client, url, post | {"content": json.dumps("Changed")}),
                                    (client, url, post | {"state": state}),
                                    (member, url, post), (client, _write(second), post)):
            self.assertEqual(browser.post(path, data).status_code, 400, "Refuse a mismatched review binding.")
        self.assertFalse(models.StudyNote.objects.exists(), "An unconfirmed input cannot leave a note.")
        client.handler.enforce_csrf_checks = True
        self.assertEqual(client.post(url, post).status_code, 403, "Even a valid binding requires CSRF.")
        self.assertFalse(models.StudyNoteAct.objects.exists(), "No refused save may append an act.")

    def test_versions(self):
        """U6-NOTE-03. One card per version, current first, and the correction link names the exact admitted publication."""
        org, person, first, source = published_source()
        client = signed_in(person)
        request = request_for(person)
        url = reverse("document_study_notes", args=[first.document_key])
        self.assertContains(client.get(url), "You have no Study Notes on this document yet.",
                            msg_prefix="A person without notes can start on this document.")
        old = commands.create_note(request, note_key=uuid4(), words="Original", **source)
        for _ in range(2):
            commands.create_note(request, note_key=uuid4(), words="Another", **source)
        second = library._publish(publishing._args(org, person), first)
        earlier = client.get(url)
        self.assertContains(earlier, "You have no notes on Version 2.", msg_prefix="Explain why no card is current.")
        self.assertNotContains(earlier, "(current)", msg_prefix="No old group is marked current.")
        self.assertContains(earlier, "Write a Study Note on Version 2", count=1,
                            msg_prefix="Offer a note on the current version once.")
        commands.create_note(request, note_key=uuid4(), document_key=first.document_key,
                             version_number=second.version_number, words="Current")
        grouped = client.get(url)
        older = reverse("library_document_version", args=[first.document_key, 1])
        self.assertContains(grouped, f'3 notes · <a href="{older}">Open Version 1</a>',
                            msg_prefix="Count only live notes by publication; an older card opens its version.")
        self.assertContains(grouped, "(current)", count=1, msg_prefix="Only the current card is marked current.")
        self.assertContains(grouped, ">Version 2 (current)</h2>", msg_prefix="Keep the latest group separate.")
        self.assertContains(grouped, '<p class="meta">1 note</p>', msg_prefix="The current card adds no duplicate route.")
        self.assertContains(grouped, "Write a Study Note on Version 2", count=1,
                            msg_prefix="The write button sits once, inside the current card (capture AA).")
        html = grouped.content.decode()
        marks = [html.find(">Version 2 (current)</h2>"), html.find("Write a Study Note on Version 2"),
                 html.find(">Version 1</h2>")]
        self.assertTrue(all(i >= 0 for i in marks) and marks == sorted(marks),
                        "The current card comes first and holds the write button.")
        self.assertContains(grouped, "<strong>Original</strong>", msg_prefix="Each note opens with its own words.")
        self.assertNotContains(grouped, "Back to document", msg_prefix="The document link at the top opens it.")
        detail = client.get(reverse("study_note", args=[old]))
        newer = reverse("library_document_version", args=[first.document_key, 2])
        self.assertContains(detail, f'Your note is on Version 1. <a href="{newer}">Version 2</a> is available.',
                            msg_prefix="The template must link to the exact newer publication.")
        self.assertContains(detail, url, msg_prefix="Only an admitted source offers the grouped view.")
        self.assertFalse(models.LibraryDocumentViewCount.objects.exists(), "No note lookup counts a document view.")

    def test_edit_and_remove(self):
        """U6-NOTE-06. Stale edits cannot overwrite a correction and takedown removes only the writing."""
        _, owner, _, source = published_source()
        request = request_for(owner)
        entry = commands.add_to_list(request, **source)
        key = commands.create_note(request, note_key=uuid4(), words="First", **source)
        client = signed_in(owner)
        edit = reverse("study_note_edit", args=[key])
        remove = reverse("study_note_remove", args=[key])
        earlier = _save(_preview(client, edit, "Stale"))
        current = _save(_preview(client, edit, "Second"))
        self.assertEqual(client.post(edit, current).status_code, 302, "Commit the reviewed edit.")
        self.assertEqual(client.post(edit, earlier).status_code, 400, "Refuse the stale edit.")
        detail = client.get(reverse("study_note", args=[key])).content.decode()
        order = [detail.find(f'href="{edit}">Edit</a>'), detail.find(">Back to My Study Notes</a>"),
                 detail.find(f'<a class="button danger" id="remove-note" href="{remove}">Remove note</a>')]
        self.assertTrue(all(i >= 0 for i in order) and order == sorted(order),
                        "Edit, Back to My Study Notes, then Remove note in red, last (captures Y3 and Z).")
        confirm = client.get(remove)
        self.assertContains(confirm, "Second", msg_prefix="Identify the note from its current opening.")
        self.assertContains(confirm, "A record that you removed the note will remain.", msg_prefix="Explain takedown.")
        for path in (reverse("my_study_notes"), reverse("study_note", args=[key]), edit, remove):
            head = client.head(path)
            self.assertEqual((head.status_code, head.content), (200, b""), "HEAD never performs the action.")
            self.assertIn("private", head["Cache-Control"], "Keep personal responses private.")
            self.assertIn("no-store", head["Cache-Control"], "Never store a personal page in a cache.")
        self.assertEqual(models.StudyNoteAct.objects.count(), 2, "Safe reads and refusals must append nothing.")
        self.assertEqual(client.post(remove, {}).status_code, 404, "Require confirmation.")
        for _ in range(2):
            self.assertEqual(client.post(remove, {"confirm": "remove"}).status_code, 302, "Removal is replayable.")
        result = client.get(reverse("my_study_notes"))
        self.assertContains(result, "Study Note removed.", msg_prefix="Confirm removal without repeating the body.")
        self.assertNotContains(result, "Second", msg_prefix="No removed opening may remain.")
        self.assertFalse(models.StudyNoteBody.objects.filter(pk=key).exists(), "The text must be gone.")
        self.assertTrue(models.ReadingListEntry.objects.filter(pk=entry).exists(), "Keep the Reading List entry.")
        self.assertCountEqual(models.StudyNoteAct.objects.filter(note_id=key).values_list("action", flat=True),
                              ["CREATE", "EDIT", "REMOVE"], "Retain the owner's three acts.")
        self.assertEqual(client.get(edit).status_code, 404, "The removed note cannot be reopened.")

    def test_field_and_parser(self):
        """U6-NOTE-07. The word cap retains the submitted words and parser refusals precede source reads."""
        _, owner, saved, _ = published_source()
        client = signed_in(owner)
        url = _write(saved)
        words = "word " * 25000 + "sentinel"
        over = _preview(client, url, words)
        self.assertContains(over, "A Study Note can be up to 25,000 words.", status_code=400,
                            msg_prefix="Give the exact field limit.")
        self.assertContains(over, words, status_code=400, msg_prefix="Preserve the complete submitted text.")
        self.assertContains(over, 'aria-describedby="note-errors"', status_code=400, msg_prefix="Associate the error.")
        self.assertContains(_preview(client, url, "  "), "Enter your Study Note.", status_code=400,
                            msg_prefix="Keep a path back from an empty note.")
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=8):
            with patch.object(reading_list_pages.reads, "admitted_source", side_effect=AssertionError("Unexpected read")):
                with self.assertLogs(reading_list_pages._log, level="WARNING") as logs:
                    rejected = client.post(url, {"content": "private parser sentinel"})
        self.assertEqual(rejected.status_code, 400, "Reject the oversized request before source lookup.")
        self.assertEqual(logs.records[0].getMessage(), "Study Notes refused. The request could not be parsed.",
                         "Use a fixed console cause without submitted data.")
        self.assertFalse(models.StudyNote.objects.exists(), "No validation failure can save a note.")
