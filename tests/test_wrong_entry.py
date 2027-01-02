"""A wrong entry is put right by the Board: what the page offers, and when the Board may be asked to confirm again."""
from datetime import datetime, timedelta, timezone

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core import board_confirmation as confirmation

ENTERED = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def asking(days, *, carried=None, ended=None):
    result = None if carried is None else {"carried": carried, "at": (ENTERED + timedelta(days=ended)).isoformat()}
    return {"thread": days, "asked": ENTERED + timedelta(days=days), "result": result}


def document(corrected=None):
    return {"entered_at": ENTERED, "corrected_at": None if corrected is None else ENTERED + timedelta(days=corrected)}


class WrongEntryTests(SimpleTestCase):
    def test_after_a_lost_vote_and_a_carried_correction_the_document_waits_to_be_asked_about_again(self):
        """TAR-1: direction 125 box 3. A lost asking stops covering a document once a later version is carried."""
        lost = asking(1, carried=False, ended=4)
        self.assertIsNone(confirmation._asked_in(document(corrected=9), [lost]))

    def test_after_a_lost_vote_the_document_waits_even_with_nothing_corrected(self):
        """TAR-1: direction 213, box 1, which replaces direction 121 box 3. A vote the Board did not carry covers
        nothing, corrected or not, so the Board can be asked again. A question still with the Board covers."""
        lost, running = asking(1, carried=False, ended=4), asking(1)
        self.assertIsNone(confirmation._asked_in(document(), [lost]))
        self.assertIs(confirmation._asked_in(document(), [running]), running)

    def test_a_carried_confirmation_is_not_reopened_by_a_later_version(self):
        """TAR-1: direction 125 box 3. A document the Board confirmed stays confirmed when it is revised later."""
        carried = asking(1, carried=True, ended=4)
        self.assertIs(confirmation._asked_in(document(corrected=9), [carried]), carried)

    def test_the_asking_made_after_the_correction_covers_the_document(self):
        """TAR-1: direction 125 box 3. Once asked again after the correction, that asking is the one the page shows."""
        lost, again = asking(1, carried=False, ended=4), asking(12)
        self.assertIs(confirmation._asked_in(document(corrected=9), [lost, again]), again)

    def test_the_page_offers_the_way_to_correct_the_copy_only_where_there_is_one(self):
        """TAR-1: VU3. Something is wrong here names the choice and links to main's own Suggest a revision."""
        page = render_to_string("core/components/wrong_entry.html", {"wrong_here": {"copy_wrong_url": "/suggest/"}})
        self.assertIn("Something is wrong here", page)
        self.assertIn("INTEVIA's copy is wrong", page)
        self.assertIn('href="/suggest/"', page)
        self.assertEqual(render_to_string("core/components/wrong_entry.html", {"wrong_here": None}).strip(), "")

    def test_a_corrected_document_is_listed_as_it_stands_now_and_the_vote_speaks_for_that_version_alone(self):
        """Direction 201, box 1. After the Board has carried a correction, the next asking lists and links the
        corrected version, and links the version first entered too. Once that vote carries, the corrected version
        reads as confirmed and the first version does not."""
        from unittest.mock import patch
        from uuid import UUID
        org, first, second = UUID(int=1), str(UUID(int=11)), str(UUID(int=12))
        row = document(corrected=9) | {
            "id": 5, "version": 50, "binding": first, "bindings": [first, second], "board": UUID(int=2), "board_open": True,
            "entered_by": "Rowan Fell", "content": "Reserves\n\nThree months.", "current_content": "Corrected reserves\n\nSix months.",
            "versions": [{"binding": first, "version": 50, "number": 1, "content": "Reserves\n\nThree months."},
                         {"binding": second, "version": 51, "number": 2, "content": "Corrected reserves\n\nSix months."}]}
        with patch.object(confirmation.library_policy, "recorded_as_own", return_value=None), \
                patch.object(confirmation.first_laws, "line", return_value="Management Policy."):
            line = confirmation._listed([row], "Riverside", org)[0]
        self.assertIn("- Corrected reserves", line)
        self.assertIn("This is version 2, as the Board corrected it on", line)
        self.assertIn("Version 1, as first entered, stays on the record.", line)

        carried = asking(12, carried=True, ended=14) | {"thread": UUID(int=3)}
        with patch.object(confirmation, "documents", return_value=[row]), \
                patch.object(confirmation, "askings", return_value=[carried]), \
                patch.object(confirmation, "lists", return_value={str(carried["thread"]): {51: 5}}), \
                patch.object(confirmation, "_rule_panel", return_value=None):  # No rule was named in these motions.
            now = confirmation.status(org, second, lambda: True)
            then = confirmation.status(org, first, lambda: True)
            links = confirmation.panel(org, carried["thread"])
        self.assertEqual([(one["title"], one["version"], one["url"], one["first_url"]) for one in links],
                         [("Corrected reserves", 2, f"/intevia/{org}/laws/{second}/versions/2/", f"/intevia/{org}/laws/{first}/versions/1/")])
        self.assertTrue(now["line"].startswith("Confirmed by the Board on "))
        self.assertTrue(then["line"].startswith("The Board confirmed version 2 of this document on "))
        self.assertTrue(then["line"].endswith("It did not confirm this version."))

    def test_the_list_names_each_version_by_that_versions_own_title(self):
        """Direction 206, A1 part 3. The Board was asked about version 2, "Corrected reserves". A version 3 has been
        carried since. The Topic's list still names version 2 by its own title, not by the first or the latest."""
        from unittest.mock import patch
        from uuid import UUID
        org, thread = UUID(int=1), UUID(int=3)
        said = ["Reserves", "Corrected reserves", "Reserves and savings"]
        bindings = [str(UUID(int=11 + at)) for at in range(3)]
        row = document(corrected=9) | {
            "id": 5, "version": 50, "binding": bindings[0], "bindings": bindings, "content": said[0] + "\n\nWords.",
            "current_content": said[2] + "\n\nWords.",
            "versions": [{"binding": one, "version": 50 + at, "number": at + 1, "content": said[at] + "\n\nWords."}
                         for at, one in enumerate(bindings)]}
        for at, title in enumerate(said):
            with patch.object(confirmation, "documents", return_value=[row]), \
                    patch.object(confirmation, "lists", return_value={str(thread): {50 + at: 5}}), \
                    patch.object(confirmation, "_rule_panel", return_value=None):
                listed = confirmation.panel(org, thread)
            self.assertEqual([(one["title"], one["version"]) for one in listed], [(title, at + 1)])
