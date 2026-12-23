"""The kept Germinate answers, and coming back to Birthing part way through."""

from datetime import date
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import answers, progress
from src.intevia.services import organism_formation_service as formation
from tests import s015_0021_support as support
from tests import test_birth_without_board as birth
from tests.test_founding_conceive import founder_with_terms
from tests.test_uc1_office_page import assert_private, signed_in


def conceived(person, terms):
    """Found through the service and stop before the move to Germinating, as a failed press leaves it."""
    key = uuid4().hex
    result = formation.OrganismFormationService(clock=support.database_now).found_living_organism(
        formation.FoundLivingOrganismCommand(
            credential=person.credential, name="Alder " + key, purpose="Study together.", vision="Open study.",
            accepted_terms_version_uuid=terms.terms_version_uuid, request_reference="birth:" + key,
            idempotency_key=key))
    return models.LivingOrganism.objects.get(organism_id=result.living_organism_uuid)


def moved_to_germinating(person, lo):
    key = uuid4().hex
    formation.OrganismPhaseAdvanceService(clock=support.database_now).advance_phase(formation.PhaseAdvanceCommand(
        credential=person.credential, living_organism_uuid=lo.organism_id, from_phase="CONCEIVING",
        to_phase="GERMINATING", request_reference="birth:" + key, idempotency_key=key))
    return lo


class FoundingAnswersTests(TransactionTestCase):
    def test_answers_are_kept_once_and_never_replaced_silently(self):
        """The founder's answers are saved once; a repeat is the same row, and different answers are refused."""
        person, terms = founder_with_terms()
        other, _ = founder_with_terms()
        lo = conceived(person, terms)
        given = dict(title="Trust deed", adopted_on=date(2020, 5, 1), smallest_board=3, board_seats=5)
        # Before step 2 the answers have no door: nothing is kept while the organisation is only conceived.
        with self.assertRaisesMessage(answers.AnswersRefused, answers.NOT_GERMINATING):
            answers.keep(person, lo, **given)
        moved_to_germinating(person, lo)
        for change, words in ((dict(title=" "), answers.TITLE), (dict(adopted_on="2020-05-01"), answers.DATE),
                              (dict(board_seats=None), answers.WHOLE), (dict(smallest_board=0), answers.WHOLE),
                              (dict(board_seats=2), "Seats must be at least 3.")):
            with self.assertRaisesMessage(answers.AnswersRefused, words):
                answers.keep(person, lo, **(given | change))
        with self.assertRaisesMessage(answers.AnswersRefused, answers.NOT_FOUNDER):
            answers.keep(other, lo, **given)
        self.assertIsNone(answers.kept(lo))
        row, created = answers.keep(person, lo, **given)
        self.assertTrue(created)
        self.assertEqual((row.document_title, row.document_date, row.smallest_board, row.board_seats),
                         ("Trust deed", date(2020, 5, 1), 3, 5))
        self.assertEqual(answers.keep(person, lo, **given), (row, False))
        with self.assertRaisesMessage(answers.AnswersRefused, answers.ALREADY):
            answers.keep(person, lo, **(given | dict(title="Articles")))
        self.assertEqual(answers.kept(lo).document_title, "Trust deed")
        self.assertEqual(answers.kept_for(person, lo), row)
        self.assertIsNone(answers.kept_for(other, lo))
        self.assertEqual(models.FoundingAnswers.objects.count(), 1)
        second = moved_to_germinating(person, conceived(person, terms))
        plain, _ = answers.keep(person, second, title="Rules", adopted_on=date(2021, 1, 2))
        self.assertEqual((plain.smallest_board, plain.board_seats), (None, None))
        with self.assertRaises(IntegrityError), transaction.atomic():
            models.FoundingAnswers.objects.filter(pk=second.pk).update(smallest_board=4, board_seats=3)
        # Half a Board answer is refused by the table itself, each missing half in turn.
        for half in (dict(smallest_board=3, board_seats=None), dict(smallest_board=None, board_seats=5)):
            with self.assertRaises(IntegrityError), transaction.atomic():
                models.FoundingAnswers.objects.filter(pk=second.pk).update(**half)
        self.assertEqual(models.FoundingAnswers.objects.filter(pk=second.pk).update(smallest_board=3, board_seats=3), 1)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ComingBackTests(TransactionTestCase):
    def test_the_page_finishes_a_half_done_conceive_and_names_the_next_step(self):
        """A founder who comes back sees what is done, finishes a stopped press, and is told which step is next."""
        person, terms = founder_with_terms()
        outsider, _ = founder_with_terms()
        lo = conceived(person, terms)
        url = reverse("founding-continue", args=[lo.organism_id])
        self.assertEqual(progress.read(lo)["next"], progress.FINISH_CONCEIVE)
        self.assertEqual(signed_in(outsider).get(url).status_code, 404)
        client = signed_in(person)
        stopped = client.get(url)
        assert_private(self, stopped)
        self.assertContains(stopped, "Nothing is lost. Choose Continue to finish it.")
        self.assertEqual(stopped.context["journey"]["ticks"],
                         [("Conceived", True), ("Germinated", False), ("Birthed", False)])
        self.assertEqual(signed_in(outsider).post(url, {"command": stopped.context["command"]}).status_code, 404)
        self.assertEqual(progress.read(lo)["next"], progress.FINISH_CONCEIVE)
        self.assertRedirects(client.post(url, {"command": stopped.context["command"]}), url,
                             fetch_redirect_response=False)
        journey = progress.read(lo)
        self.assertEqual((journey["phase"], journey["next"], journey["last_press"]),
                         ("GERMINATING", progress.GERMINATE, "Conceive this organisation"))
        shown = client.get(url)
        self.assertContains(shown, "Step 2 of 3: Germinate")
        self.assertNotContains(shown, 'name="command"')
        waiting = progress.unfinished(person)
        self.assertEqual([(row["url"], row["label"]) for row in waiting], [(url, "Continue birthing " + journey["name"])])
        self.assertEqual(progress.unfinished(outsider), [])

    def test_a_germinated_organisation_is_sent_to_birth(self):
        """Once the choice of governance is in force, Germinated is ticked and Birth is the next step."""
        founded = birth.BirthWithoutBoardTests()
        founded.setUp()
        journey = progress.read(founded.lo)
        self.assertEqual((journey["next"], journey["last_press"]), (progress.BIRTH, "Germinate"))
        self.assertEqual(journey["ticks"], [("Conceived", True), ("Germinated", True), ("Birthed", False)])
        page = signed_in(founded.founder).get(reverse("founding-continue", args=[founded.lo.organism_id]))
        self.assertContains(page, "Step 3 of 3: Birth")
