"""A founding document reads as a constitution: its title, its date and the Board's size in words."""

import json

from django.test import SimpleTestCase

from core import law_pages
from src.intevia.services import library_laws


def founding(**changes):
    return json.dumps({"title": "Constitution of Riverside Learning", "date": "2019-03-04",
                       "board_makeup": {"minimum": 3, "maximum": 7}} | changes)


class ConstitutionWordsTests(SimpleTestCase):
    def test_page_words(self):
        """C103-01. The law page says the document's date and the Board's size in sentences."""
        source = founding()
        self.assertEqual(law_pages._version_words(source, [(None, source)]),
                         "This document is dated 4 March 2019.\n"
                         "This version sets a minimum of 3 and a maximum of 7 trustees for the Board.")

    def test_list_words(self):
        """C103-02. The list of laws names the document by its own title, with its date and Board size."""
        document = library_laws.governing_document(founding())
        self.assertEqual(document["title"], "Constitution of Riverside Learning")
        self.assertEqual(library_laws.document_summary(document), "Dated 4 March 2019 · Board of 3 to 7 trustees")

    def test_unreadable_date_is_not_guessed(self):
        """C103-03. A document whose date cannot be read is shown as recorded, never half in words."""
        source = founding(date="4th of March")
        self.assertIs(law_pages._version_words(source, [(None, source)]), False)
