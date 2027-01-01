"""Birthing's agreements: a tick is never carried over to other terms, and terms replaced at the last moment are asked again."""

from hashlib import sha256
from unittest import mock
from uuid import uuid4

from django.core import signing
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import birth, conceive
from core.management.commands import issue_platform_terms as issuing
from src.intevia.services import organism_entitlement_service as entitlement
from src.intevia.services import organism_formation_service as formation
from tests import s015_0021_support as support
from tests import test_founding_birth as births
from tests.test_founding_birth import plan_terms, shown
from tests.test_founding_conceive import answers, founder_with_terms, ready_client

SEVEN_HOURS = 7 * 3600


def later_terms(earlier):
    """A newer version of INTEVIA's terms, in force from now, as an operator's issue leaves it."""
    body = "A later version of the terms, issued for this test. " + uuid4().hex + "\n"
    return models.PlatformTermsVersion.objects.create(
        version_label="LATER-" + uuid4().hex[:8], text_body=body,
        text_commitment="s015r1:" + sha256(body.encode()).hexdigest(),
        published_by_authority_reference="test:historical", effective_from=support.database_now(),
        supersedes=earlier, is_fixture=True)


def aged(command, salt):
    """The same signed command, as it would be seven hours after its page was shown."""
    carried = signing.loads(command, salt=salt)
    # Django writes the moment of signing into the command, between its last two colons.
    then = signing.b62_decode(command.rsplit(":", 2)[1]) - SEVEN_HOURS
    with mock.patch("django.core.signing.time.time", return_value=then):
        return signing.dumps(carried, salt=salt)


def plan_agreed(organisation):
    """The plan version the organisation's recorded agreement names, or None when no agreement is recorded."""
    row = models.LOApplicationSettingsVersion.objects.filter(
        living_organism=organisation, entitlement_choice__isnull=False).order_by("pk").first()
    return row.entitlement_policy_version if row else None


class TermsOrderingKeyTests(SimpleTestCase):
    def test_the_services_wait_on_the_keys_the_issuing_command_takes(self):
        """The founding and the Birth are ordered against new terms by the very keys the issuing command locks."""
        self.assertEqual(formation._PLATFORM_TERMS_ISSUE_LOCK, issuing.LOCK)
        self.assertEqual(entitlement._PLAN_TERMS_RECORD_LOCK, issuing.PLAN_LOCK)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ConceiveAgreementTests(TransactionTestCase):
    def setUp(self):
        self.person, self.terms = founder_with_terms()
        self.url = reverse("founding-conceive")
        self.client = ready_client(self, self.person)
        self.founded = models.LivingOrganism.objects.filter(founder_identity=self.person)

    def test_an_old_form_with_new_terms_comes_back_unticked(self):
        """A form older than six hours, answered after the terms changed, founds nothing until the new terms are ticked."""
        old = aged(self.client.get(self.url).context["command"], conceive._SALT)
        later = later_terms(self.terms)
        stale = self.client.post(self.url, answers(old))
        self.assertContains(stale, "This page was open too long or in another session.", status_code=400)
        self.assertContains(stale, f"INTEVIA terms, version {later.version_label}", status_code=400)
        self.assertContains(stale, "Brackenlight Trust", status_code=400)
        self.assertFalse(stale.context["form"]["terms"].value())
        self.assertNotIn("checked", str(stale.context["form"]["terms"]))
        # Sent back exactly as the page now shows it, with no tick, it founds nothing.
        unticked = self.client.post(self.url, answers(stale.context["command"], terms=None))
        self.assertContains(unticked, conceive.TERMS, status_code=400)
        self.assertFalse(self.founded.exists())
        landed = self.client.post(self.url, answers(unticked.context["command"]), follow=True)
        self.assertContains(landed, "Brackenlight Trust is conceived.")
        self.assertEqual(self.founded.count(), 1)

    def test_a_refused_page_keeps_the_tick_under_the_same_terms(self):
        """A refused press keeps the tick with the other answers while the terms are the same, and founds nothing."""
        command = self.client.get(self.url).context["command"]
        refused = self.client.post(self.url, answers(command, vision="  "))
        self.assertContains(refused, conceive.VISION, status_code=400)
        self.assertContains(refused, "Brackenlight Trust", status_code=400)
        self.assertTrue(refused.context["form"]["terms"].value())
        with mock.patch.object(conceive, "_record", side_effect=RuntimeError("no reply")):
            unknown = self.client.post(self.url, answers(command))
        self.assertContains(unknown, "We could not confirm the result.", status_code=503)
        self.assertTrue(unknown.context["form"]["terms"].value())
        self.assertFalse(self.founded.exists())

    def test_terms_replaced_just_before_the_founding_are_asked_again(self):
        """Terms replaced after the page's own check and before the founding found nothing; the new version is asked."""
        command = self.client.get(self.url).context["command"]
        record, issued = conceive._record, []

        def replaced_then_record(*args):
            issued.append(later_terms(self.terms))
            return record(*args)

        with mock.patch.object(conceive, "_record", side_effect=replaced_then_record):
            asked = self.client.post(self.url, answers(command))
        later = issued[0]
        self.assertContains(asked, f"Read version {later.version_label} and tick the box again.", status_code=409)
        self.assertContains(asked, f"INTEVIA terms, version {later.version_label}", status_code=409)
        self.assertFalse(asked.context["form"]["terms"].value())
        self.assertFalse(self.founded.exists())
        landed = self.client.post(self.url, answers(asked.context["command"]), follow=True)
        self.assertContains(landed, "Brackenlight Trust is conceived.")
        self.assertEqual(self.founded.count(), 1)


@override_settings(ALLOWED_HOSTS=["testserver"])
class BirthAgreementTests(TransactionTestCase):
    def setUp(self):
        births.BirthTests.setUp(self)
        births.BirthTests.germinated(self, constitution="no", votes="no")

    def press(self, **changes):
        return births.BirthTests.press(self, **changes)

    def born(self):
        return models.LOBirthingSnapshot.objects.filter(living_organism=self.lo).exists()

    def test_an_old_form_with_new_terms_comes_back_unticked(self):
        """A form older than six hours, answered after the plan's terms changed, records no agreement until the new terms are ticked."""
        old = aged(self.client.get(self.url).context["command"], birth._SALT)
        newer = plan_terms("Second plan terms for an agreement test.")
        stale = self.client.post(self.url, {"command": old, "plan": "beta", "accept": "on", "care": "off"})
        self.assertEqual(stale.status_code, 400)
        self.assertIn(birth.STALE, shown(stale))
        self.assertEqual(stale.context["terms"].policy_version, newer.policy_version)
        self.assertEqual((stale.context["choices"]["plan"], stale.context["choices"]["care"],
                          stale.context["choices"]["accept"]), ("beta", False, False))
        self.assertNotContains(stale, 'name="accept" checked', status_code=400)
        # Sent back exactly as the page now shows it, with no tick, it records nothing.
        unticked = self.client.post(self.url, {"command": stale.context["command"], "plan": "beta", "care": "off"})
        self.assertEqual(unticked.status_code, 400)
        self.assertIn(birth.ACCEPT, shown(unticked))
        self.assertEqual(births.BirthTests.counts(self), (0, 0, 0, 0))
        self.assertIsNone(plan_agreed(self.lo))
        landed = self.client.post(self.url, {"command": unticked.context["command"], "plan": "beta", "care": "off",
                                             "accept": "on"}, follow=True)
        self.assertContains(landed, " is born.")
        self.assertEqual(plan_agreed(self.lo), newer.policy_version)

    def test_plan_terms_replaced_just_before_birth_are_asked_again(self):
        """Plan terms replaced after the page's own checks and before Birth leave no Birth and no agreement; the new version is asked."""
        service = birth.formation.OrganismBirthingService
        real, issued = service.birth_living_organism, []

        def replaced_then_birth(this, command):
            if not issued:
                issued.append(plan_terms("Plan terms recorded at the last moment."))
            return real(this, command)

        data = self.press(plan="beta", applications="on")
        with mock.patch.object(service, "birth_living_organism", autospec=True, side_effect=replaced_then_birth):
            asked = self.client.post(self.url, data, follow=True)
        newest = issued[0]
        self.assertEqual(asked.redirect_chain, [(self.url, 302)])
        self.assertIn("It is not born.", shown(asked))
        self.assertIn("Read the new version and tick the box again.", shown(asked))
        self.assertNotIn("Nothing has changed for your organisation", shown(asked))
        self.assertFalse(self.born())
        self.assertIsNone(plan_agreed(self.lo))
        self.assertEqual(births.BirthTests.counts(self), (1, 1, 1, 0))
        self.assertEqual(asked.context["terms"].policy_version, newest.policy_version)
        self.assertEqual((asked.context["choices"]["plan"], asked.context["choices"]["accept"]), ("beta", False))
        # Nothing is left for Continue to finish with the old agreement.
        self.assertNotIn("offering", self.client.session.get(birth._session_key(self.lo)) or {})
        landed = self.client.post(self.url, {"command": asked.context["command"], "plan": "beta", "accept": "on"},
                                  follow=True)
        self.assertContains(landed, " is born.")
        self.assertEqual(plan_agreed(self.lo), newest.policy_version)



class BirthByCommandTests(TransactionTestCase):
    def test_a_birth_by_command_is_not_held_to_the_newest_plan_terms(self):
        """Only the Birth page asks the service for the newest plan terms; other callers keep the version they name."""
        self.assertIs(formation.OrganismBirthingService(clock=support.database_now)._require_plan_terms_in_force, False)
        self.assertIs(formation.OrganismBirthingService(
            clock=support.database_now, require_plan_terms_in_force=True)._require_plan_terms_in_force, True)
