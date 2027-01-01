"""Direction 781, box 2: a document and the Library's list say what the reader has on it."""
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse

from core import models
from src.intevia.services import personal_library
from tests import library_new_version_support as support
from tests.test_personal_library_records import request_for


@override_settings(ALLOWED_HOSTS=["testserver"])
class MarksTests(support.NewVersionCase):
    def note(self, words):
        return personal_library.create_note(request_for(self.member), note_key=uuid4(), document_key=self.key, version_number=1, words=words)

    def test_the_document_and_the_list_say_the_status_and_the_notes(self):
        """The card and the list go from nothing, to a status and one note, to two notes and an earlier version, and each button opens what it names."""
        library = reverse("organisation_library", args=[self.home.organism_id])
        notes = reverse("document_study_notes", args=[self.key])
        page = self.reader.get(self.page)
        self.assertContains(page, "You have no notes on this document.")
        self.assertNotContains(page, notes, msg_prefix="No button leads to an empty page.")
        self.assertNotContains(self.reader.get(library), "reading-marks")

        request = request_for(self.member)
        entry = personal_library.add_to_list(request, document_key=self.key, version_number=1)
        self.note("The first words of **my** note.")
        page = self.reader.get(self.page)
        for words in (">To read</span> Added ", "Change the status", f"#entry-{entry}", ">1 note</span>", "The first words of my note.", "Read my note", "Write another", notes):
            self.assertContains(page, words)
        self.assertContains(self.reader.get(reverse("my_reading_list")), f'id="entry-{entry}"')

        personal_library.set_reading_status(request, entry_key=entry, status="READING")
        newest = self.note("Newer words.")
        page = self.reader.get(self.page)
        for words in ('class="tag ok">Reading</span>', ">2 notes</span>", "The newest, ", reverse("study_note", args=[newest]), "Read my 2 notes"):
            self.assertContains(page, words)
        listed = self.reader.get(library)
        for words in ('class="tag ok">Reading</span>', ">2 notes</span>"):
            self.assertContains(listed, words)

        self.post(self.address(), "New words.")
        self.publish("New.")
        self.assertContains(self.reader.get(self.page), "The newest is on Version 1. You are reading Version 2.")
        self.assertEqual(models.StudyNote.objects.count(), 2)
