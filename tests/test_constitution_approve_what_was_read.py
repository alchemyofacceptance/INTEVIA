"""Direction 140, box 4: approve what was read. An approval is taken only for the copy the form showed, and the corrected title is the title in the law and the Library."""

import threading
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse

from core import models
from core.founding import constitution_import, constitution_words as words
from tests import test_constitution_import as imports
from tests import test_constitution_reader as documents


class ApproveWhatWasReadTests(TransactionTestCase):
    def setUp(self):
        imports.ConstitutionImportTests.setUp(self)

    send, address, check_all, germinate, birth = (getattr(imports.ConstitutionImportTests, name) for name in (
        "send", "address", "check_all", "germinate", "birth"))

    def form(self, **said):
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo, approved_at__isnull=True)
        page = self.client.get(self.address("founding-constitution-approve"))
        data = {f"fact-{fact.pk}": "yes" for fact in copy.facts.filter(clause__isnull=True)}
        return copy, {**data, "checked": "yes", "revision": page.context["revision"], **said}

    def test_a_clause_added_after_the_approval_page_was_opened_is_not_approved_unread(self):
        """TAR-1, direction 140, box 4: the reported fault was a clause becoming law unread. A stale approval returns to the list with a warning and approves nothing; a fresh approval succeeds."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        copy, data = self.form()
        adding = self.address("founding-constitution-add")
        self.client.post(adding, {"number": "99", "heading": "Meetings", "words": "The trustees meet on Thursdays.",
                                  "after": "0", "shown": self.client.get(adding).context.get("shown", "")})
        answer = self.client.post(self.address("founding-constitution-approve"), data, follow=True)
        self.assertRedirects(answer, self.list)
        self.assertContains(answer, "The copy changed after you opened the approval page, so nothing was approved.")
        copy.refresh_from_db()
        self.assertIsNone(copy.approved_at)
        copy, data = self.form()
        self.client.post(self.address("founding-constitution-approve"), data)
        copy.refresh_from_db()
        self.assertIsNotNone(copy.approved_at)

    def test_an_edit_still_in_hand_when_the_copy_is_approved_is_refused_at_the_lock(self):
        """TAR-1, direction 140, box 4, approval-lock case: the reported fault was an edit proceeding after approval. The edit's lock refuses an already approved copy and the number of clauses remains unchanged."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        copy, data = self.form()
        clauses = copy.clauses.count()
        self.client.post(self.address("founding-constitution-approve"), data)
        with self.assertRaises(constitution_import.CopyClosed), constitution_import._held(copy):
            self.fail("An approved copy was opened for an edit.")
        self.assertEqual(copy.clauses.count(), clauses)

    def test_the_title_the_founder_corrected_is_the_title_in_the_law_and_the_library(self):
        """TAR-1, direction 140, box 4: the reported fault was the law retaining the title the founder rejected. The corrected title begins the approved wording and appears in the organisation's Library after birth."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        copy, data = self.form()
        title = copy.facts.get(key="title", clause__isnull=True)
        data.update({f"fact-{title.pk}": "no", f"entered-{title.pk}": "Constitution of the Elm Road Youth and Community Club"})
        self.client.post(self.address("founding-constitution-approve"), data)
        copy.refresh_from_db()
        self.assertTrue(words.wording(copy).startswith("# Constitution of the Elm Road Youth and Community Club\n"))
        self.germinate()
        self.birth()
        library = self.client.get(reverse("organisation_library", args=[self.lo.organism_id]))
        self.assertContains(library, "Constitution of the Elm Road Youth and Community Club")

    def test_a_clause_added_while_the_approval_page_is_being_made_waits_until_the_page_is_made(self):
        """TAR-1: Alpha-9's case. A clause added between the page's count and the page's name let him approve eight clauses seeing seven, and Birth made the eighth law. The page is now made at one moment under the copy's lock: an Add that arrives meanwhile waits, and the page it missed no longer approves."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo)
        before, added, count = copy.clauses.filter(left_out_note="").count(), threading.Event(), constitution_import._summary

        def add():
            try:
                with constitution_import._held(copy):
                    models.ConstitutionClause.objects.create(
                        reading=copy, position=copy.clauses.count() + 1, number="99",
                        words="The trustees meet on Thursdays.", checked=True, added_by_person=True)
            finally:
                connection.close()
                added.set()

        def counted_while_an_add_arrives(reading):
            found = count(reading)
            threading.Thread(target=add).start()
            self.assertFalse(added.wait(1), "A clause was added while the approval page was being made.")
            return found

        with mock.patch.object(constitution_import, "_summary", side_effect=counted_while_an_add_arrives):
            page = self.client.get(self.address("founding-constitution-approve"))
        self.assertTrue(added.wait(10), "The Add never went through once the page was made.")
        self.assertEqual(page.context["summary"]["clauses"], before)
        data = {f"fact-{fact.pk}": "yes" for fact in copy.facts.filter(clause__isnull=True)}
        answer = self.client.post(self.address("founding-constitution-approve"),
                                  {**data, "checked": "yes", "revision": page.context["revision"]})
        self.assertRedirects(answer, self.list, fetch_redirect_response=False)
        copy.refresh_from_db()
        self.assertIsNone(copy.approved_at)

    def test_an_old_page_never_writes_on_another_clause(self):
        """Direction 209, A1. The founder has clause 5 open in one window and joins clause 3 to clause 2 in another.
        Every clause after it moves up. The old window's Save, Leave out, Join and Split each named a place in the
        list and not a clause, so they wrote on another clause. Now each says that the copy changed, and changes nothing."""
        self.send(documents.ELM_ROAD)
        clauses = models.ConstitutionClause.objects.filter(reading__living_organism=self.lo)
        fifth = clauses.get(position=5)
        pages = {"save": self.address("founding-constitution-clause", 5), "add": self.address("founding-constitution-add"),
                 **{do: self.address("founding-constitution-divide", 5, do) for do in ("leave-out", "join", "split")}}
        shown = {name: self.client.get(page).context.get("shown", "") for name, page in pages.items()}
        joining = self.address("founding-constitution-divide", 3, "join")
        self.client.post(joining, {"shown": self.client.get(joining).context.get("shown", "")})
        after = list(clauses.order_by("position").values_list("number", "words", "checked", "left_out_note"))
        self.assertNotEqual(after[4][0], fifth.number, "Another clause now stands fifth.")
        typed = {"save": {"number": fifth.number, "heading": fifth.heading, "words": fifth.words},
                 "leave-out": {"note": "Replaced by the 2023 resolution."}, "join": {},
                 "split": {"at": "1", "named": "1", "number-1": "5A", "heading-1": ""},
                 "add": {"number": "99", "heading": "Meetings", "words": "The trustees meet on Thursdays.", "after": "5"}}
        for name, page in pages.items():
            with self.subTest(name):
                answer = self.client.post(page, {**typed[name], "shown": shown[name]}, follow=True)
                self.assertEqual(list(clauses.order_by("position").values_list("number", "words", "checked", "left_out_note")),
                                 after, "An old page wrote on a clause it never showed.")
                self.assertContains(answer, "The copy changed while this page was open.",
                                    status_code=400 if name == "add" else 200)
                if name == "add":
                    self.assertContains(answer, "The trustees meet on Thursdays.", status_code=400,
                                        msg_prefix="The words typed are kept, and the place is asked for again.")
