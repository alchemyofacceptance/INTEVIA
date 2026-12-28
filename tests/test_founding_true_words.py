"""Birthing says what is true: what is saved, what is recorded, what voting waits for, and the way back from Home."""

from unittest import mock
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import birth, conceive, drafts, germinate, governing_document as document, progress
from core.organism_contract import OrganismAction as Action
from src.intevia.services import organism_formation_service as formation
from tests import s015_0021_support as support
from tests import test_founding_birth as births
from tests.test_founding_birth import plan_terms, shown
from tests.test_founding_conceive import answers, founder_with_terms, ready_client
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class BornRecordTests(TransactionTestCase):
    def setUp(self):
        births.BirthTests.setUp(self)

    def press(self, **changes):
        return births.BirthTests.press(self, **changes)

    def test_the_plans_own_row_is_never_read_as_an_unfinished_joining_choice(self):
        """Once born, the row that carries the plan is not offered as a joining choice a stopped step left behind."""
        births.BirthTests.germinated(self, constitution="no", votes="no")
        self.client.post(self.url, self.press(applications="on"))
        # Born with no Board, voting is off as the founder was told.
        self.assertIs(progress.voting_switch(self.lo), False)
        self.assertTrue(models.LOApplicationSettingsVersion.objects.filter(
            living_organism=self.lo, entitlement_choice__isnull=False).exists())
        self.assertIsNone(drafts.pending(self.lo, Action.EFFECT_APPLICATION_SETTINGS))
        self.assertEqual(birth.record_state(self.lo)["joining"], (True, False))

    def test_a_reply_lost_after_the_document_is_adopted_is_read_from_the_record(self):
        """When recording the governing document succeeds and its reply is lost, the founder is not told it is unrecorded."""
        births.BirthTests.germinated(self, constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes", on_board="yes",
                              smallest="3", seats="3")
        record = document.record

        def recorded_then_lost(*args):
            record(*args)
            raise RuntimeError("reply lost after the adoption")

        with mock.patch.object(birth.governing_document, "record", side_effect=recorded_then_lost):
            landed = self.client.post(self.url, self.press(plan="beta"), follow=True)
        self.assertIn(" is born.", shown(landed))
        self.assertNotIn("not recorded yet", shown(landed))
        self.assertNotIn("could not confirm", shown(landed))
        self.assertNotContains(landed, document.BUTTON)

    def test_the_check_says_voting_needs_its_own_switch(self):
        """With a Board, the check before Birth says voting has its own switch as well as the Board's opening."""
        births.BirthTests.germinated(self, constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes", on_board="yes",
                              smallest="3", seats="3")
        opened = self.client.get(self.url)
        self.assertIn(birth.VOTING_WITH_BOARD[progress.voting_switch(self.lo)], shown(opened))
        self.assertIn("The Board can be opened once voting is on and 3 people are seated.", shown(opened))
        self.assertNotIn("apart from opening the Board", shown(opened))
        self.assertNotIn("Off until the Board opens", shown(opened))
        self.assertNotIn("turned on before the Board is opened", shown(opened))

    def test_a_birth_that_cannot_be_read_back_is_never_said_to_be_unborn(self):
        """Born, the reply lost, the read-back failing and newer terms in force: unconfirmed is said, never "It is not born"."""
        births.BirthTests.germinated(self, constitution="no", votes="no")
        acts = birth.acts

        def born_then_lost(*args):
            acts(*args)
            plan_terms("Plan terms recorded just after the birth.")
            raise RuntimeError("reply lost after the birth")

        with mock.patch.object(birth, "acts", side_effect=born_then_lost), \
                mock.patch.object(birth, "born", side_effect=RuntimeError("unread")):
            self.assertRedirects(self.client.post(self.url, self.press()), self.back, fetch_redirect_response=False)
        words = shown(self.client.get(self.back))
        self.assertIn("We could not confirm whether ", words)
        self.assertNotIn("It is not born", words)
        self.assertNotIn("couldn't finish", words)
        self.assertIn(" is born.", words)


@override_settings(ALLOWED_HOSTS=["testserver"])
class StoppedWithoutBoardTests(TransactionTestCase):
    def setUp(self):
        births.BirthTests.setUp(self)

    def test_a_stopped_start_without_a_constitution_is_finished_by_continue(self):
        """A founder with no constitution whose Germinate stopped is told the choice is saved, and Continue finishes it once."""
        first = self.client.get(self.germinate).context["command"]
        answer = {"constitution": "no", "votes": "no", "act": "germinate"}
        with births.BirthResumeTests.stop_once(self, Action.EFFECT_GOVERNANCE_CONFIGURATION):
            stopped = self.client.post(self.germinate, {"command": first, **answer}, follow=True)
        saved = models.LOGovernanceConfigurationVersion.objects.filter(living_organism=self.lo)
        self.assertEqual(saved.count(), 1)
        self.assertTrue(germinate.stopped_without_board(self.lo))
        self.assertContains(stopped, "You were on step 2: Germinate.")
        self.assertContains(stopped, "Nothing is lost. Choose Continue to finish it.")
        again = self.client.get(self.germinate)
        self.assertIn(germinate.ROUTE_SAVED_WITHOUT, shown(again))
        finished = self.client.post(self.back, {"command": stopped.context["command"]}, follow=True)
        self.assertContains(finished, "Step 3 of 3: Birth")
        self.assertEqual(progress.read(self.lo)["next"], progress.BIRTH)
        self.assertEqual(saved.count(), 1)
        self.assertFalse(saved.get().governance_enabled)
        self.assertFalse(germinate.stopped_without_board(self.lo))

    def test_after_a_stop_kept_answers_are_not_called_unsaved_and_a_finished_step_is_said_finished(self):
        """Answers kept and the choice unsaved are told apart. Then the choice is put in force, its reply lost, and the step is finished."""
        answer = {"constitution": "yes", "agreed": "BOARD", "title": "Rules of the practice", "date": "2020-05-01", "board": "no",
                  "votes": "no", "act": "germinate"}
        first = self.client.get(self.germinate).context["command"]
        with mock.patch.object(drafts.applications.OrganismApplicationService, "save_gateway_draft",
                               side_effect=RuntimeError("stopped before the first draft")):
            stopped = self.client.post(self.germinate, {"command": first, **answer}, follow=True)
        self.assertIn(germinate.KEPT, shown(stopped))
        self.assertNotIn(germinate.NOT_SAVED, shown(stopped))
        self.assertNotIn("Choose Continue", shown(stopped))
        in_force = germinate.governance_in_force

        def recorded_then_lost(*args):
            in_force(*args)
            raise RuntimeError("reply lost after the choice was put in force")

        again = self.client.get(self.germinate).context["command"]
        with mock.patch.object(germinate, "governance_in_force", side_effect=recorded_then_lost):
            landed = self.client.post(self.germinate, {"command": again, **answer}, follow=True)
        self.assertIn(" is germinated.", shown(landed))
        self.assertNotIn("finish that step", shown(landed))
        self.assertContains(landed, "Step 3 of 3: Birth")
        # With no Board the preset leaves voting off, and the final check reads the switch to say so.
        self.assertIs(progress.voting_switch(self.lo), False)
        self.assertIn(("Voting", "Off"), birth.check(self.lo, self.person)["rows"])

    def test_a_first_draft_that_was_never_saved_is_not_called_kept(self):
        """When the choice itself could not be saved, the founder is told so and is not told nothing is lost."""
        first = self.client.get(self.germinate).context["command"]
        with mock.patch.object(drafts.applications.OrganismApplicationService, "save_gateway_draft",
                               side_effect=RuntimeError("stopped before the first draft")):
            stopped = self.client.post(self.germinate, {"command": first, "constitution": "no", "votes": "no",
                                                        "act": "germinate"}, follow=True)
        self.assertFalse(models.LOGovernanceConfigurationVersion.objects.filter(living_organism=self.lo).exists())
        self.assertIn(germinate.NOT_SAVED, shown(stopped))
        self.assertNotIn("Nothing is lost", shown(stopped))
        self.assertIsNone(stopped.context["command"])


@override_settings(ALLOWED_HOSTS=["testserver"])
class HomeWayBackTests(TransactionTestCase):
    def test_home_links_an_unfinished_birthing_and_never_an_operators_founding(self):
        """Home shows Continue birthing for an organisation conceived on the page, and nothing for one an operator's command founded."""
        person, terms = founder_with_terms()
        key = uuid4().hex
        by_command = formation.OrganismFormationService(clock=support.database_now).found_living_organism(
            formation.FoundLivingOrganismCommand(
                credential=person.credential, name="Operator " + key, purpose="Founded by a command.",
                accepted_terms_version_uuid=terms.terms_version_uuid, request_reference="operator-test:found:" + key,
                idempotency_key=key))
        client = ready_client(self, person)
        home = reverse("shell")
        self.assertEqual(progress.unfinished(person), [])
        self.assertNotContains(client.get(home), "Continue birthing")
        url = reverse("founding-conceive")
        client.post(url, answers(client.get(url).context["command"]))
        ours = models.LivingOrganism.objects.filter(founder_identity=person).exclude(
            organism_id=by_command.living_organism_uuid).get()
        back = reverse("founding-continue", args=[ours.organism_id])
        shown_home = client.get(home)
        self.assertContains(shown_home, f'<a class="button primary" href="{back}">Continue birthing Brackenlight Trust</a>')
        self.assertNotContains(shown_home, "Operator " + key)
        self.assertEqual([row["url"] for row in progress.unfinished(person)], [back])
        outsider, _ = founder_with_terms()
        self.assertNotContains(signed_in(outsider).get(home), "Continue birthing")

    def test_conceive_reads_the_record_before_it_warns_that_the_step_failed(self):
        """The move to Germinating is made and its reply lost: the founder is told it is conceived, with no warning."""
        person, _ = founder_with_terms()
        client = ready_client(self, person)
        url = reverse("founding-conceive")
        move = conceive.germinating

        def moved_then_lost(*args):
            move(*args)
            raise RuntimeError("reply lost after the move")

        with mock.patch.object(conceive, "germinating", side_effect=moved_then_lost):
            landed = client.post(url, answers(client.get(url).context["command"]), follow=True)
        self.assertIn("Brackenlight Trust is conceived.", shown(landed))
        self.assertNotIn("couldn't finish", shown(landed))
        self.assertContains(landed, "Step 2 of 3: Germinate")
