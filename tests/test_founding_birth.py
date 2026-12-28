"""Birth, the third Birthing page: what one press records, how a stopped press is finished, and who may press."""

from hashlib import sha256
from html import unescape
from unittest import mock

from django.db.models import Max
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import birth as page, drafts, governing_document as document
from core.organism_contract import OrganismAction as Action
from tests.test_founding_conceive import founder_with_terms, ready_client
from tests.test_founding_germinate import germinating
from tests.test_uc1_office_page import signed_in


def shown(response):
    """The page's words as a person reads them: entities turned back into their characters."""
    return unescape(response.content.decode())


def joining(organisation):
    """The joining choice Birth recorded. A later row of the same table carries the plan, not this choice."""
    return models.LOApplicationSettingsVersion.objects.filter(
        living_organism=organisation, entitlement_choice__isnull=True).order_by("pk").first()


def plan_terms(text="Disposable plan terms for a Birth test."):
    """One recorded plan text, as an operator records it; the page offers the newest."""
    latest = models.OrganismEntitlementPolicyText.objects.aggregate(number=Max("policy_version"))["number"] or 0
    return models.OrganismEntitlementPolicyText.objects.create(
        policy_version=latest + 1, accepted_text=text, text_sha256=sha256(text.encode()).hexdigest())


@override_settings(ALLOWED_HOSTS=["testserver"])
class BirthTests(TransactionTestCase):
    def setUp(self):
        self.person, terms = founder_with_terms()
        self.lo = germinating(self.person, terms)
        self.client = ready_client(self, self.person)
        self.terms = plan_terms()
        org = [self.lo.organism_id]
        self.germinate, self.url, self.back = (reverse(name, args=org) for name in (
            "founding-germinate", "founding-birth", "founding-continue"))
        self.events = models.LivingOrganismEvent.objects.filter(living_organism=self.lo)

    def germinated(self, **given):
        command = self.client.get(self.germinate).context["command"]
        self.assertRedirects(self.client.post(self.germinate, {"command": command, "act": "germinate", **given}),
                             self.back, fetch_redirect_response=False)

    def press(self, **changes):
        data = {"command": self.client.get(self.url).context["command"], "plan": "free", "accept": "on",
                "care": "on", "terms_version": str(self.terms.policy_version)}
        data.update(changes)
        return {key: value for key, value in data.items() if value is not None}

    def counts(self):
        return tuple(self.events.filter(action=action).count() for action in (
            "EFFECT_APPLICATION_SETTINGS", "EFFECT_APPLICATION_QUESTION", "SET_CARE_ASSISTANCE", "BIRTHING"))

    def test_one_press_births_an_organisation_with_no_board(self):
        """One press records the joining choices, the question, CARE and Birth once; a refused press records nothing."""
        self.germinated(constitution="no", votes="no")
        opened = self.client.get(self.url)
        self.assertContains(opened, "Step 3 of 3: Birth.")
        self.assertContains(opened, "You decide as Organisation Coordinator. Each decision is recorded.")
        self.assertNotContains(opened, 'name="applications" checked')
        self.assertContains(self.client.post(self.url, self.press(plan=None)), page.PLAN, status_code=400)
        unticked = self.client.post(self.url, self.press(accept=None))
        self.assertEqual(unticked.status_code, 400)
        self.assertIn(page.ACCEPT, shown(unticked))
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        landed = self.client.post(self.url, self.press(), follow=True)
        self.assertEqual(landed.redirect_chain, [(self.back, 302)])
        self.assertContains(landed, " is born.")
        self.assertNotContains(landed, document.BUTTON)
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        settings = joining(self.lo)
        self.assertEqual((settings.applications_open, settings.directory_listed), (False, False))
        self.assertTrue(models.LOBirthingSnapshot.objects.filter(living_organism=self.lo).exists())
        self.assertRedirects(self.client.get(self.url), self.back, fetch_redirect_response=False)
        self.assertEqual(self.counts(), (1, 1, 1, 1))

    def test_a_stopped_press_is_finished_from_the_coming_back_page(self):
        """A press that stops before the birth itself is finished by Continue, and no act is recorded twice."""
        self.germinated(constitution="no", votes="no")
        with mock.patch.object(page.formation.OrganismBirthingService, "birth_living_organism",
                               side_effect=RuntimeError("stopped")):
            stopped = self.client.post(self.url, self.press(applications="on"), follow=True)
        self.assertIn(page.HALF, shown(stopped))
        self.assertNotIn("Nothing is lost", shown(stopped))
        self.assertContains(stopped, "You were on step 3: Birth.")
        self.assertEqual(self.counts(), (1, 1, 1, 0))
        finished = self.client.post(self.back, {"command": stopped.context["command"]}, follow=True)
        self.assertContains(finished, " is born.")
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        self.assertTrue(joining(self.lo).applications_open)
        self.assertEqual(self.events.filter(action="PHASE_ADVANCE").count(), 2)

    def test_a_board_is_born_and_its_document_follows(self):
        """With a Board, Birth stands even when the governing document fails; the red card's button then records it."""
        self.germinated(constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes", on_board="yes", smallest="3", seats="3")
        opened = self.client.get(self.url)
        self.assertContains(opened, "3 seats. The Board can be opened once voting is on and 3 people are seated.")
        self.assertContains(opened, "Trust deed, 4 March 2019. Recorded when you birth it.")
        with mock.patch.object(page.governing_document, "record", side_effect=RuntimeError("stopped")):
            landed = self.client.post(self.url, self.press(plan="beta"), follow=True)
        self.assertContains(landed, "Its governing document is not recorded yet. Nothing is lost.")
        self.assertContains(landed, document.BUTTON)
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        recorded = self.client.post(reverse("founding-record-document", args=[self.lo.organism_id]), follow=True)
        self.assertContains(recorded, "Your governing document is recorded.")
        self.assertNotContains(recorded, document.BUTTON)

    def test_two_factor_is_read_again_at_the_press(self):
        """A founder without two-factor authentication is sent to set it up, and nothing is recorded."""
        self.germinated(constitution="no", votes="no")
        data = self.press()
        # The founder's own confirmed session is used, so that only the one step replaced here is unmet.
        with mock.patch.object(page.entry, "two_factor_is_on", return_value=False):
            card = self.client.get(self.url)
            self.assertContains(card, "Set up two-factor authentication", status_code=403)
            refused = self.client.post(self.url, data)
        # Direction 139, box 4: the unmet step is named once, on its own card; "Nothing has changed." is said in red.
        self.assertContains(refused, page.entry.TWO_FACTOR, count=1, status_code=403)
        self.assertContains(refused, "Nothing has changed.", status_code=403)
        self.assertNotContains(refused, page.entry.ADDRESS, status_code=403)
        with mock.patch.object(page.entry, "is_address_confirmed", return_value=False):
            unconfirmed = self.client.post(self.url, data)
        self.assertContains(unconfirmed, page.entry.ADDRESS, count=1, status_code=403)
        self.assertContains(unconfirmed, "Nothing has changed.", status_code=403)
        self.assertNotContains(unconfirmed, page.entry.TWO_FACTOR, status_code=403)
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        outsider, _ = founder_with_terms()
        self.assertEqual(signed_in(outsider).get(self.url).status_code, 404)


@override_settings(ALLOWED_HOSTS=["testserver"])
class BirthResumeTests(TransactionTestCase):
    """Stops between saving a choice and putting it in force, two forms, and terms replaced along the way."""

    def setUp(self):
        BirthTests.setUp(self)

    def press(self, **changes):
        return BirthTests.press(self, **changes)

    def rows(self):
        return tuple(model.objects.filter(living_organism=self.lo).count() for model in (
            models.LOGovernanceConfigurationVersion, models.LOApplicationSettingsVersion,
            models.LOApplicationQuestionVersion))

    def born(self):
        return self.events.filter(action="BIRTHING").exists()

    def stop_once(self, action):
        """Stop the first attempt to put this setting in force, after its version is saved."""
        service = drafts.applications.OrganismApplicationService
        real, stopped = service.effect_gateway_version, []

        def effect(gateway, command):
            if command.action is action and not stopped:
                stopped.append(action)
                raise RuntimeError("stopped between saving and putting in force")
            return real(gateway, command)

        return mock.patch.object(service, "effect_gateway_version", autospec=True, side_effect=effect)

    def test_a_stop_at_each_gap_leaves_one_saved_version_and_the_choices_are_kept(self):
        """Stopped between saving and putting in force, each of the three settings is finished from the one saved version."""
        first = self.client.get(self.germinate).context["command"]
        answer = {"constitution": "no", "votes": "no", "act": "germinate"}
        with self.stop_once(Action.EFFECT_GOVERNANCE_CONFIGURATION):
            self.client.post(self.germinate, {"command": first, **answer})
        self.assertEqual(self.rows(), (1, 0, 0))
        again = self.client.get(self.germinate).context["command"]
        self.assertRedirects(self.client.post(self.germinate, {"command": again, **answer}), self.back,
                             fetch_redirect_response=False)
        self.assertEqual(self.rows(), (1, 0, 0))
        with self.stop_once(Action.EFFECT_APPLICATION_SETTINGS):
            stopped = self.client.post(self.url, self.press(applications="on", care="off"), follow=True)
        self.assertEqual(self.rows(), (1, 1, 0))
        self.assertContains(stopped, "What was recorded so far is kept.")
        self.assertNotContains(stopped, "Nothing is lost")
        # The Birth page, opened again, shows the saved joining choice and the held CARE choice.
        opened = self.client.get(self.url)
        self.assertEqual(opened.context["recorded"]["joining"], (True, False))
        self.assertFalse(opened.context["choices"]["care"])
        with self.stop_once(Action.EFFECT_APPLICATION_QUESTION):
            self.client.post(self.back, {"command": stopped.context["command"]})
        self.assertEqual(self.rows(), (1, 1, 1))
        self.assertFalse(self.born())
        command = self.client.get(self.back).context["command"]
        finished = self.client.post(self.back, {"command": command}, follow=True)
        self.assertContains(finished, " is born.")
        self.assertEqual(self.rows()[0], 1)
        self.assertEqual(self.rows()[2], 1)
        self.assertTrue(joining(self.lo).applications_open)
        self.assertIs(page.record_state(self.lo)["care"], False)

    def test_a_second_form_cannot_finish_the_first_forms_choices(self):
        """A form shown before another form's step was recorded is refused, and shown what is now recorded."""
        BirthTests.germinated(self, constitution="no", votes="no")
        one, two = self.press(applications="on"), self.press(plan="beta")
        with mock.patch.object(page.formation.OrganismBirthingService, "birth_living_organism",
                               side_effect=RuntimeError("stopped")):
            self.client.post(self.url, one)
        self.assertFalse(self.born())
        refused = self.client.post(self.url, two)
        self.assertContains(refused, "Some of these choices were recorded while this page was open.", status_code=409)
        self.assertEqual(refused.context["recorded"]["joining"], (True, False))
        self.assertNotContains(refused, 'name="applications"', status_code=409)
        self.assertFalse(refused.context["choices"]["accept"])
        self.assertFalse(self.born())

    def test_replaced_terms_need_fresh_agreement_before_the_form_and_after_a_stop(self):
        """Terms replaced after the page was shown, or after a stop, send the founder back to read and accept; nothing is recorded meanwhile."""
        BirthTests.germinated(self, constitution="no", votes="no")
        old = self.press()
        plan_terms("Second plan terms for a Birth test.")
        asked = self.client.post(self.url, old)
        self.assertContains(asked, "Read the new version and tick the box again.", status_code=409)
        self.assertFalse(asked.context["choices"]["accept"])
        self.assertEqual(BirthTests.counts(self), (0, 0, 0, 0))
        with mock.patch.object(page.formation.OrganismBirthingService, "birth_living_organism",
                               side_effect=RuntimeError("stopped")):
            stopped = self.client.post(self.url, self.press(plan="beta"), follow=True)
        self.assertFalse(self.born())
        third = plan_terms("Third plan terms for a Birth test.")
        sent_back = self.client.post(self.back, {"command": stopped.context["command"]})
        self.assertRedirects(sent_back, self.url, fetch_redirect_response=False)
        self.assertFalse(self.born())
        form = self.client.get(self.url)
        self.assertContains(form, "Read the new version and tick the box again.")
        self.assertEqual((form.context["choices"]["plan"], form.context["choices"]["accept"]), ("beta", False))
        landed = self.client.post(self.url, {"command": form.context["command"], "plan": "beta", "accept": "on"},
                                  follow=True)
        self.assertContains(landed, " is born.")
        self.assertTrue(models.LOBirthingSnapshot.objects.filter(living_organism=self.lo).exists())
        self.assertEqual(page.terms_in_force().policy_version, third.policy_version)

    def test_a_failure_straight_after_birth_is_not_called_a_failed_birth(self):
        """Birth recorded and then a failure: the record is read again, and the founder is told it is born."""
        BirthTests.germinated(self, constitution="no", votes="no")
        real = page.born
        reads = []

        def born_then_fail(organisation):
            reads.append(1)
            if len(reads) == 1:
                raise RuntimeError("failed straight after Birth")
            return real(organisation)

        with mock.patch.object(page, "born", side_effect=born_then_fail):
            landed = self.client.post(self.url, self.press(), follow=True)
        self.assertTrue(self.born())
        self.assertIn(" is born.", shown(landed))
        self.assertNotIn(page.HALF, shown(landed))
