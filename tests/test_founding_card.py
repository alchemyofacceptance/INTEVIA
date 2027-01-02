"""The Birthing card on the organisation's home page, for an organisation with and without a Board."""

from unittest import mock

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core.founding import birth as page, governing_document as document
from tests import test_founding_birth as births


@override_settings(ALLOWED_HOSTS=["testserver"])
class BirthingCardTests(TransactionTestCase):
    def setUp(self):
        # The same founder, organisation and plan text the Birth tests start from.
        births.BirthTests.setUp(self)
        self.home = reverse("organisation_setting_up", args=[self.lo.organism_id])

    def born(self, germinate, **birth):
        births.BirthTests.germinated(self, **germinate)
        landed = self.client.post(self.url, births.BirthTests.press(self, **birth), follow=True)
        self.assertContains(landed, " is born.")

    def test_card_with_no_board_shows_the_open_steps(self):
        """Born with applications closed, the card shows the three ticks, the way to open applications and no Board step."""
        self.born(dict(constitution="no", votes="no"))
        card = self.client.get(self.home)
        self.assertContains(card, 'id="birthing-card-heading"')
        for words in ("Conceived", "Germinated", "Birthed", "Open applications and share your Apply link",
                      "Applications are closed.", "Accept your first application", "0 applications accepted"):
            self.assertContains(card, words)
        self.assertContains(card, reverse("application_settings", args=[self.lo.organism_id]))
        for words in ("Copy Apply link", "Replace link", "Seat your Board", document.BUTTON):
            self.assertNotContains(card, words)

    def test_card_offers_the_apply_link_when_applications_are_open(self):
        """Born with applications open, the card carries main's own Copy Apply link press and its script."""
        self.born(dict(constitution="no", votes="no"), applications="on")
        card = self.client.get(self.home)
        self.assertContains(card, 'id="application-link"')
        self.assertContains(card, "Copy Apply link")
        self.assertContains(card, "core/application_link.js")
        self.assertContains(card, reverse("application_link", args=[self.lo.organism_id]))
        # "Replace link" is mounted now, and the card links to it beside the copy press.
        self.assertContains(card, "Replace link")
        self.assertContains(card, reverse("application_link_replace", args=[self.lo.organism_id]))
        self.assertNotContains(card, "Applications are closed.")

    def test_card_with_a_board_carries_the_document_and_the_seats(self):
        """With a Board and the document owed, the card holds its button, the seats so far and the opening step with no button."""
        births.BirthTests.germinated(self, constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes", on_board="yes",
                              smallest="3", seats="5")
        with mock.patch.object(page.governing_document, "record", side_effect=RuntimeError("stopped")):
            self.client.post(self.url, births.BirthTests.press(self))
        card = self.client.get(self.home)
        for words in (document.BUTTON, document.NOT_RECORDED, "Seat your Board", "1 of 3 people seated",
                      "Switch voting on and open the Board"):
            self.assertContains(card, words)
        self.assertNotContains(card, "Open your Board")
        recorded = self.client.post(reverse("founding-record-document", args=[self.lo.organism_id]), follow=True)
        self.assertContains(recorded, "Your governing document is recorded.")
        after = self.client.get(self.home)
        self.assertNotContains(after, document.NOT_RECORDED)
        self.assertContains(after, "1 of 3 people seated")

    def test_a_suspended_trustee_does_not_count_towards_seating(self):
        """The Birthing card counts active trustees rather than seats held during suspension."""
        from core import models
        from tests.cq_authority_support import seat_trustee
        from tests.test_office_record_services import fixture_membership_state

        self.born(dict(constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04",
                       board="yes", on_board="yes", smallest="3", seats="3"))
        board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        trustee = seat_trustee(self.lo, self.person, board, 1)
        seat_trustee(self.lo, self.person, board, 2)
        self.assertTrue(self.client.get(self.home).context["birthing"]["seated_enough"])
        fixture_membership_state(self.lo, self.person, trustee, "SUSPENDED")
        after = self.client.get(self.home).context["birthing"]
        self.assertEqual(after["seated"], 2)
        self.assertFalse(after["seated_enough"])
