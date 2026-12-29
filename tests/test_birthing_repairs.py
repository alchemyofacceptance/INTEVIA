"""Birthing, small repairs: what the founder is told when terms change, a page is old, or a record is not read back."""
from unittest import mock

from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core.founding import birth as page, conceive, continue_birthing, governing_document as document
from tests import test_founding_birth as births
from tests import test_founding_conceive as conceiving
from tests import test_founding_progress as coming_back
from tests import test_founding_terms as terms_tests


@override_settings(ALLOWED_HOSTS=["testserver"])
class TermsChangedAtStepOneTests(TransactionTestCase):
    def test_a_founder_who_ticked_is_told_the_terms_changed_and_not_that_they_never_ticked(self):
        """New terms while Step 1 is open: the page says the terms changed, clears the tick, and blames nobody."""
        person, terms = conceiving.founder_with_terms()
        client = conceiving.ready_client(self, person)
        url = reverse("founding-conceive")
        command = client.get(url).context["command"]
        later = terms_tests.later_terms(terms)
        back = client.post(url, conceiving.answers(command))
        # The page escapes the apostrophe in these words, so the escaped words are what is looked for.
        self.assertContains(back, escape(conceive.NEW_TERMS.format(version=later.version_label)), status_code=409)
        self.assertNotContains(back, conceive.TERMS, status_code=409)
        self.assertNotIn("checked", str(back.context["form"]["terms"]))


@override_settings(ALLOWED_HOSTS=["testserver"])
class ContinueOpenTooLongTests(TransactionTestCase):
    def test_an_old_continue_press_opens_the_page_afresh_with_the_other_steps_words(self):
        """Continue pressed on a page from another session: the founder's own organisation is not called unavailable."""
        person, terms = conceiving.founder_with_terms()
        lo = coming_back.conceived(person, terms)
        url = reverse("founding-continue", args=[lo.organism_id])
        afresh = coming_back.signed_in(person).post(url, {"command": "not-this-session"}, follow=True)
        self.assertRedirects(afresh, url)
        self.assertContains(afresh, continue_birthing.STALE)
        # Direction 139, box 4: a kept warning is shown amber, as a warning, and no longer teal.
        self.assertContains(afresh, '<aside class="notice warning" role="status">')
        self.assertIsNotNone(afresh.context["command"])


@override_settings(ALLOWED_HOSTS=["testserver"])
class BornAndTheCardTests(TransactionTestCase):
    def setUp(self):
        births.BirthTests.setUp(self)

    def with_a_board(self):
        births.BirthTests.germinated(self, constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04",
                                     board="yes", on_board="yes", smallest="3", seats="5")

    def test_a_document_adopted_and_not_read_back_is_could_not_confirm(self):
        """The adoption answered yes and the read shows nothing: the founder is never told "not recorded yet"."""
        self.with_a_board()
        unread = document.DocumentRefused(document.UNCONFIRMED)
        with mock.patch.object(page.governing_document, "record", side_effect=unread), \
                mock.patch.object(page.governing_document, "owed", return_value=True):
            landed = self.client.post(self.url, births.BirthTests.press(self), follow=True)
        self.assertContains(landed, "We could not confirm whether its governing document is recorded.")
        self.assertNotContains(landed, "is not recorded yet")

    def test_every_step_on_the_card_says_done_or_not_yet_in_words(self):
        """One person seated of three: Seat your Board says Not yet, and the three first steps say Done."""
        self.with_a_board()
        self.client.post(self.url, births.BirthTests.press(self))
        card = self.client.get(reverse("organisation_setting_up", args=[self.lo.organism_id]))
        self.assertContains(card, '<span class="meta">Done</span>', count=3)
        self.assertContains(card, "Not yet. 1 of 3 people seated.")
        self.assertContains(card, "Not yet. 0 applications accepted")
