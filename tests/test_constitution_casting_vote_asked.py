"""What "a casting vote but not a second vote" means is asked in the founding (direction 249, box 2). Every document is made up."""
from django.test import TransactionTestCase, override_settings

from core import models
from core.founding import constitution_import as pages
from tests import test_constitution_pages as shared
from tests import test_constitution_read_again as read_again
from tests.test_constitution_read_again import MOSS
from tests.test_constitution_reader import pdf

CASTING = "If the votes are equal, {} has a casting vote but not a second vote."


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheMeaningOfACastingVote(TransactionTestCase):
    def document(self, who="the Chair", words=CASTING):
        self.send(pdf([[*MOSS, "2 Meetings of the charity trustees", "(1) The quorum is three charity trustees.", "(2) " + words.format(who),
                        "3 Rules", "The trustees may make rules."]]))
        return self.clause("2"), self.clause("2").facts.get(key="casting_vote")

    def clause(self, number, **more):
        """The clause in the copy that is open now, also where an earlier one was set aside."""
        return models.ConstitutionClause.objects.filter(reading__living_organism=self.lo, number=number, **more).latest("reading__pk")

    def page(self):
        return self.client.get(self.at("founding-constitution-clause", 2))

    def test_it_is_asked_and_yes_alone_is_no_answer(self):
        """Two meanings, and a rule of their own. Nothing is ticked, INTEVIA says how it reads it, and the clause is not checked before."""
        clause, fact = self.document()
        page = self.page()
        for words in ("The Chair has one vote, and when the votes are equal, that vote decides. INTEVIA reads it like this.",
                      "The Chair can use the casting vote only if they have not answered yet.", "Our rule is something else"):
            self.assertContains(page, words)
        self.assertContains(page, f'name="fact-{fact.pk}"', count=3)
        self.assertNotContains(page, " checked>")
        for answer in ("yes", "", "SOMETHING"):
            refused = self.save(clause, **{f"fact-{fact.pk}": answer})
            self.assertContains(refused, pages.UNANSWERED, status_code=400)
        self.assertFalse(self.clause("2").checked)

    def test_the_answer_is_kept_for_the_vote(self):
        """Each meaning is kept, shown again, and read from the approved copy. A rule of their own carries none."""
        for answer, meaning in ((pages.ONE_VOTE_DECIDES, pages.ONE_VOTE_DECIDES), (pages.ONLY_IF_NOT_ANSWERED, pages.ONLY_IF_NOT_ANSWERED), ("no", "")):
            with self.subTest(answer):
                clause, fact = self.document()
                self.save(clause, **{f"fact-{fact.pk}": answer, f"entered-{fact.pk}": "The oldest trustee decides."})
                fact.refresh_from_db()
                self.assertEqual((fact.meaning, fact.confirmed, fact.entered), (meaning, answer != "no", "The oldest trustee decides." if answer == "no" else ""))
                self.assertContains(self.page(), f'value="{answer}" checked')
                self.check_all()
                self.assertEqual(self.approve().status_code, 302)
                self.assertEqual(pages.casting_meaning(pages.approved(self.lo)), meaning)
                models.ConstitutionImport.objects.filter(living_organism=self.lo).update(
                    approved_at=None, approved_by=None, statement="", set_aside_at="2026-12-25T12:00Z")

    def test_a_copy_that_was_answered_with_yes_before_is_asked_at_the_approval(self):
        """A copy that is already open: "yes" was given before INTEVIA asked which. Nothing is approved until it is said."""
        clause, fact = self.document()
        self.save(clause, **{f"fact-{fact.pk}": pages.ONE_VOTE_DECIDES})
        self.check_all()
        models.ConstitutionFact.objects.filter(pk=fact.pk).update(meaning="")
        self.assertRedirects(self.approve(), self.at("founding-constitution-list"), fetch_redirect_response=False)
        self.assertIsNone(pages.approved(self.lo))
        self.assertFalse(self.clause("2").checked)
        self.save(self.clause("2"), **{f"fact-{fact.pk}": pages.ONLY_IF_NOT_ANSWERED})
        self.assertEqual(self.approve().status_code, 302)
        self.assertEqual(pages.casting_meaning(pages.approved(self.lo)), pages.ONLY_IF_NOT_ANSWERED)

    def test_it_names_whoever_chairs_and_a_plain_casting_vote_is_not_asked(self):
        """The one who has the vote is named as the document names them. "The Chair has a casting vote" is asked as before."""
        self.document("whoever chairs the meeting")
        self.assertContains(self.page(), "Whoever chairs the meeting has one vote, and when the votes are equal, that vote decides.")
        models.ConstitutionImport.objects.filter(living_organism=self.lo).update(set_aside_at="2026-12-25T12:00Z")
        self.document(words="If the votes are equal, {} has a casting vote.")
        self.assertNotContains(self.page(), "These words can mean two things.")


for _name in ("setUp", "at", "send", "save"):
    setattr(TheMeaningOfACastingVote, _name, getattr(shared.CheckingTheCopy, _name))
for _name in ("check_all", "approve"):
    setattr(TheMeaningOfACastingVote, _name, getattr(read_again.ReadAgain, _name))
