""""Are you yourself on that Board?": only a founder who says yes is seated (direction 313, his rulings AAF)."""
import re
from html import unescape
from unittest import mock

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models
from core.founding import answers, germinate as page, progress
from tests import test_founding_birth as births
from tests import test_law_acts as law
from tests.test_founding_conceive import founder_with_terms, ready_client
from tests.test_founding_germinate import germinating
from tests.test_uc1_office_page import signed_in

QUESTION = "Are you yourself on that Board?"


def text(answer):
    shown = re.search(r"<main.*</main>", answer.content.decode(), flags=re.S)[0]
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", shown)))


@override_settings(ALLOWED_HOSTS=["testserver"])
class NobodySitsTests(TransactionTestCase):
    def test_the_first_trustee_is_seated_by_the_ordinary_road(self):
        """The test before the box. Nobody sits, the founder least of all. The Coordinator offers, the member accepts, the Coordinator seats them: three times, by the pages."""
        owner, founder = law.ordinary_birth(offering_choice="FREE", board_seats=5, seat_founder=False)
        coordinator = signed_in(founder)
        self.assertEqual(board_seats._board(owner)["held"], [])
        for number in range(3):
            member = law.add_member(owner)
            place = models.OrganismMembership.objects.get(living_organism=owner, identity=member)
            coordinator.post(reverse("board_seat_offer_make", args=[owner.organism_id]), {"member": place.pk, "no_term": "yes"})
            offer = models.BoardSeatOffer.objects.get(membership=place)
            signed_in(member).post(reverse("board_seat_offer", args=[owner.organism_id, offer.offer_uuid]), {"answer": "accept"})
            said = coordinator.post(reverse("board_seat_confirm", args=[owner.organism_id, offer.offer_uuid]), follow=True)
            self.assertIn(" is a trustee.", text(said))
            held = models.CircleParticipation.objects.get(membership=place, seat_id=f"trustee-{number}")
            self.assertEqual((held.decision.constitutional_route, len(board_seats._board(owner)["held"])), ("APPOINTMENT", number + 1))


@override_settings(ALLOWED_HOSTS=["testserver"])
class OnThatBoardTests(TransactionTestCase):
    def setUp(self):
        self.person, terms = founder_with_terms()
        self.lo = germinating(self.person, terms)
        self.client = ready_client(self, self.person)
        self.url, self.back, self.birth = (reverse(name, args=[self.lo.organism_id]) for name in (
            "founding-germinate", "founding-continue", "founding-birth"))
        self.given = dict(constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes",
                          smallest="3", seats="5")

    def press(self, act="germinate", **more):
        command = self.client.get(self.url).context
        sent = {"command": command["command"] if command and "command" in command else "", "act": act, **self.given, **more}
        return self.client.post(self.url, sent, follow=True)

    def recorded(self):
        """The arrangement, the Board, and everybody who holds or held a seat on it."""
        circles = models.Circle.objects.filter(parent_organism=self.lo, kind="GOVERNANCE")
        return (models.GovernedRule.objects.filter(scope_organism=self.lo, code="GOVERNANCE_CONSTITUTION").count(),
                circles.count(), models.CircleParticipation.objects.filter(circle__in=circles).count())

    def test_the_question_is_asked_and_nothing_is_ticked(self):
        """It comes with the two numbers, and not before. Each answer's meaning stands on the page."""
        self.assertNotIn(QUESTION, text(self.press("answer", smallest="", seats="")))
        shown = self.press("answer")
        self.assertIn(QUESTION, text(shown))
        self.assertNotRegex(shown.content.decode(), r'name="on_board"[^>]* checked')
        name = shown.context["journey"]["name"]
        for said in ("A member of the Board may be called a trustee, a director, a governor or a committee member.",
                     f"INTEVIA will record that you are a trustee of {name}.",
                     "After Birth you offer the 5 seats to the Board's members. The Board can vote once three have taken their seats.",
                     "When you are appointed, the seat is offered to you and you accept it, as every trustee does."):
            self.assertIn(said, text(shown))

    def test_unanswered_records_nothing(self):
        """No answer, and an answer that the page does not offer."""
        for sent in ({}, {"on_board": "maybe"}):
            refused = self.press(**sent)
            self.assertEqual(refused.status_code, 400)
            self.assertIn(page.UNANSWERED, text(refused))
            self.assertIsNone(answers.kept(self.lo))
            self.assertEqual(self.recorded(), (0, 0, 0))

    def test_only_yes_seats_the_founder_and_each_answer_is_kept(self):
        """Yes: as before. No, and not yet: the arrangement and the Board, and nobody in a seat. Germinate is finished."""
        for said, seated in (("yes", 1), ("no", 0), ("not_yet", 0)):
            with self.subTest(said):
                self.setUp()
                landed = self.press(on_board=said)
                self.assertIn(" is germinated.", text(landed))
                self.assertIn("Step 3 of 3: Birth", text(landed))
                self.assertEqual(self.recorded(), (1, 1, seated))
                self.assertEqual(answers.kept(self.lo).founder_on_board, said)
                self.assertEqual((progress.board_owed(self.lo), progress.read(self.lo)["next"]), ([], progress.BIRTH))
                self.assertEqual(self.client.get(self.birth).status_code, 200)

    def test_pressed_twice_and_with_another_answer(self):
        """The same press again changes nothing. While the step is open, another answer is refused and the first is shown."""
        with mock.patch.object(page, "governance_in_force", side_effect=RuntimeError("stopped")):
            self.press(on_board="no")
        for other in ("yes", "not_yet"):
            refused = self.press(on_board=other)
            self.assertEqual(refused.status_code, 409)
            self.assertIn(page.MISMATCH, text(refused))
            self.assertRegex(refused.content.decode(), r'name="on_board" value="no"[^>]* checked')
            self.assertEqual(self.recorded(), (0, 0, 0))
        old = {"command": self.client.get(self.url).context["command"], "act": "germinate", **self.given, "on_board": "no"}
        for _ in range(2):
            self.client.post(self.url, old)
            self.assertEqual((self.recorded(), answers.kept(self.lo).founder_on_board), ((1, 1, 0), "no"))
        # Germinate is finished. An old page that says yes seats nobody.
        self.client.post(self.url, old | {"on_board": "yes"})
        self.assertEqual((self.recorded(), answers.kept(self.lo).founder_on_board), ((1, 1, 0), "no"))

    def test_stopped_at_each_step_and_finished_from_the_page_it_comes_back_to(self):
        """Stopped at the arrangement, at the Board, and after the Board. Continue reaches the end the answer asks for."""
        service = page.boards.OrganismGovernanceService
        for said, seats in (("no", 0), ("not_yet", 0), ("yes", 1)):
            for step, owed in (("adopt_governing_instrument", ["arrangement", "Board"]), ("create_governance_circle", ["Board"])):
                with self.subTest(said, step=step):
                    self.setUp()
                    with mock.patch.object(service, step, side_effect=RuntimeError("stopped")):
                        landed = self.press(on_board=said)
                    self.assertIn(page.HALF, text(landed))
                    self.assertEqual(progress.board_owed(self.lo), owed + ["founder's seat"] * seats)
                    self.assertIn("You were on step 2: Germinate.", text(landed))
                    done = self.client.post(self.back, {"command": landed.context["command"]}, follow=True)
                    self.assertIn("Step 3 of 3: Birth", text(done))
                    self.assertEqual((self.recorded(), progress.board_owed(self.lo)), ((1, 1, seats), []))
        # The seat's own command is never reached on "no": where it would stop, nothing stops.
        self.setUp()
        with mock.patch.object(service, "seat_governance_circle", side_effect=RuntimeError("stopped")) as seat:
            self.assertIn(" is germinated.", text(self.press(on_board="no")))
        self.assertEqual((seat.call_count, self.recorded()), (0, (1, 1, 0)))

    def test_a_reply_lost_after_the_board_is_read_as_finished(self):
        """On "no" nothing is owed after the Board, so a lost reply is not called a step that could not be finished."""
        real = page.board_in_place

        def lost(*args):
            real(*args)
            raise RuntimeError("the reply was lost")
        with mock.patch.object(page, "board_in_place", side_effect=lost):
            landed = self.press(on_board="no")
        self.assertIn(" is germinated.", text(landed))
        self.assertNotIn("finish that step", text(landed))

    def test_a_row_kept_before_the_question_stays_as_it_was(self):
        """The answers were kept, the press stopped, and then the question came. It is not asked. The step ends as it began: the founder is seated."""
        with mock.patch.object(page, "governance_in_force", side_effect=RuntimeError("stopped")):
            self.press(on_board="yes")
        models.FoundingAnswers.objects.filter(living_organism=self.lo).update(founder_on_board="")
        self.assertNotIn(QUESTION, text(self.client.get(self.url)))
        self.assertEqual(progress.board_owed(self.lo), ["arrangement", "Board", "founder's seat"])
        # An answer sent from an old page is refused, and not dropped in silence.
        self.assertEqual(self.press(on_board="no").status_code, 409)
        self.assertIn(" is germinated.", text(self.press()))
        self.assertEqual((self.recorded(), answers.kept(self.lo).founder_on_board), ((1, 1, 1), ""))

    def test_a_board_that_intevia_does_not_run_asks_nothing(self):
        """A smallest Board of two starts without a Board, and no answer is kept."""
        self.assertNotIn(QUESTION, text(self.press("answer", smallest="2")))
        self.press(smallest="2", votes="no", on_board="yes")
        self.assertEqual((answers.kept(self.lo).founder_on_board, self.recorded()), ("", (0, 0, 0)))

    def test_a_founder_who_said_no_is_born_coordinator_with_no_seat(self):
        """Birth's check says so. After Birth: Organisation Coordinator, no seat, no office of the Board, and no vote. The Board has 0 of 5."""
        terms = births.plan_terms()
        for said, line in (("no", "You hold no seat on the Board, and you stay its Organisation Coordinator."),
                           ("not_yet", "You hold no seat on the Board for now, and you stay its Organisation Coordinator.")):
            with self.subTest(said):
                self.setUp()
                self.press(on_board=said)
                check = self.client.get(self.birth)
                self.assertIn("First seat Not taken. " + line, text(check))
                born = self.client.post(self.birth, {"command": check.context["command"], "plan": "free", "accept": "on", "care": "on",
                                                     "terms_version": str(terms.policy_version)}, follow=True)
                self.assertIn(" is born.", text(born))
                self.assertEqual(self.recorded(), (1, 1, 0))
                offices = models.ContextualRoleAssignment.objects.filter(
                    membership__identity=self.person, membership__living_organism=self.lo).values_list("role_definition__code", flat=True)
                self.assertEqual(list(offices), ["COORDINATOR"])
                self.assertTrue(board_seats._coordinator(self.lo, self.person))
                board = board_seats._board(self.lo)
                self.assertEqual((board["held"], len(board["seats"])), ([], 5))
                shown = self.client.get(reverse("circle_page", args=[self.lo.organism_id, board["circle"].circle_uuid]))
                self.assertIn("Your Board has 0 of 5 trustees.", text(shown))
                self.assertIn("Offer a seat", text(shown))

    def test_yes_is_shown_at_birth_as_before(self):
        self.press(on_board="yes")
        self.assertIn(f"First seat {self.person.display_name}", text(self.client.get(self.birth)))
