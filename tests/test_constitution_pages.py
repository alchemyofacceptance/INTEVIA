"""The pages where a founder checks INTEVIA's copy, as he answered the mock-ups (direction 222, box 3). Every document is made up."""

from datetime import date
from unittest import TestCase

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import constitution_import as pages
from src.intevia.services import constitution_reader as reader
from tests.test_constitution_numbering import ALDER
from tests.test_constitution_numbers import MODEL
from tests.test_constitution_reader import england_and_wales, pdf
from tests.test_founding_conceive import founder_with_terms, ready_client, signed_in
from tests.test_founding_germinate import germinating

OBJECTS = pdf([["Constitution of the Meadow Trust", "1. Name", "The charity is the Meadow Trust.", "2. Objects", "The objects are:",
                "2.1 to keep the meadow open; and", "2.2 to teach people about it, by:", "2.2.1 guided walks; and", "2.2.2 visits by schools.",
                "3. Charity trustees", "(1) There must be at least three charity trustees.", "(2) The maximum number of charity trustees is nine."]])


class TheNumberALineBeginsWith(TestCase):
    def test_a_line_gives_its_own_number_and_the_words_without_it(self):
        """ "3.1 to teach", "4. Money", "(2) It" inside clause 3, and a line with no number at all."""
        for line, said in (("3.1 to teach", ("3.1", "to teach")), ("4. Money", ("4", "Money")), ("(2) It meets", ("3(2)", "It meets")),
                           ("a) by walks", ("3(a)", "by walks")), ("120A. The board", ("120A", "The board")), ("The trustees", ("", ""))):
            with self.subTest(line):
                self.assertEqual(reader.own_number(line, "3"), said)


@override_settings(ALLOWED_HOSTS=["testserver"])
class CheckingTheCopy(TransactionTestCase):
    def setUp(self):
        self.person, terms = founder_with_terms()
        self.lo = germinating(self.person, terms)
        self.client = ready_client(self, self.person)
        models.ConstitutionTemplate.objects.get_or_create(jurisdiction="ENGLAND_AND_WALES", version=1, defaults=dict(
            label="England and Wales", in_effect_from=date(2026, 1, 1), offered=True, content=england_and_wales()))

    def at(self, name, *more):
        return reverse(name, args=[self.lo.organism_id, *more])

    def send(self, data, place="ENGLAND_AND_WALES"):
        return self.client.post(self.at("founding-constitution"), {
            "place": place, "file": SimpleUploadedFile("ours.pdf", data, "application/pdf")})

    def clause(self, number, **more):
        return models.ConstitutionClause.objects.get(reading__living_organism=self.lo, number=number, **more)

    def groups(self):
        return {group["label"]: [row["clause"].number for row in group["rows"]]
                for group in self.client.get(self.at("founding-constitution-list")).context["groups"]}

    def save(self, clause, **more):
        page = self.at("founding-constitution-clause", clause.position)
        sent = {"number": clause.number, "heading": clause.heading, "words": clause.words, "shown": self.client.get(page).context["shown"]}
        sent.update({f"fact-{fact.pk}": "yes" if fact.found else "none" for fact in clause.facts.all()})
        return self.client.post(page, {**sent, **more})

    def test_the_groups_stand_in_his_order_each_with_its_count(self):
        """An address asks "Is this a clause?" and stands first; a saved clause says "Checked" alone; one left out says why."""
        self.send(ALDER)
        self.assertEqual(self.groups(), {"Is this a clause?": ["2"], "Check this": ["1"], "Kept for reading": ["2", "3", "4"]})
        rules, name = self.clause("4"), self.clause("1")
        self.assertTrue(rules.unsure)
        self.save(rules)
        leave = self.at("founding-constitution-divide", name.position, "leave-out")
        self.client.post(leave, {"note": "Said twice.", "shown": self.client.get(leave).context["shown"]})
        self.assertEqual(list(self.groups()), ["Is this a clause?", "Kept for reading", "Checked", "Left out"])
        page = self.client.get(self.at("founding-constitution-list"))
        said = {row["clause"].number: row["about"] for group in page.context["groups"] for row in group["rows"] if group["label"] != "Is this a clause?"}
        self.assertEqual((said["4"], said["1"]), ("Page 3", "Page 2 · Your note: Said twice."))
        self.assertContains(page, "Is this a clause? <small>(1)</small>")
        self.assertContains(page, "Page 1 · This stands before clause 1, so it may not be a clause")

    def test_what_to_do_now_names_only_the_steps_that_are_left(self):
        """Three steps while there is a doubt, a question and a clause to read; none when every clause is checked."""
        self.send(MODEL)
        page = self.client.get(self.at("founding-constitution-list"))
        self.assertContains(page, "INTEVIA found 6 clauses. You check every one, then approve them all together.")
        self.assertEqual([step.split("“")[-1][:10] for step in page.context["steps"]], ["Check this"])
        for clause in models.ConstitutionClause.objects.filter(reading__living_organism=self.lo):
            self.save(clause)
        done = self.client.get(self.at("founding-constitution-list"))
        self.assertNotContains(page, "blanks left from a template", msg_prefix="Brackets are told on the clause's own page.")
        self.assertContains(done, "Every clause is checked. Go to approval")
        self.assertEqual((done.context["steps"], list(self.groups())), ([], ["Checked"]))

    def test_a_clause_page_asks_and_ticks_nothing(self):
        """The amber line for 1215, "It sets no largest Board", the quorum as a person says it, and no answer ticked for anyone."""
        self.send(MODEL)
        page = self.client.get(self.at("founding-constitution-clause", self.clause("3").position))
        self.assertContains(page, '<aside class="notice warning"><p>INTEVIA read <strong>1215</strong>.')
        self.assertContains(page, "It sets no largest Board")
        self.assertContains(page, 'class="notice info form-width"')
        self.assertNotContains(page, " checked>")
        quorum = self.client.get(self.at("founding-constitution-clause", self.clause("5").position))
        self.assertContains(quorum, "INTEVIA found: <strong>3 trustees, or one third of them, to the nearest whole person, whichever is greater</strong>")
        self.assertContains(quorum, "From “The quorum is [three] charity trustees")

    def test_a_split_shows_the_new_clauses_before_it_makes_them(self):
        """Two lines are ticked. The page gives their numbers from the document's own words, and splits on the second press."""
        self.send(OBJECTS)
        objects = self.clause("2")
        page = self.at("founding-constitution-divide", objects.position, "split")
        first = self.client.get(page)
        self.assertNotContains(first, " checked>")
        self.assertContains(first, "2.2.1 guided walks; and")
        self.assertContains(self.client.post(page, {"shown": first.context["shown"]}), "Tick at least one line", status_code=400)
        ticks = {"at": ["1", "2"], "shown": first.context["shown"]}
        shown = self.client.post(page, ticks)
        self.assertEqual([(piece["number"], piece["heading"]) for piece in shown.context["pieces"]], [("2", "Objects"), ("2.1", ""), ("2.2", "")])
        self.assertContains(shown, "Split into 3 clauses")
        self.assertEqual(models.ConstitutionClause.objects.filter(reading__living_organism=self.lo).count(), 3, "Nothing is split unseen.")
        changed = self.client.post(page, {**ticks, "at": ["1", "3"], "named": "1,2"})
        self.assertEqual((changed.status_code, changed.context["named"]), (200, "1,3"), "Other ticks are shown again first.")
        self.assertRedirects(self.client.post(page, {**ticks, "named": "1,2"}), self.at("founding-constitution-clause", 2),
                             fetch_redirect_response=False)
        rows = [(row.number, row.words, row.checked) for row in models.ConstitutionClause.objects.filter(reading__living_organism=self.lo)][1:4]
        self.assertEqual(rows, [("2", "The objects are:", False), ("2.1", "to keep the meadow open; and", False),
                                ("2.2", "to teach people about it, by:\n2.2.1 guided walks; and\n2.2.2 visits by schools.", False)])
        self.assertEqual([row.position for row in models.ConstitutionClause.objects.filter(reading__living_organism=self.lo)], [1, 2, 3, 4, 5])

    def test_his_own_split_is_no_doubt_and_is_not_counted_as_found(self):
        """INTEVIA found 3 clauses, and says so after a split too. The split is told as the founder's, never as a doubt."""
        self.send(OBJECTS)
        page = self.at("founding-constitution-divide", 2, "split")
        shown = self.client.get(page).context["shown"]
        self.client.post(page, {"at": "1", "named": "1", "number-1": "2.1", "heading-1": "", "shown": shown})
        listed = self.client.get(self.at("founding-constitution-list"))
        self.assertContains(listed, "INTEVIA found 3 clauses. With your changes there are 4.")
        self.assertNotContains(listed, "INTEVIA is not sure")
        self.assertContains(self.client.get(self.at("founding-constitution-clause", 3)), "You split this from clause 2.")
        older = models.ConstitutionClause(unsure=["A person split this from clause 2.", "Check the hyphen."])
        self.assertEqual(pages._notes(older), (["Check the hyphen."], ["A person split this from clause 2."]))

    def test_another_number_than_the_documents_leaves_the_documents_in_the_words(self):
        """The founder numbers the line 9 and not 2.1: "2.1" stays in the words, so that nothing of the document is lost."""
        self.send(OBJECTS)
        page = self.at("founding-constitution-divide", 2, "split")
        self.client.post(page, {"at": "1", "named": "1", "number-1": "9", "heading-1": "", "shown": self.client.get(page).context["shown"]})
        self.assertTrue(self.clause("9").words.startswith("2.1 to keep the meadow open"))

    def test_the_three_looks_the_founder_accepted(self):
        """AET. Both Support links, the separate refusal paragraph and the Continue button in its waiting card stand."""
        import re
        home = self.client.get(reverse("shell")).content.decode()
        waiting = home.split('id="waiting-heading"', 1)[-1].split('</section>', 1)[0]
        self.assertIn("Waiting for you", waiting)
        self.assertRegex(waiting, r'<article class="card">\s*<p class="link-row">\s*<a class="button primary" href="'
                         + re.escape(self.at("founding-continue")) + r'">Continue birthing [^<]+</a>')
        link = (f'To ask for your jurisdiction to be added, <a href="{reverse("support_ask")}?from=constitution">'
                'ask INTEVIA Support</a>.')
        self.assertContains(self.client.get(self.at("founding-constitution")), link)
        self.assertContains(self.send(b"Dear trustees"), "<p>Nothing was saved.</p>", status_code=400)
        self.send(OBJECTS, place="ELSEWHERE")
        self.assertContains(self.client.get(self.at("founding-constitution-list")), link)

    def test_a_scan_is_refused_with_a_way_forward(self):
        """The words he accepted on 25 December: text recognition or an AI assistant, check every clause, and a caution about names."""
        import io
        from pypdf import PdfWriter
        held, writer = io.BytesIO(), PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.write(held)
        refused = self.send(held.getvalue())
        for words in ("This file is a picture of the page, so INTEVIA cannot read its words.", *pages.SCAN_HELP, "Nothing was saved."):
            self.assertContains(refused, words, status_code=400)
        self.assertNotContains(self.send(b"Dear trustees"), "text recognition", status_code=400)

    def test_the_journey_says_jurisdiction(self):
        """Ruling YR2: the page that takes the file, and the list for a charity registered somewhere else."""
        page = self.client.get(self.at("founding-constitution"))
        self.assertContains(page, "Choose a jurisdiction")
        self.assertNotContains(page, "your place")
        self.send(OBJECTS, place="ELSEWHERE")
        listed = self.client.get(self.at("founding-constitution-list"))
        self.assertContains(listed, "To ask for your jurisdiction to be added")
        self.assertContains(listed, "the usual constitution of that jurisdiction")

    def test_home_says_what_waits_for_the_founder(self):
        """Home names the next Birthing step and the copy to check, and no longer says that nothing is waiting."""
        home = self.client.get(reverse("shell"))
        self.assertContains(home, "Step 2 of 3, Germinate, is next.")
        self.assertNotContains(home, "Nothing is waiting for you.")
        self.assertNotContains(home, "Check the constitution of")
        self.send(OBJECTS)
        self.assertContains(self.client.get(reverse("shell")), f'<a class="button primary" href="{self.at("founding-constitution-list")}">Check the constitution of ')
        other, _ = founder_with_terms()
        self.assertNotContains(signed_in(other).get(reverse("shell")), "Check the constitution of")
