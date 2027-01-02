"""Direction 781, box 1: the next version of a published document, from its button to the path."""
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse

from core import models
from src.intevia.services import personal_library
from tests import library_new_version_support as support
from tests.test_f0_ui import Markup
from tests.test_personal_library_records import request_for


@override_settings(ALLOWED_HOSTS=["testserver"])
class NewVersionTests(support.NewVersionCase):
    def test_the_new_version_is_written_from_the_words_in_force_and_readers_keep_those_until_it_is_published(self):
        """A publisher writes the next version from the words in force; a reader has no button, no address, no draft, and the old words until it is published."""
        self.assertContains(self.writer.get(self.page), "Write a new version")
        self.assertNotContains(self.reader.get(self.page), "Write a new version")
        for method in (self.reader.get, self.reader.post, self.client.post):
            self.assertIn(method(self.address()).status_code, (302, 404))
        opened = self.writer.get(self.address())
        self.assertEqual(Markup(opened.content.decode()).select("h1")[0]["text"], "Write a new version")
        self.assertEqual(opened.context_data["form"]["content"].value(), self.saved.draft.content)
        self.assertRedirects(self.post(self.address(), "The fee is 12."), self.review + "?version=2", status_code=303)
        self.assertContains(self.writer.get(self.review), "This will be Version 2.")
        self.reader.post(reverse("reading_list_add"), {"document": str(self.key), "publication": "1", "address": "latest"})
        personal_library.create_note(request_for(self.member), note_key=uuid4(), document_key=self.key, version_number=1, words="Mine.")
        shown = self.reader.get(self.page)
        self.assertEqual((shown.context["document"]["version_number"], shown.context["document"]["content"]), (1, self.saved.draft.content))
        self.assertNotContains(shown, "Review and publish")
        self.assertContains(self.writer.get(self.page), "Go on writing")
        self.assertContains(self.publish("The fee rose."), "Document published.")
        path = self.reader.get(self.page)
        for words in ("The fee is 12.", "The fee rose.", "Version 1", "Version 2"):
            self.assertContains(path, words)
        old = models.LibraryResourceVersion.objects.get(pk=self.saved.version_id)
        self.assertEqual(old.content, self.saved.draft.content, "A sealed version is never changed.")
        # What rests on Version 1 stays on it, and says that Version 2 is there.
        self.assertContains(self.reader.get(reverse("my_reading_list")), "Added at Version 1. Current version: 2.")
        self.assertContains(self.reader.get(reverse("document_study_notes", args=[self.key])), "Version 1")
        note = models.StudyNote.objects.get()
        self.assertContains(self.reader.get(reverse("study_note", args=[note.pk])), ">Version 2</a> is available.")
