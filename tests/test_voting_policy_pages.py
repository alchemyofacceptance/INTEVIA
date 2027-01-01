"""The draft of a Board's voting Policy in three steps, the advice beside a choice, and the check (direction 803)."""
import re

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_policy_advice
from src.intevia.services import voting_policy
from tests import cq_authority_support as boards, test_uc2_pages as uc2
from tests.test_uc1_office_page import signed_in

DRAFT = dict(clarity="on", clear="answers", days=7, abstain=False, total="all", carried="half")


class AdviceTests(SimpleTestCase):
    def test_the_start_page_allows_voting_without_clarity(self):
        """The introduction describes Discussion for a Board that can turn Clarity off too."""
        from uuid import uuid4
        from django.template.loader import render_to_string
        from django.test import RequestFactory
        from django.contrib.auth.models import AnonymousUser
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        page = render_to_string("core/voting_policy_start.html", {
            "organisation": {"organism_uuid": uuid4()}, "rules_url": "/", "steps": [],
        }, request=request)
        self.assertIn("If the Board uses Clarity", page)

    def test_replacing_a_percentage_drops_its_number_and_keeps_the_other_choice(self):
        """A saved percentage must not make a later named choice fail the draft validator."""
        from types import SimpleNamespace
        from core.voting_policy_pages import whole
        today = SimpleNamespace(values=DRAFT, clauses={})
        saved = dict(clear="percent", clear_percent=75, carried="percent", carried_percent=65)
        for rule, named, other in (("clear", "all", "carried"), ("carried", "half", "clear")):
            with self.subTest(rule=rule):
                values = whole(today, saved | {rule: named})
                self.assertNotIn(rule + "_percent", values)
                self.assertEqual(values[other + "_percent"], saved[other + "_percent"])

    def test_the_numbers_beside_a_choice_are_the_boards_own(self):
        """For Boards of 3, 4, 9 and 20 each number is worked out, and the week of five days is told of five days alone."""
        said = lambda rule, size, **change: " ".join((voting_policy_advice.beside(rule, DRAFT | change, size) or {"lines": []})["lines"])
        for size, half, thirds, few in ((3, "two", "two", None), (4, "three", "three", "two"), (9, "five", "six", "three"), (20, "11", "14", "six")):
            name = voting_policy_advice.number(size)
            with self.subTest(size=size):
                self.assertEqual(said("carried", size), f"With {name} trustees, {half} must vote for it.")
                self.assertEqual(said("carried", size, carried="two_thirds"), f"With {name} trustees, {thirds} must vote for it.")
                cast = said("total", size, total="cast")
                self.assertIn(f"{few} could decide for all {name}." if few else "INTEVIA does not recommend this. The choice is your Board’s.", cast)
        self.assertIn("all three must be clear", said("clear", 3, clear="percent", clear_percent=75))
        self.assertIn("seven must be clear", said("clear", 9, clear="percent", clear_percent=75))
        self.assertIn("on the Saturday", said("days", 9, days=5))
        self.assertNotIn("Monday", said("days", 9, days=4))
        self.assertEqual((said("days", 9), said("clarity", 9), said("clear", 9)), ("", "", ""))
        self.assertIn("One trustee who is silent", said("carried", 9, carried="everyone"))
        self.assertNotIn("silent", said("carried", 9, carried="everyone", total="cast"))


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=uc2.FIXTURE_HASHERS)
class DraftPagesTests(TransactionTestCase):
    def setUp(self):
        self.lo, scope, self.people, board = boards.ordinary(3, board=True)
        uc2.activate_trustees(scope, board, clarity=True)
        self.coordinator, self.trustee = signed_in(self.people[0]), signed_in(self.people[1])
        self.start, self.check = reverse("voting_policy", args=[self.lo.organism_id]), reverse("voting_policy_check", args=[self.lo.organism_id])

    def step(self, name):
        return reverse("voting_policy_step", args=[self.lo.organism_id, name])

    def send(self, name, **data):
        return self.coordinator.post(self.step(name), {"seen": self.coordinator.get(self.step(name)).context["seen"], **data})

    def test_three_steps_a_check_and_no_rule_is_changed(self):
        """A Coordinator goes through the steps, leaves and goes on, and the check names each changed rule and no other; nothing is sent, and nobody else gets in."""
        self.assertEqual(self.trustee.get(self.start).status_code, 404)
        self.assertContains(self.coordinator.get(self.start), "It comes into force only if the Board adopts it by vote.")
        self.assertRedirects(self.coordinator.get(self.check), self.start, status_code=303)
        self.assertRedirects(self.send("before", clarity="on", clear="answers"), self.step("vote"), status_code=303)
        self.assertContains(self.coordinator.get(reverse("organisation_home", args=[self.lo.organism_id])), "Continue the Board’s voting Policy")
        wrong = self.send("vote", days="40", abstain="no")
        self.assertContains(wrong, "Give a whole number of days, from 1 to 28.", status_code=400)
        look = self.coordinator.get(self.step("vote"), {"look": "1", "days": "5", "abstain": "no"})
        self.assertContains(look, "INTEVIA does not recommend 5 days.")
        self.assertEqual(voting_policy.draft(self.lo).policy_values.get("days"), None)
        self.assertRedirects(self.send("vote", days="5", abstain="no"), self.step("count"), status_code=303)
        self.assertRedirects(self.send("count", total="all", carried="half"), self.check, status_code=303)
        shown = self.coordinator.get(self.check)
        self.assertEqual([(row["rule"], row["words"]) for row in shown.context["changed"]], [("days", "5 days, instead of 7")])
        self.assertContains(shown, "One change in this draft")
        self.assertContains(shown, "Send to the Board</button>")
        self.assertContains(shown, "A vote lasts up to 5 days.")
        self.assertContains(self.coordinator.get(self.start), "Check your draft")
        self.assertFalse(models.VotingPolicyText.objects.exists())
        old = self.coordinator.post(self.step("vote"), {"seen": 1, "days": "9", "abstain": "no"})
        self.assertContains(old, "Somebody saved this draft after you opened it.", status_code=409)
        self.send("before", clarity="off")
        self.send("count", total="cast", carried="percent", carried_percent="60")
        self.assertEqual({row["rule"] for row in self.coordinator.get(self.check).context["changed"]}, {"clarity", "days", "total", "carried", "take_part"})

    def test_a_page_shows_only_sentences_of_the_one_text(self):
        """Each sentence beside a choice that states a rule of the Policy stands in the text that the database writes for the same choices."""
        for name, data in (("before", dict(clarity="on", clear="all")), ("before", dict(clarity="off")), ("vote", dict(days="3", abstain="yes")),
                           ("count", dict(total="part", carried="two_thirds"))):
            with self.subTest(data=data):
                page = self.coordinator.get(self.step(name), {"look": "1", **data})
                lines = [line for card in page.context["cards"] for line in card["lines"]]
                chosen = DRAFT | {key: int(value) if key == "days" else value == "yes" if key == "abstain" else value for key, value in data.items()}
                if chosen["clarity"] == "off":
                    chosen.pop("clear")
                self.assertTrue(lines)
                self.assertEqual(set(lines) - set(re.split(r"\n+", voting_policy.text(chosen))), set())

    def test_a_number_or_a_share_is_said_whole(self):
        """Where the constitution asks for a number or a share, whichever is greater, the draft says both, and how many trustees that is."""
        from tests.test_board_discussion_count import board_with_clause
        lo, _, people, _ = board_with_clause([("quorum", "The quorum is two trustees or the number nearest to two thirds of the total "
                                               "number of trustees, whichever is greater")], seats=9)
        shown = signed_in(people[0]).get(reverse("voting_policy_step", args=[lo.organism_id, "count"]))
        self.assertContains(shown, "At least 2 trustees, or two thirds of them, to the nearest whole person, whichever is greater. With 9 trustees that is 6")
        self.assertContains(shown, "Six trustees must take part.")
        self.assertContains(shown, "If four stay silent, five votes for are not enough.")

    def test_a_clause_that_gives_the_chair_a_casting_vote_is_not_cited_against_it(self):
        """The check cites a clause for "no casting vote" only where that clause says so."""
        from tests.test_board_discussion_count import MAJORITY, board_with_clause
        self.lo, _, people, _ = board_with_clause([("majority", MAJORITY)], seats=3)
        self.coordinator, self.check = signed_in(people[0]), reverse("voting_policy_check", args=[self.lo.organism_id])
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo)
        for position, (words, cited, said) in enumerate((
                ("The chair has no casting vote.", True, "The Chair has no casting vote."),
                ("If the votes are equal, the chair has a casting vote.", False,
                 "In Discussion nobody has a casting vote. Clause 9 of your constitution speaks of one."))):
            with self.subTest(words=words):
                copy.clauses.filter(number="9").delete()
                models.ConstitutionClause.objects.create(reading=copy, position=90 + position, number="9", heading="Casting vote", words=words, checked=True)
                for name, sent in (("before", dict(clarity="on", clear="answers")), ("vote", dict(days="7", abstain="no")),
                                   ("count", dict(total="all", carried="half"))):
                    self.assertEqual(self.send(name, **sent).status_code, 303)
                tie = self.coordinator.get(self.check).context["fixed"][-1]
                self.assertEqual((bool(tie["clause"]), tie["more"]), (cited, said))

    def test_the_start_names_a_constitution_only_where_there_is_one(self):
        from core import voting_rules
        from tests.test_law_acts import ordinary_birth
        self.assertNotEqual(voting_rules.constitution(self.lo), voting_rules.NO_CONSTITUTION)
        line = "Your constitution decides whether your Board may vote outside a meeting."
        own = "Your Board can adopt its own rules for its votes in Discussion."
        self.assertContains(self.coordinator.get(self.start), line)
        lo, founder = ordinary_birth(offering_choice="FREE", board_seats=3, board_minimum=None)
        self.assertEqual(voting_rules.constitution(lo), voting_rules.NO_CONSTITUTION)
        shown = signed_in(founder).get(reverse("voting_policy", args=[lo.organism_id]))
        self.assertContains(shown, own)
        self.assertNotContains(shown, line)
