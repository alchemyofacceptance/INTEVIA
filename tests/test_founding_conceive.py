"""Conceive, the first Birthing page: who may open it, and what one press records."""

from hashlib import sha256
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import conceive as page, entry, presets
from email_foundation.models import AddressRecord
from src.intevia.services import organism_formation_service as formation
from tests import s015_0021_support as support, second_step_support
from tests.test_uc1_office_page import assert_private, signed_in

PASSWORD = "governed-test-password"


def founder_with_terms():
    tag = uuid4().hex
    person = support.register_test_learner(username="conceive-" + tag, password=PASSWORD)
    with transaction.atomic(), connection.cursor() as cursor:
        support.seed_fixture_substitute_authority(cursor, "principal-" + tag)
    now = support.database_now()
    return person, support.registration_terms_version_in_force(effective_at=now, received_at=now)


def ready_client(case, person):
    """A signed-in founder whose address is confirmed and whose session passed two-factor."""
    _, _, tag = second_step_support.turn_on(case, person, PASSWORD)
    client = signed_in(person)
    second_step_support.pass_session(client, tag)
    return client


def answers(command, **changes):
    data = {"command": command, "name": "Brackenlight Trust", "purpose": "To bring free music lessons to children.",
            "vision": "Every child in reach of a teacher.", "mission": "", "values": "", "terms": "on"}
    data.update(changes)
    return {key: value for key, value in data.items() if value is not None}


@override_settings(ALLOWED_HOSTS=["testserver"])
class ConceiveEntryTests(TransactionTestCase):
    def test_home_leads_to_the_four_paths_and_they_lead_to_step_1(self):
        """Home links to the page before step 1 and never to step 1: a main button for a person in no organisation, a plain link for a member."""
        person, terms = founder_with_terms()
        client, home, paths = ready_client(self, person), reverse("shell"), reverse("founding-four-paths")
        alone = client.get(home)
        self.assertContains(alone, f'<a class="button primary" href="{paths}">See how to start</a>', html=True)
        shown = client.get(paths)
        assert_private(self, shown)
        self.assertContains(shown, "If you have a constitution but no Board, voting stays off.")
        self.assertNotContains(shown, "Your organisation is born straight away.")
        self.assertContains(shown, "At step 3, choose how people join and what help you want.")
        self.assertContains(shown, f'href="{reverse("founding-conceive")}"', count=1)
        page._record(SimpleNamespace(user=person.credential), dict(
            name="Fennimere Meadow Trust", purpose="Care.", vision="A meadow.", mission=None, values=None), terms, uuid4().hex)
        member = client.get(home)
        self.assertContains(member, f'<a class="button secondary" href="{paths}">Start another organisation</a>', html=True)
        for read in (alone, member):
            self.assertNotContains(read, f'href="{reverse("founding-conceive")}"')

    def test_path_1_says_when_no_file_can_be_read(self):
        """The line about applying for the Beta stands on path 1 only where INTEVIA cannot read a constitution from its file."""
        person, _ = founder_with_terms()
        client, line = signed_in(person), "INTEVIA cannot read a file yet."
        with override_settings(INTEVIA_CONSTITUTION_IMPORT_OPEN=False):
            closed = client.get(reverse("founding-four-paths"))
            self.assertContains(closed, line, count=1)
            self.assertNotContains(closed, "You can ask INTEVIA to read the file.")
            self.assertNotContains(closed, "Give INTEVIA your constitution as a Word or PDF file.")
            self.assertContains(closed, "Enter the title of your constitution, when it was agreed and who agreed it.")
        with override_settings(INTEVIA_CONSTITUTION_IMPORT_OPEN=True):
            opened = client.get(reverse("founding-four-paths"))
            self.assertNotContains(opened, line)
            self.assertContains(opened, "You can ask INTEVIA to read the file. You check what it finds.")

    def test_the_notice_about_meetings_follows_the_setting(self):
        """The notice for a Board that decides only at meetings says what a meeting can decide where meetings are open, and that none can where they are shut."""
        person, _ = founder_with_terms()
        client, shut = signed_in(person), "INTEVIA cannot hold a vote at a meeting yet."
        self.assertContains(client.get(reverse("founding-four-paths")), shut, count=1)
        with override_settings(INTEVIA_BOARD_MEETINGS=True):
            opened = client.get(reverse("founding-four-paths"))
        self.assertNotContains(opened, shut)
        self.assertContains(opened, "It cannot yet hold one on a Policy, a seat, an office or a payment.", count=1)
        self.assertContains(opened, "Your Board can confirm its constitution at a meeting.", count=1)

    def test_address_then_two_factor_open_the_page(self):
        """Birthing opens only to a person with a confirmed address and two-factor authentication on."""
        person, _ = founder_with_terms()
        url = reverse("founding-conceive")
        client = signed_in(person)
        first = client.get(url)
        assert_private(self, first)
        self.assertContains(first, entry.ADDRESS, status_code=403)
        self.assertContains(first, entry.TWO_FACTOR, status_code=403)
        self.assertNotContains(first, 'name="purpose"', status_code=403)
        AddressRecord.objects.create(identity=person, verified_address="founder@example.invalid",
                                     verified_at=support.database_now())
        second = client.get(url)
        self.assertNotContains(second, entry.ADDRESS, status_code=403)
        self.assertContains(second, entry.TWO_FACTOR, status_code=403)
        self.assertContains(second, "next=%2Fbirth%2F", status_code=403)
        self.assertEqual(client.post(url, answers("unsigned")).status_code, 403)
        self.assertFalse(models.LivingOrganism.objects.filter(founder_identity=person).exists())
        opened = ready_client(self, person).get(url)
        self.assertContains(opened, 'name="purpose"')
        self.assertContains(opened, "Step 1 of 3: Conceive.")
        # A plain apostrophe written in the template is shown as it is, not as an entity.
        self.assertContains(opened, "Until then, the Organisation Coordinator makes everyday decisions, and a change to "
                            "your constitution needs every member's recorded agreement.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class ConceivePressTests(TransactionTestCase):
    def test_one_press_conceives_once_and_refusals_change_nothing(self):
        """Each refusal names its cause and records nothing. One accepted press founds one organisation in Germinating."""
        person, terms = founder_with_terms()
        url = reverse("founding-conceive")
        client = ready_client(self, person)
        shown = client.get(url)
        self.assertContains(shown, f"INTEVIA terms, version {terms.version_label}")
        command = shown.context["command"]
        founded = models.LivingOrganism.objects.filter(founder_identity=person)
        for change, words in ((dict(vision="  "), page.VISION), (dict(purpose=""), page.PURPOSE),
                              (dict(name=""), page.NAME), (dict(terms=None), page.TERMS)):
            refused = client.post(url, answers(command, **change))
            self.assertContains(refused, words.replace("'", "&#x27;"), status_code=400)
            self.assertContains(refused, 'role="alert"', status_code=400)
        self.assertFalse(founded.exists())
        landed = client.post(url, answers(command), follow=True)
        lo = founded.get()
        back = reverse("founding-continue", args=[lo.organism_id])
        self.assertEqual(landed.redirect_chain, [(back, 302)])
        self.assertContains(landed, "Brackenlight Trust is conceived.")
        self.assertContains(landed, "Step 2 of 3: Germinate")
        now = support.database_now()
        state = formation.OrganismPhaseAdvanceService(clock=support.database_now).assess_readiness(
            formation.PhaseReadinessQuery(living_organism_uuid=lo.organism_id, from_phase="GERMINATING",
                                          to_phase="BIRTHING", effective_at=now, evaluated_at=now))
        self.assertEqual(state.current_phase, "GERMINATING")
        details = models.LOFoundingContentVersion.objects.get(living_organism=lo)
        self.assertEqual((details.vision, details.mission), ("Every child in reach of a teacher.", None))
        self.assertRedirects(client.post(url, answers(command)), back, fetch_redirect_response=False)
        self.assertEqual(founded.count(), 1)
        again = client.get(url).context["command"]
        taken = client.post(url, answers(again))
        self.assertContains(taken, page.NAME_UNUSABLE.replace("'", "&#x27;"), status_code=409)
        self.assertEqual(founded.count(), 1)

    def test_presets_are_two_named_versions(self):
        """The answers pick the preset: a Board takes the charity's starting settings, no Board the teaching practice's."""
        self.assertEqual((presets.for_answers(board=True)["name"], presets.for_answers(board=True)["governance_enabled"]),
                         ("Charity with a Board", True))
        self.assertEqual((presets.for_answers(board=False)["name"], presets.for_answers(board=False)["governance_enabled"]),
                         ("Teaching practice", False))
        self.assertTrue(all(row["version"] == 1 and row["cq_active"] is False for row in presets.PRESETS.values()))


@override_settings(ALLOWED_HOSTS=["testserver"])
class ConceiveTermsAndRepeatTests(TransactionTestCase):
    def setUp(self):
        self.person, self.terms = founder_with_terms()
        self.url = reverse("founding-conceive")
        self.client = ready_client(self, self.person)
        self.founded = models.LivingOrganism.objects.filter(founder_identity=self.person)

    def test_a_founder_accepts_only_the_terms_they_were_shown(self):
        """When newer terms come into force after the page was shown, nothing is founded until they are accepted."""
        command = self.client.get(self.url).context["command"]
        body = "A later version of the terms, issued for this test.\n"
        later = models.PlatformTermsVersion.objects.create(
            version_label="LATER-" + uuid4().hex[:8], text_body=body,
            text_commitment="s015r1:" + sha256(body.encode()).hexdigest(),
            published_by_authority_reference="test:historical", effective_from=support.database_now(),
            supersedes=self.terms, is_fixture=True)
        asked = self.client.post(self.url, answers(command))
        self.assertContains(asked, f"Read version {later.version_label} and tick the box again.", status_code=409)
        self.assertContains(asked, "Brackenlight Trust", status_code=409)
        self.assertFalse(asked.context["form"]["terms"].value())
        self.assertFalse(self.founded.exists())
        landed = self.client.post(self.url, answers(asked.context["command"]), follow=True)
        self.assertContains(landed, "Brackenlight Trust is conceived.")
        self.assertEqual(self.founded.count(), 1)
        # The first page's own command, pressed again after it all, finds nothing of its own and founds nothing more.
        self.assertEqual(self.client.post(self.url, answers(command)).status_code, 409)
        self.assertEqual(self.founded.count(), 1)

    def test_a_lost_reply_is_answered_from_the_founders_own_receipt(self):
        """A founding whose reply is lost is recognised by its receipt; with no receipt the result is called unknown."""
        command = self.client.get(self.url).context["command"]
        record = page._record
        with mock.patch.object(page, "_record", side_effect=RuntimeError("no reply")):
            unknown = self.client.post(self.url, answers(command))
        self.assertContains(unknown, "We could not confirm the result.", status_code=503)
        self.assertNotContains(unknown, "Nothing has changed", status_code=503)
        self.assertEqual(unknown.context["command"], command)
        self.assertFalse(self.founded.exists())

        def recorded_then_lost(*args):
            record(*args)
            raise RuntimeError("reply lost after the founding was recorded")

        with mock.patch.object(page, "_record", side_effect=recorded_then_lost):
            landed = self.client.post(self.url, answers(command), follow=True)
        lo = self.founded.get()
        self.assertEqual(landed.redirect_chain, [(reverse("founding-continue", args=[lo.organism_id]), 302)])
        self.assertContains(landed, "Brackenlight Trust is conceived.")
        # A repeat after newer terms are in force still finds its own founding.
        body = "Another later version.\n"
        models.PlatformTermsVersion.objects.create(
            version_label="LATER-" + uuid4().hex[:8], text_body=body,
            text_commitment="s015r1:" + sha256(body.encode()).hexdigest(),
            published_by_authority_reference="test:historical", effective_from=support.database_now(),
            supersedes=self.terms, is_fixture=True)
        self.assertRedirects(self.client.post(self.url, answers(command)),
                             reverse("founding-continue", args=[lo.organism_id]), fetch_redirect_response=False)
        self.assertEqual(self.founded.count(), 1)
