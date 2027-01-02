"""The constitution import pages: the upload, the list of clauses, and one clause checked by its founder."""

import hashlib
from datetime import date
from importlib import import_module
from unittest import mock
from urllib.parse import parse_qsl

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core import models
from core.founding import constitution_import, constitution_words as words
from tests import test_constitution_reader as documents
from tests import test_founding_birth as births
from tests.test_founding_conceive import founder_with_terms, ready_client
from tests.test_founding_germinate import germinating


@override_settings(ALLOWED_HOSTS=["testserver"])
class ConstitutionImportTests(TransactionTestCase):
    def setUp(self):
        self.person, terms = founder_with_terms()
        self.lo = germinating(self.person, terms)
        self.client = ready_client(self, self.person)
        org = [self.lo.organism_id]
        self.upload, self.list = reverse("founding-constitution", args=org), reverse("founding-constitution-list", args=org)
        # The seeded row does not outlive an earlier test's flush, so each test makes its own from the same data.
        self.template, _ = models.ConstitutionTemplate.objects.get_or_create(
            jurisdiction="ENGLAND_AND_WALES", version=1, defaults=dict(
                label="England and Wales", in_effect_from=date(2026, 1, 1), offered=True,
                content=import_module("core.migrations.0186_constitution_templates").ENGLAND_AND_WALES))

    def send(self, data, place="ENGLAND_AND_WALES", name="our-constitution.pdf"):
        return self.client.post(self.upload, {"place": place, "file": SimpleUploadedFile(name, data, "application/pdf")})

    def test_the_example_is_absent_for_an_ordinary_organisation(self):
        for url in (reverse("founding-germinate", args=[self.lo.organism_id]), self.upload):
            self.assertNotContains(self.client.get(url), "FENNIMERE_MEADOW_TRUST_CONSTITUTION")
            self.assertNotContains(self.client.get(url), "No constitution to hand?")

    def test_an_uploaded_file_is_kept_whole_and_its_clauses_are_listed(self):
        """The founder uploads a PDF: the same bytes are kept with their fingerprint, and the list shows its seven clauses."""
        self.assertContains(self.client.get(self.upload), "Where is your charity registered?")
        self.assertRedirects(self.send(documents.ELM_ROAD), self.list, fetch_redirect_response=False)
        kept = models.ConstitutionFile.objects.get(living_organism=self.lo)
        self.assertEqual(bytes(kept.content), documents.ELM_ROAD)
        self.assertEqual(kept.sha256, hashlib.sha256(documents.ELM_ROAD).hexdigest())
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo)
        self.assertEqual((copy.template_id, copy.title), (self.template.pk, "Constitution of the Elm Road Youth Club"))
        listed = self.client.get(self.list)
        self.assertContains(listed, "INTEVIA found 7 clauses.")
        self.assertContains(listed, "4 Charity trustees")
        self.assertContains(listed, "Checked 0 of 7")

    def test_a_scan_is_refused_in_plain_words_and_nothing_is_kept(self):
        """A file with no words in it is refused with the reader's sentence, keeps nothing, and offers no page that does not exist."""
        import io
        from pypdf import PdfWriter
        blank = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.write(blank)
        refused = self.send(blank.getvalue())
        self.assertContains(refused, "This file is a picture of the page, so INTEVIA cannot read its words.", status_code=400)
        self.assertContains(refused, "Nothing was saved.", status_code=400)
        self.assertNotContains(refused, "paste", status_code=400)
        self.assertFalse(models.ConstitutionFile.objects.exists())
        self.assertFalse(models.ConstitutionImport.objects.exists())

    def test_checking_a_clause_keeps_the_correction_and_the_words_as_read(self):
        """A founder corrects a clause and answers what INTEVIA found: both are saved, and the words as first read stay beside them."""
        self.send(documents.ELM_ROAD)
        trustees = models.ConstitutionClause.objects.get(reading__living_organism=self.lo, number="4")
        address = reverse("founding-constitution-clause", args=[self.lo.organism_id, trustees.position])
        smallest, largest = trustees.facts.order_by("pk")
        self.assertContains(self.client.get(address), "INTEVIA found: <strong>2</strong>", html=False)
        corrected = "(1) There must be not less than three nor more than nine charity trustees."
        unanswered = self.client.post(address, {"number": "4", "heading": "Charity trustees", "words": corrected})
        self.assertContains(unanswered, "Answer each thing INTEVIA found", status_code=400)
        saved = self.client.post(address, {
            "number": "4", "heading": "Charity trustees", "words": corrected,
            f"fact-{smallest.pk}": "no", f"entered-{smallest.pk}": "3", f"fact-{largest.pk}": "yes", **self.shown(address)})
        self.assertRedirects(saved, self.list, fetch_redirect_response=False)
        trustees.refresh_from_db()
        smallest.refresh_from_db()
        largest.refresh_from_db()
        self.assertEqual((trustees.words, trustees.checked), (corrected, True))
        self.assertIn("not less than two", trustees.words_read)
        self.assertEqual((smallest.confirmed, smallest.entered, largest.confirmed), (False, "3", True))
        self.assertContains(self.client.get(self.list), "Checked 1 of 7")

    def test_only_the_founder_can_open_the_copy(self):
        """Another signed-in person is told the page is unavailable, for the upload, the list and a clause alike."""
        self.send(documents.ELM_ROAD)
        other, _ = founder_with_terms()
        stranger = ready_client(self, other)
        clause = reverse("founding-constitution-clause", args=[self.lo.organism_id, 1])
        for address in (self.upload, self.list, clause):
            with self.subTest(address=address):
                self.assertEqual(stranger.get(address).status_code, 404)

    def test_somewhere_else_still_reads_by_numbers_and_says_so(self):
        """A charity registered somewhere else gets its clauses by number and heading, is told so, and is shown where to ask."""
        self.assertRedirects(self.send(documents.ELM_ROAD, place="ELSEWHERE"), self.list, fetch_redirect_response=False)
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo)
        self.assertIsNone(copy.template_id)
        listed = self.client.get(self.list)
        self.assertContains(listed, "INTEVIA found 7 clauses.")
        self.assertContains(listed, "It will still read your file by its numbers and headings")
        self.assertContains(listed, "ask INTEVIA Support")
        self.assertNotContains(listed, "mailto:")

    def shown(self, address):
        # Each form names what its page showed (direction 209), so a press is sent from the page as read.
        return {"shown": self.client.get(address).context.get("shown", "")}

    def address(self, name, *more):
        return reverse(name, args=[self.lo.organism_id, *more])

    def check_all(self):
        # Answer "yes" to everything found and save each clause as it stands, as a founder who agrees would.
        for clause in models.ConstitutionClause.objects.filter(reading__living_organism=self.lo, checked=False):
            data = {"number": clause.number, "heading": clause.heading, "words": clause.words}
            data.update({f"fact-{fact.pk}": "yes" if fact.found else "none" for fact in clause.facts.all()})
            page = self.address("founding-constitution-clause", clause.position)
            data["shown"] = self.client.get(page).context.get("shown", "")
            self.assertRedirects(self.client.post(page, data),
                                 self.list, fetch_redirect_response=False)

    def approve(self):
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo, approved_at__isnull=True)
        data = {f"fact-{fact.pk}": "yes" for fact in copy.facts.filter(clause__isnull=True)}
        # The form names the copy it showed (direction 140), so the approval is sent from the page as read.
        data["revision"] = self.client.get(self.address("founding-constitution-approve")).context["revision"]
        return self.client.post(self.address("founding-constitution-approve"), {**data, "checked": "yes"})

    def germinate(self, **typed):
        germinate = self.address("founding-germinate")
        page = self.client.get(germinate)
        state = {**page.context["state"], **typed}
        self.client.post(germinate, {
            "command": page.context["command"], "act": "germinate", "constitution": "yes", "agreed": "MEMBERS",
            "title": state["title"], "date": state["date"], "board": "no", "votes": "no"})

    def birth(self):
        birth = self.address("founding-birth")
        terms = births.plan_terms()
        born = self.client.post(birth, {
            "command": self.client.get(birth).context["command"], "plan": "free", "accept": "on", "care": "on",
            "terms_version": str(terms.policy_version)}, follow=True)
        self.assertContains(born, " is born.")
        return born

    def test_joining_and_splitting_lose_no_words(self):
        """Clause 3 is joined to clause 2 and then split again: every word is still there, in order, and both wait to be checked."""
        self.send(documents.ELM_ROAD)
        before = [clause.words for clause in models.ConstitutionClause.objects.filter(reading__living_organism=self.lo)]
        join, split = (self.address("founding-constitution-divide", *which) for which in ((3, "join"), (2, "split")))
        self.client.post(join, self.shown(join))
        joined = models.ConstitutionClause.objects.get(reading__living_organism=self.lo, position=2)
        self.assertEqual(joined.words, before[1] + "\n3 General meetings of members\n" + before[2])
        self.assertEqual(models.ConstitutionClause.objects.filter(reading__living_organism=self.lo).count(), 6)
        self.client.post(split, {"at": "1", "named": "1", "number-1": "3", "heading-1": "General meetings of members", **self.shown(split)})
        rows = list(models.ConstitutionClause.objects.filter(reading__living_organism=self.lo))
        self.assertEqual([row.position for row in rows], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual((rows[1].words, rows[2].number, rows[2].heading), (before[1], "3", "General meetings of members"))
        self.assertEqual(rows[2].words, before[2])
        self.assertFalse(rows[1].checked or rows[2].checked)

    def test_a_clause_is_left_out_only_with_a_note_and_approval_waits_for_every_clause(self):
        """Leaving a clause out needs a note, which approval shows; approval is refused while any clause is unchecked or the box is unticked."""
        self.send(documents.ELM_ROAD)
        leave = self.address("founding-constitution-divide", 6, "leave-out")
        self.assertContains(self.client.post(leave, {"note": "", **self.shown(leave)}), "Say in a few words why", status_code=400)
        self.client.post(leave, {"note": "Replaced by the 2023 resolution.", **self.shown(leave)})
        self.assertContains(self.approve(), "Check every clause before you approve. 6 still to check.", status_code=400)
        self.check_all()
        approval = self.client.get(self.address("founding-constitution-approve"))
        self.assertContains(approval, "Left out: clause 6. Your note: Replaced by the 2023 resolution.")
        unticked = self.client.post(self.address("founding-constitution-approve"), {})
        self.assertContains(unticked, "Tick the box", status_code=400)
        self.assertIsNone(models.ConstitutionImport.objects.get(living_organism=self.lo).approved_at)

    def test_germinate_is_filled_only_from_what_the_founder_confirmed(self):
        """After approval, step 2 shows the title, date and Board numbers the founder confirmed, each with its clause and page."""
        self.send(documents.ELM_ROAD)
        germinate = self.address("founding-germinate")
        self.assertNotContains(self.client.get(germinate), "From your constitution")
        self.check_all()
        self.assertRedirects(self.approve(), germinate, fetch_redirect_response=False)
        filled = self.client.get(germinate)
        state = filled.context["state"]
        self.assertEqual((state["title"], state["date"], state["smallest"], state["seats"]),
                         ("Constitution of the Elm Road Youth Club", "2021-05-02", "2", "9"))
        self.assertContains(filled, "From your constitution, clause 4, page 1.")
        self.assertFalse(models.FoundingAnswers.objects.filter(living_organism=self.lo).exists())

    def test_at_birth_the_copy_is_one_constitution_with_its_lineage_and_its_file(self):
        """Born from an approved copy: the laws list shows one constitution, its page says where each clause came from, and a member downloads the same file."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        self.approve()
        self.germinate()
        self.birth()
        listed = self.client.get(reverse("organisation_laws", args=[self.lo.organism_id]))
        self.assertContains(listed, "Constitution of the Elm Road Youth Club", count=1)
        binding = words.names(self.lo.organism_id)["binding"]
        law = self.client.get(reverse("organisation_law_version", args=[self.lo.organism_id, binding, 1]))
        self.assertContains(law, "Where each clause came from")
        self.assertContains(law, "I am recording it; I do not claim to have written it.")
        self.assertContains(law, "clause 4, page 1")
        self.assertContains(law, "There must be not less than two nor more than nine charity trustees.")
        library = self.client.get(reverse("organisation_library", args=[self.lo.organism_id]))
        self.assertContains(library, "Constitution of the Elm Road Youth Club")
        self.assertContains(library, "Open the original document, our-constitution.pdf")
        self.assertContains(library, ", at a meeting on 2 May 2021. Entered in INTEVIA by ")
        self.assertContains(library, "I am recording it; I do not claim to have written it.")
        self.assertContains(library, reverse("organisation_law_version", args=[self.lo.organism_id, binding, 1]))
        self.assertEqual(models.ConstitutionFile.objects.count(), 1)
        original = self.client.get(reverse("constitution_document", args=[self.lo.organism_id]))
        self.assertEqual(original.content, documents.ELM_ROAD)
        self.assertIn("attachment", original["Content-Disposition"])
        other, _ = founder_with_terms()
        self.assertEqual(ready_client(self, other).get(
            reverse("constitution_document", args=[self.lo.organism_id])).status_code, 404)

    def test_a_founder_who_germinated_first_can_still_approve_before_or_after_birth(self):
        """Germinate was pressed with the copy unchecked: Birth says it is waiting, and approving it after Birth records it at once."""
        self.send(documents.ELM_ROAD)
        self.germinate(title="Constitution of the Elm Road Youth Club", date="2021-05-02")
        waiting = self.client.get(self.address("founding-birth"))
        self.assertContains(waiting, escape(constitution_import.WAITING))
        self.assertContains(self.client.get(self.list), "Back to Birthing")
        self.assertNotContains(self.client.get(self.list), "Start again with another file")
        self.birth()
        self.assertContains(self.client.get(self.address("founding-continue")), "Check and approve it")
        self.check_all()
        approved = self.approve()
        self.assertRedirects(approved, self.address("founding-continue"), fetch_redirect_response=False)
        back = self.client.get(self.address("founding-continue"))
        self.assertContains(back, words.RECORDED)
        self.assertNotContains(back, "Check and approve it")
        binding = words.names(self.lo.organism_id)["binding"]
        law = self.client.get(reverse("organisation_law_version", args=[self.lo.organism_id, binding, 1]))
        self.assertContains(law, "There must be not less than two nor more than nine charity trustees.")

    def test_a_copy_that_birth_could_not_record_has_its_own_button(self):
        """The copy fails to record at Birth: the organisation is born all the same, and one press records the copy alone."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        self.approve()
        self.germinate()
        with mock.patch.object(words, "record", side_effect=RuntimeError("stopped")):
            self.birth()
        back = self.client.get(self.address("founding-continue"))
        self.assertContains(back, words.NOT_RECORDED)
        self.assertContains(back, words.BUTTON)
        pressed = self.client.post(self.address("founding-record-constitution"), follow=True)
        self.assertContains(pressed, words.RECORDED)
        self.assertNotContains(pressed, words.BUTTON)
        listed = self.client.get(reverse("organisation_laws", args=[self.lo.organism_id]))
        self.assertContains(listed, "Constitution of the Elm Road Youth Club", count=1)

    def test_a_board_size_that_differs_from_the_clause_is_said_with_both_numbers(self):
        """The founder confirms 2 to 9 from the clause and types 3 to 9: Germinate says so once, keeps nothing until pressed again, and the page says it too."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        self.approve()
        germinate = self.address("founding-germinate")
        page = self.client.get(germinate)
        self.assertNotContains(page, "INTEVIA follows what you entered.")
        typed = {"command": page.context["command"], "act": "germinate", "constitution": "yes", "agreed": "BOARD",
                 "title": page.context["state"]["title"], "date": page.context["state"]["date"], "board": "yes", "on_board": "yes",
                 "smallest": "3", "seats": "9"}
        said = self.client.post(germinate, typed)
        self.assertContains(said, "Your constitution, clause 4, page 1, says the Board has 2 to 9 trustees. "
                                  "You entered 3 to 9. INTEVIA follows what you entered.")
        self.assertFalse(models.FoundingAnswers.objects.filter(living_organism=self.lo).exists())
        self.client.post(germinate, {**typed, "command": said.context["command"], "size_seen": "3-9"})
        kept = models.FoundingAnswers.objects.get(living_organism=self.lo)
        self.assertEqual((kept.smallest_board, kept.board_seats), (3, 9))
        binding = words.names(self.lo.organism_id)["binding"]
        self.assertIn("says the Board has 2 to 9 trustees. The rule INTEVIA follows says 3 to 9",
                      words.lineage(self.lo.organism_id, binding)["size_differs"])

    def test_what_was_confirmed_about_officers_starts_the_election_rule(self):
        """The founder confirmed how officers are chosen: the election rule page is offered that clause and its term, with its source. Its majority is not offered: counting starts from checked rules alone (direction 196, point 8)."""
        self.send(documents.ELM_ROAD)
        self.check_all()
        self.approve()
        self.assertIsNone(words.election_rule_start(self.lo.organism_id))
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo)
        clause = copy.clauses.get(number="4")
        for key, label, found in (
                ("officers", "Who chooses officers", "The chair is elected by the trustees from among their number."),
                ("term", "How long a term lasts", "elected for a term of two years"),
                ("majority", "Majorities", "two-thirds majority")):
            models.ConstitutionFact.objects.create(reading=copy, clause=clause, key=key, label=label, found=found,
                                                   confirmed=True)
        start = words.election_rule_start(self.lo.organism_id)
        self.assertEqual(start["clause"], "4")
        address, query = start["url"].split("?")
        self.assertEqual(address, reverse("election_rule", args=[self.lo.organism_id]))
        self.assertEqual(dict(parse_qsl(query)), {
            "clause": "4", "term_length": "2", "term_unit": "years", "term_length_from": "4"})
