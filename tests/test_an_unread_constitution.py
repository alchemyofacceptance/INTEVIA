"""No page says that a constitution is silent unless an approved copy of it was read (direction 301). Every document is made up."""
import re
from html import unescape

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models, voting_rules as rules, voting_rules_page
from core.founding import constitution_import as pages
from src.intevia.services import cq
from tests import test_constitution_import_shut as shut
from tests import test_voting_rules_with_database as board_tests
from tests.test_constitution_answers_hold import MEETINGS, file
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import switch_voting_on, yes_to_every_suggestion

SAYS_NOTHING = "Your constitution does not say"
NO_RULE = "Your constitution gives no voting rule"


def text(answer):
    page = re.search(r"<main.*</main>", answer.content.decode(), flags=re.S)[0]
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", page)))


class OneLineTests(SimpleTestCase):
    def test_only_a_line_that_was_read_is_said_to_be_silent(self):
        """The four rules, with no clause for any. Only the one that an approved copy was read for says that the constitution does not say."""
        settings = dict(rules.USUAL_VALUES, provisions=[])
        found = lambda **more: [line["source"] for line in voting_rules_page.body_lines(settings, ("ALL_BOARDS", "LO"), {}, **more)][:4]
        usual = "INTEVIA's usual rule."
        self.assertEqual(found(), [usual] * 4)
        self.assertEqual(found(silent={"carried"}), [usual, usual + " Your constitution does not say.", usual, usual])
        self.assertEqual(found(unread=True), [usual + " It was not read from your constitution."] * 4)


@override_settings(ALLOWED_HOSTS=["testserver"])
class AFoundersPagesTests(TransactionTestCase):
    born, germinated = shut.TheLockTests.born, shut.TheLockTests.germinated

    def votes(self):
        return self.client.get(reverse("voting_rules", args=[self.lo.organism_id]))

    def hand(self):
        return self.client.get(reverse("voting_rules_by_hand", args=[self.lo.organism_id]))

    def board_page(self):
        board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        return self.client.get(reverse("circle_page", args=[self.lo.organism_id, board.circle_uuid]))

    def without_a_constitution(self):
        page = self.at("founding-germinate")
        self.client.post(page, {"command": self.client.get(page).context["command"], "act": "germinate", "constitution": "no", "votes": "no"})

    def recorded(self, **more):
        if more.get("switch_on"):
            board_tests.outside_answer(self.lo, self.person)
        page = self.hand()
        sent = {"key": page.context["key"], "seen": page.context["seen"], "take_part": "ABSOLUTE", "take_part_value": "4",
                "carried": "MAJORITY", "base": "VOTES_CAST", "abstain": "no", **more}
        return self.client.post(reverse("voting_rules_by_hand", args=[self.lo.organism_id]), sent, follow=True)

    def test_yes_we_have_one_and_nobody_has_read_it(self):
        """An unread copy is never called silent, even when no minimum applies to the Board."""
        with shut.SHUT:
            self.germinated()
            self.born()
            for page in (self.votes(), self.hand()):
                shown = text(page)
                for said in (rules.NOT_READ, rules.THEY_ARE_USUAL, rules.BY_HAND_FIRST):
                    self.assertIn(said, shown)
                self.assertNotIn(SAYS_NOTHING, shown)
            overview = self.votes()
            board, members = overview.context["bodies"]
            self.assertEqual(board["lines"][0]["label"], "What counts as carried")
            self.assertEqual(board["lines"][1]["words"], "All trustees in office when the vote closes")
            self.assertEqual(members["lines"][2]["words"], "The votes cast")
            self.assertEqual(text(overview).count("It was not read from your constitution."), 7)
            # The rules by hand are recorded with voting off: the page no longer calls them all usual, and still says it was not read.
            shown = text(self.recorded())
            self.assertIn(rules.NOT_READ, shown)
            self.assertIn(rules.SOME_ARE_OWN, shown)
            self.assertNotIn(rules.THEY_ARE_USUAL, shown)
            # INTEVIA warns and never refuses: voting goes on.
            shown = text(self.recorded(take_part_value="3", switch_on="on"))
            self.assertIn("Voting is on.", shown)
            self.assertIn(rules.NOT_READ + " " + rules.SOME_ARE_OWN + " " + rules.BY_VOTE_NOW, shown)

    def test_a_kept_copy_is_said_to_be_kept(self):
        """O2's owed 1, 2 and 4: the page for rules by hand, the sentence after Birth, and step 2 as it opens."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        with shut.SHUT:
            opened = text(self.client.get(self.at("founding-germinate")))
            self.assertEqual(opened.count(pages.KEPT_SHUT), 1)
            page = self.client.get(self.at("founding-germinate"))
            asked = self.client.post(self.at("founding-germinate"), {"command": page.context["command"], "act": "answer", "constitution": "yes"})
            self.assertEqual(text(asked).count(pages.KEPT_SHUT), 1)
            self.assertIn(pages.SHUT, text(self.client.get(self.at("founding-constitution-list"), follow=True)))
            self.germinated()
            self.assertIn("You can go on with Birthing without it.", text(self.client.get(self.at("founding-constitution-list"), follow=True)))
            self.born()
            for press in (self.client.get, self.client.post):
                shown = text(press(self.at("founding-constitution-list"), follow=True))
                self.assertIn(pages.SHUT_BORN, shown)
                self.assertNotIn("You can go on with Birthing", shown)
            shown = text(self.hand())
            self.assertIn("Your copy is kept, and it is not approved yet.", shown)
            self.assertIn(rules.NOT_APPROVED, shown)
            self.assertNotIn("no copy of yours", shown)
            self.assertIn(rules.NOT_APPROVED, text(self.votes()))

    def test_no_we_have_none(self):
        """O2's owed 3. Birth, the votes page and the page by hand: none speaks of a constitution of theirs, or of what they confirmed."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        with shut.SHUT:
            self.without_a_constitution()
            birth = text(self.client.get(self.at("founding-birth")))
            self.assertIn(pages.USUAL_RULES, birth)
            self.assertNotIn("in what you confirmed", birth)
            self.born()
            for page in (self.votes(), self.hand()):
                self.assertEqual(page.status_code, 200)
                self.assertNotIn("your constitution", text(page).lower())
            self.assertIn("Enter your organisation's own rules", text(self.hand()))
            self.assertNotIn("your constitution", text(self.recorded(switch_on="on")).lower())

    def test_with_the_import_open_birth_says_the_same(self):
        """A machine where the import is open, and a founder who gave no file: Birth said that nothing was found in what was confirmed."""
        self.germinated()
        birth = text(self.client.get(self.at("founding-birth")))
        self.assertIn(pages.BY_HAND, birth)
        self.assertNotIn("in what you confirmed", birth)


for _name in ("setUp", "at", "send", "clause", "save", "check_all", "approve"):
    setattr(AFoundersPagesTests, _name, getattr(shut.TheLockTests, _name))


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheBoardsPageTests(TransactionTestCase):
    def pages(self, *, approved, article=True):
        lo, scope, people, board = board_tests.board_with_a_confirmed_constitution() if article else self.bare()
        if not approved:
            models.ConstitutionImport.objects.filter(living_organism=lo).update(approved_at=None, approved_by=None)
        client = signed_in(people[0])
        return lo, scope, people, client, client.get(reverse("circle_page", args=[lo.organism_id, board.circle_uuid]))

    def bare(self):
        from tests import test_law_acts as law
        from tests.test_voting_rules_with_database import board_support
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, board_minimum=None)
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        people = [founder] + [board_support.seat_trustee(lo, founder, board, number) for number in (1, 2)]
        return lo, {"credential": founder.credential, "organism_uuid": lo.organism_id}, people, board

    def test_it_is_said_before_the_press_and_after_it(self):
        """O2's third run: a constitution whose quorum is four, no approved copy, and the switch. It is not locked."""
        lo, scope, people, client, page = self.pages(approved=False)
        with shut.SHUT:
            shown = text(page)
            warned = " ".join([rules.NOT_APPROVED, rules.THEY_ARE_USUAL, rules.BY_HAND_FIRST])
            self.assertIn(warned, shown)
            self.assertLess(shown.index(warned), shown.index("Switch voting on"))
            after = text(switch_voting_on(client, lo, page))
            self.assertIn("Voting is on.", after)
            for said in (rules.NOT_APPROVED, rules.THEY_ARE_USUAL, rules.BY_VOTE_NOW):
                self.assertIn(said, after)
            self.assertNotIn(NO_RULE, after)
            self.assertTrue(cq.settings(**scope)["settings"]["enabled"])
            shown = text(client.get(reverse("voting_rules", args=[lo.organism_id])))
            self.assertIn(rules.BY_VOTE_NOW, shown)
            self.assertNotIn(SAYS_NOTHING, shown)

    def test_a_trustee_is_told_who_enters_the_rules(self):
        """A member cannot enter rules by hand, so the page names who does and offers no button."""
        lo, scope, people, client, page = self.pages(approved=False)
        shown = signed_in(people[1]).get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertIn(rules.COORDINATOR_FIRST, text(shown))
        self.assertNotIn("Record the rules by hand", text(shown))

    def test_an_approved_copy_is_silent_only_where_it_was_checked(self):
        """The Board's quorum is clause 15's. The other three lines were checked and have no clause. Abstaining was never asked about."""
        lo, scope, people, client, page = self.pages(approved=True)
        where = reverse("voting_rules", args=[lo.organism_id])
        self.assertNotIn(SAYS_NOTHING, text(client.get(where)), "Nothing is checked yet.")
        yes_to_every_suggestion(lo, people[0])
        shown = client.get(where)
        self.assertEqual([[line["source"].endswith(SAYS_NOTHING + ".") for line in body["lines"]] for body in shown.context["bodies"]],
                         [[False, True, True, False, False], [True, True, True, False, False]])
        self.assertNotIn(rules.NOT_READ, text(shown))
        self.assertIn(board_seats.RULES_RECORDED, text(switch_voting_on(client, lo)))

    def test_nothing_known_of_a_constitution_and_none_is_spoken_of(self):
        """No answer, no copy and no Article: the switch says which rules apply, and speaks of no constitution."""
        lo, scope, people, client, page = self.pages(approved=False, article=False)
        self.assertEqual(rules.constitution(lo), rules.NO_CONSTITUTION)
        self.assertNotIn(rules.NOT_READ, text(page))
        after = text(switch_voting_on(client, lo, page))
        self.assertIn("Voting is on.", after)
        self.assertIn(board_seats.RULES_USUAL_ALONE, after)
        self.assertNotIn(NO_RULE, after)
        self.assertNotIn("your constitution", text(client.get(reverse("voting_rules", args=[lo.organism_id]))).lower())
