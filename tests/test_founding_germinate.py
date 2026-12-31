"""Germinate, the second Birthing page: the questions, waiting, and what one press records."""

from datetime import date
from uuid import uuid4

from unittest import mock

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import answers, germinate as page, progress
from src.intevia.services import organism_formation_service as formation
from tests import s015_0021_support as support
from tests.test_founding_conceive import founder_with_terms
from tests.test_founding_progress import conceived
from tests.test_uc1_office_page import assert_private, signed_in


def germinating(person, terms):
    """An organisation the founder has conceived and that waits on its Germinate page."""
    lo = conceived(person, terms)
    key = uuid4().hex
    formation.OrganismPhaseAdvanceService(clock=support.database_now).advance_phase(formation.PhaseAdvanceCommand(
        credential=person.credential, living_organism_uuid=lo.organism_id, from_phase="CONCEIVING",
        to_phase="GERMINATING", request_reference="birth:" + key, idempotency_key=key))
    return lo


@override_settings(ALLOWED_HOSTS=["testserver"])
class GerminateWithoutBoardTests(TransactionTestCase):
    def setUp(self):
        self.person, terms = founder_with_terms()
        self.lo = germinating(self.person, terms)
        self.url = reverse("founding-germinate", args=[self.lo.organism_id])
        self.back = reverse("founding-continue", args=[self.lo.organism_id])
        self.client = signed_in(self.person)
        self.settings = models.LOGovernanceConfigurationVersion.objects.filter(living_organism=self.lo)

    def press(self, command, **data):
        return self.client.post(self.url, {"command": command, **data})

    def test_waiting_writes_nothing_and_starting_without_a_constitution_germinates_once(self):
        """Waiting records nothing. Starting with no constitution puts governance off and voting off in force, once."""
        outsider, _ = founder_with_terms()
        self.assertEqual(signed_in(outsider).get(self.url).status_code, 404)
        opened = self.client.get(self.url)
        assert_private(self, opened)
        self.assertContains(opened, "Step 2 of 3: Germinate.")
        self.assertNotContains(opened, "Will members decide by vote?")
        command = opened.context["command"]
        unsure = self.press(command, constitution="not_sure", act="answer")
        self.assertContains(unsure, "Do you need one?")
        self.assertContains(unsure, "Wait here until we have one")
        self.assertRedirects(self.press(command, constitution="not_sure", act="wait"), self.back,
                             fetch_redirect_response=False)
        self.assertFalse(self.settings.exists())
        self.assertFalse(models.FoundingAnswers.objects.exists())
        self.assertEqual(progress.read(self.lo)["next"], progress.GERMINATE)
        started = self.press(command, constitution="not_sure", act="start")
        self.assertContains(started, "Without a constitution there is no Board here.")
        self.assertContains(started, page.VOTING_NEEDS_A_BOARD)
        unanswered = self.press(command, constitution="no", act="germinate")
        self.assertContains(unanswered, page.UNANSWERED, status_code=400)
        self.assertFalse(self.settings.exists())
        landed = self.client.post(self.url, {"command": command, "constitution": "no", "votes": "no",
                                             "act": "germinate"}, follow=True)
        self.assertEqual(landed.redirect_chain, [(self.back, 302)])
        self.assertContains(landed, "is germinated.")
        self.assertContains(landed, "Step 3 of 3: Birth")
        chosen = self.settings.get()
        self.assertEqual((chosen.governance_enabled, chosen.cq_active), (False, False))
        self.assertEqual(progress.read(self.lo)["next"], progress.BIRTH)
        self.assertRedirects(self.press(command, constitution="no", votes="no", act="germinate"), self.back,
                             fetch_redirect_response=False)
        self.assertEqual(self.settings.count(), 1)
        self.assertFalse(models.FoundingAnswers.objects.exists())

    def test_a_constitution_with_no_board_keeps_its_title_and_date(self):
        """With a constitution and no Board, the title and date are kept for Birth and governance stays off."""
        command = self.client.get(self.url).context["command"]
        given = dict(constitution="yes", agreed="BOARD", board="no", votes="no", act="germinate")
        self.assertContains(self.press(command, **given, title=" ", date="2020-05-01"), answers.TITLE, status_code=400)
        self.assertContains(self.press(command, **given, title="Rules", date="soon"), answers.DATE, status_code=400)
        asked = self.press(command, constitution="yes", agreed="BOARD", act="answer")
        self.assertContains(asked, "Will a Board govern the organisation?")
        self.assertFalse(self.settings.exists())
        self.assertIsNone(answers.kept(self.lo))
        self.assertRedirects(self.press(command, **given, title="Rules of the practice", date="2020-05-01"),
                             self.back, fetch_redirect_response=False)
        kept = answers.kept(self.lo)
        self.assertEqual((kept.document_title, kept.document_date, kept.smallest_board, kept.board_seats),
                         ("Rules of the practice", date(2020, 5, 1), None, None))
        self.assertEqual(self.settings.get().governance_enabled, False)
        self.assertEqual(progress.read(self.lo)["next"], progress.BIRTH)


@override_settings(ALLOWED_HOSTS=["testserver"])
class GerminateWithBoardTests(TransactionTestCase):
    def setUp(self):
        self.person, terms = founder_with_terms()
        self.lo = germinating(self.person, terms)
        self.url = reverse("founding-germinate", args=[self.lo.organism_id])
        self.back = reverse("founding-continue", args=[self.lo.organism_id])
        self.client = signed_in(self.person)
        self.given = dict(constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes", on_board="yes")

    def recorded(self):
        circles = models.Circle.objects.filter(parent_organism=self.lo, kind="GOVERNANCE")
        return (models.LOGovernanceConfigurationVersion.objects.filter(living_organism=self.lo).count(),
                models.GovernedRule.objects.filter(scope_organism=self.lo, code="GOVERNANCE_CONSTITUTION").count(),
                circles.count(),
                models.CircleParticipation.objects.filter(circle__in=circles, seat_id=page.FOUNDER_SEAT,
                                                          membership__identity=self.person).count())

    def test_a_board_is_set_up_dormant_with_the_founder_seated_once(self):
        """One press records governance on, the seats, the Board and the founder's seat, and keeps both numbers."""
        command = self.client.get(self.url).context["command"]
        asked = self.client.post(self.url, {"command": command, **self.given, "act": "answer"})
        # The page's own words, as shown: a plain apostrophe in the template is not turned into an entity.
        self.assertContains(asked, "INTEVIA's rule: a Board needs at least three members.")
        missing = self.client.post(self.url, {"command": command, **self.given, "smallest": "3", "act": "germinate"})
        self.assertContains(missing, answers.WHOLE, status_code=400)
        fewer = self.client.post(self.url, {"command": command, **self.given, "smallest": "5", "seats": "4",
                                            "act": "germinate"})
        self.assertContains(fewer, "Seats must be at least 5.", status_code=400)
        self.assertEqual(self.recorded(), (0, 0, 0, 0))
        shown = self.client.post(self.url, {"command": command, **self.given, "smallest": "3", "seats": "7",
                                            "act": "answer"})
        self.assertContains(shown, "Voting starts off and has its own switch.")
        self.assertContains(shown, "The Board can be opened once voting is on and 3 people are seated.")
        self.assertNotContains(shown, "Voting is off until")
        press = {"command": command, **self.given, "smallest": "3", "seats": "7", "act": "germinate"}
        self.assertRedirects(self.client.post(self.url, press), self.back, fetch_redirect_response=False)
        self.assertEqual(self.recorded(), (1, 1, 1, 1))
        chosen = models.LOGovernanceConfigurationVersion.objects.get(living_organism=self.lo)
        self.assertEqual((chosen.governance_enabled, chosen.cq_active), (True, False))
        rule = models.GovernedRule.objects.get(scope_organism=self.lo, code="GOVERNANCE_CONSTITUTION")
        self.assertEqual(len(rule.body["seats"]), 7)
        kept = answers.kept(self.lo)
        self.assertEqual((kept.smallest_board, kept.board_seats), (3, 7))
        self.assertEqual(progress.read(self.lo)["next"], progress.BIRTH)
        self.assertRedirects(self.client.post(self.url, press), self.back, fetch_redirect_response=False)
        self.assertEqual(self.recorded(), (1, 1, 1, 1))

    def test_a_seating_whose_reply_is_lost_is_said_to_be_finished(self):
        """The founder is seated and the reply lost: the step is read as finished, and Continue is not promised."""
        command = self.client.get(self.url).context["command"]
        press = {"command": command, **self.given, "smallest": "3", "seats": "3", "act": "germinate"}
        seat = page.board_in_place

        def seated_then_lost(*args):
            seat(*args)
            raise RuntimeError("reply lost after the seating")

        with mock.patch.object(page, "board_in_place", side_effect=seated_then_lost):
            landed = self.client.post(self.url, press, follow=True)
        self.assertContains(landed, " is germinated.")
        self.assertContains(landed, "Step 3 of 3: Birth")
        self.assertNotContains(landed, "Choose Continue")
        self.assertNotContains(landed, "finish that step")
        self.assertEqual(self.recorded(), (1, 1, 1, 1))

    def test_a_stopped_press_is_finished_from_the_coming_back_page(self):
        """A press that stops after the Board is made is finished by Continue, and nothing is recorded twice."""
        command = self.client.get(self.url).context["command"]
        press = {"command": command, **self.given, "smallest": "4", "seats": "4", "act": "germinate"}
        with mock.patch.object(page.boards.OrganismGovernanceService, "seat_governance_circle",
                               side_effect=RuntimeError("stopped")):
            landed = self.client.post(self.url, press, follow=True)
        self.assertContains(landed, "We couldn&#x27;t finish that step.")
        self.assertContains(landed, "You were on step 2: Germinate.")
        self.assertEqual(self.recorded(), (1, 1, 1, 0))
        self.assertEqual(progress.read(self.lo)["next"], progress.GERMINATE)
        # With the founder's seat still empty Germinate is not ticked, and the Birth page does not open.
        self.assertEqual(progress.board_owed(self.lo), ["founder's seat"])
        self.assertEqual(landed.context["journey"]["ticks"],
                         [("Conceived", True), ("Germinated", False), ("Birthed", False)])
        birth = reverse("founding-birth", args=[self.lo.organism_id])
        self.assertRedirects(self.client.get(birth), self.back, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(birth, {"plan": "free", "accept": "on"}), self.back,
                             fetch_redirect_response=False)
        self.assertFalse(models.LivingOrganismEvent.objects.filter(living_organism=self.lo, action="BIRTHING").exists())
        finished = self.client.post(self.back, {"command": landed.context["command"]}, follow=True)
        self.assertContains(finished, "Step 3 of 3: Birth")
        self.assertEqual(self.recorded(), (1, 1, 1, 1))
        self.assertEqual(progress.board_owed(self.lo), [])

    def test_a_press_stopped_before_the_board_is_finished_from_the_germinate_page(self):
        """A press that stops before the arrangement leaves Germinate open; the same answers pressed again finish it once."""
        command = self.client.get(self.url).context["command"]
        press = {"command": command, **self.given, "smallest": "3", "seats": "5", "act": "germinate"}
        with mock.patch.object(page.boards.OrganismGovernanceService, "adopt_governing_instrument",
                               side_effect=RuntimeError("stopped")):
            self.client.post(self.url, press)
        self.assertEqual(self.recorded(), (1, 0, 0, 0))
        self.assertEqual(progress.board_owed(self.lo), ["arrangement", "Board", "founder's seat"])
        self.assertEqual(progress.read(self.lo)["next"], progress.GERMINATE)
        again = self.client.get(self.url)
        self.assertContains(again, 'value="Trust deed"')
        fresh = {**press, "command": again.context["command"]}
        self.assertRedirects(self.client.post(self.url, fresh), self.back, fetch_redirect_response=False)
        self.assertEqual(self.recorded(), (1, 1, 1, 1))
        self.assertEqual(progress.read(self.lo)["next"], progress.BIRTH)

    def test_a_second_press_cannot_mix_in_different_answers(self):
        """Once answers are saved, every route with other answers, or with none, is refused and the saved ones are shown."""
        command = self.client.get(self.url).context["command"]
        press = {"command": command, **self.given, "smallest": "3", "seats": "5", "act": "germinate"}
        with mock.patch.object(page, "governance_in_force", side_effect=RuntimeError("stopped")):
            self.client.post(self.url, press)
        self.assertEqual(self.recorded(), (0, 0, 0, 0))
        self.assertEqual((answers.kept(self.lo).smallest_board, answers.kept(self.lo).board_seats), (3, 5))
        for other in (dict(constitution="no", votes="no"),
                      dict(constitution="not_sure", start_without="1", votes="no"),
                      dict(constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="no", votes="no"),
                      dict(self.given, title="Another deed", smallest="3", seats="5"),
                      dict(self.given, smallest="3", seats="6")):
            refused = self.client.post(self.url, {"command": command, "act": "germinate", **other})
            self.assertContains(refused, "Your saved answers are shown below.", status_code=409)
            self.assertContains(refused, 'value="Trust deed"', status_code=409)
            self.assertContains(refused, 'name="seats" maxlength="5" value="5"', status_code=409)
        self.assertEqual(self.recorded(), (0, 0, 0, 0))
        self.assertEqual(progress.read(self.lo)["next"], progress.GERMINATE)

    def test_a_board_smaller_than_three_continues_with_no_board(self):
        """A smallest Board of two shows the warning and germinates with governance off and no Board."""
        command = self.client.get(self.url).context["command"]
        small = {"command": command, **self.given, "smallest": "2", "seats": "5"}
        warned = self.client.post(self.url, {**small, "act": "answer"})
        self.assertContains(warned, "INTEVIA does not run a Board that small.")
        self.assertContains(warned, "Will members decide by vote?")
        self.assertRedirects(self.client.post(self.url, {**small, "votes": "no", "act": "germinate"}), self.back,
                             fetch_redirect_response=False)
        self.assertEqual(self.recorded(), (1, 0, 0, 0))
        self.assertFalse(models.LOGovernanceConfigurationVersion.objects.get(living_organism=self.lo).governance_enabled)
        kept = answers.kept(self.lo)
        self.assertEqual((kept.smallest_board, kept.board_seats), (2, 5))
        self.assertEqual(progress.read(self.lo)["next"], progress.BIRTH)
