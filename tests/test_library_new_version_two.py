"""Direction 781, box 1: two drafts of one next version."""
from django.test import override_settings
from django.urls import reverse

from core import models
from tests import library_new_version_support as support
from tests.test_f0_ui import Markup


@override_settings(ALLOWED_HOSTS=["testserver"])
class TwoDraftsTests(support.NewVersionCase):
    def test_two_people_write_the_next_version_and_no_words_are_lost(self):
        """Of two drafts of one next version one is kept; the other writer is told, keeps every word on the page, and can go on from there."""
        self.assertEqual(self.post(self.address(), "First words.").status_code, 303)
        told = self.writer.post(self.address(), dict(support.WORDS, content="Second words."))
        self.assertContains(told, "A draft of Version 2 was saved", status_code=409)
        self.assertEqual(told.context_data["form"]["content"].value(), "Second words.")
        draft = models.LibraryDocument.objects.get(document_key=self.key).resource.current_version
        self.assertEqual(draft.content, "First words.")
        self.publish("First.")
        # Begun from Version 1, sent when Version 2 is in force.
        told = self.writer.post(self.address(), dict(support.WORDS, content="Third words."))
        self.assertContains(told, "Version 2 was published while you were writing.", status_code=409)
        self.assertEqual(told.context_data["form"]["content"].value(), "Third words.")
        form, = Markup(told.content.decode()).select("form", classes=("library-add-form",))
        again = form["attrs"]["action"].partition("#")[0]
        self.assertEqual(again, self.address(2))
        sent = self.writer.post(again, dict(support.WORDS, content="Third words.", authoring_state=told.context_data["authoring_state"]))
        self.assertRedirects(sent, self.review + "?version=3", status_code=303)
        # An edit of a draft that another window has since saved again keeps its words too.
        edit = reverse("library_document_edit", args=[self.home.organism_id, self.key, draft.version_number])
        told = self.writer.post(edit, dict(support.WORDS, content="Fourth words."))
        self.assertContains(told, "A draft of Version 3 was saved", status_code=409)
        self.assertEqual(told.context_data["form"]["content"].value(), "Fourth words.")
