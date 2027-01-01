"""Direction 781, box 1: what a new version does not do."""
from unittest.mock import patch

from django.test import override_settings

from core import models
from src.intevia.services import library_public as public
from tests import library_new_version_support as support


@override_settings(ALLOWED_HOSTS=["testserver"])
class NewVersionLimitsTests(support.NewVersionCase):
    def test_a_version_by_hand_is_never_public_by_itself_and_never_of_a_guide(self):
        """A version written by hand makes nothing public, each page says which version is, and INTEVIA's own guides have none by hand."""
        with patch("src.intevia.services.library_documents.GUIDES", frozenset({self.key})):
            self.assertNotContains(self.writer.get(self.page), "Write a new version")
            self.assertEqual(self.writer.get(self.address()).status_code, 404)
            self.assertEqual(self.writer.post(self.address(), dict(support.WORDS, content="By hand.")).status_code, 404)
        self.assertEqual(models.LibraryDocument.objects.get(document_key=self.key).resource.current_version_id, self.saved.version_id)
        with patch.object(public, "public_number", return_value=1):
            self.assertContains(self.writer.get(self.address()), "Version 1 is public. The public page keeps it")
            self.post(self.address(), "New words.")
            self.assertContains(self.writer.get(self.review), "The public page keeps it until Version 2 is signed off.")
            self.assertContains(self.publish("New."), "Version 1 is still the public one.")
        second = models.LibraryDocument.objects.get(document_key=self.key).resource.current_version_id
        self.assertFalse(models.LibraryPublicRequest.objects.filter(version_id=second).exists())
        self.assertIsNone(public.public_number(self.key), "Publishing alone makes nothing public.")
