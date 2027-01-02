"""Direction 781, box 2: the marks belong to one reader, cost one question, and never keep a document away."""
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from src.intevia.services import personal_library, personal_library_reads as reads
from tests import library_new_version_support as support
from tests.test_library_document_publication import _args
from tests.test_library_document_reads import _publish
from tests.test_personal_library_records import request_for


@override_settings(ALLOWED_HOSTS=["testserver"])
class PrivateMarksTests(support.NewVersionCase):
    def test_only_the_reader_sees_their_marks_for_one_question_and_a_failure_keeps_the_page(self):
        """Nobody else sees a mark, a page of documents asks once, no shared copy is kept, and the pages open when the marks cannot be read."""
        library = reverse("organisation_library", args=[self.home.organism_id])
        request = request_for(self.member)
        personal_library.add_to_list(request, document_key=self.key, version_number=1)
        personal_library.create_note(request, note_key=uuid4(), document_key=self.key, version_number=1, words="Mine alone.")
        with CaptureQueriesContext(connection) as one:
            self.assertEqual(reads.marks(request, document_keys=[self.key])[self.key]["notes"], 1)
        keys = [self.key] + [_publish(_args(self.home, self.author)).document_key for _ in range(2)]
        with CaptureQueriesContext(connection) as three:
            self.assertEqual(set(reads.marks(request, document_keys=keys)), {self.key})
        self.assertEqual(len(three), len(one), "More documents ask no more questions.")
        self.assertEqual(sum("core_studynote" in query["sql"] for query in three), 1)

        for address in (library, self.page):
            mine, other = self.reader.get(address), self.writer.get(address)
            self.assertContains(mine, ">1 note</span>")
            self.assertIn("no-store", mine["Cache-Control"])
            for words in (">1 note</span>", ">To read</span>", "Mine alone."):
                self.assertNotContains(other, words)
            self.assertNotIn(b"1 note", self.client.get(address).content)
        with patch.object(reads, "_mark", side_effect=DatabaseError()):
            self.assertContains(self.reader.get(library), "Your own reading marks could not be read just now.")
            page = self.reader.get(self.page)
        self.assertContains(page, "Second line.")
        self.assertContains(page, "Your Reading List could not be opened.")
        self.assertContains(page, "Your notes on this document could not be counted just now.")
