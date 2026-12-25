"""The election rule agrees with its clause, or says that it does not (addition B to direction 196)."""
import json
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_offices, election_rule, models, voting_rules
from src.intevia.services import circle_commands as circles, discussion
from tests import cq_authority_support as board_support
from tests import test_election_rule_form as rule_form
from tests import test_voting_rule_checks as checks
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in

NINE = ("The trustees shall elect a Chair, who shall hold office for a term of one year. "
        "The Chair is elected by a simple majority of the votes cast.")
TERM = "Your clause 9 says one year. You have put three years."
SHARE = "Your clause 9 says more than half. You have put at least two thirds."


def a_chair_from_clause_nine():
    """Voting is on by checked rules; clause 9 gives a Chair one year and a simple majority, as the founder answered."""
    lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
    copy = models.ConstitutionImport.objects.get(living_organism=lo)
    clause = models.ConstitutionClause.objects.create(reading=copy, position=2, number="9", heading="Officers", words=NINE, checked=True)
    for key, found, quote in (("term", "one year", NINE.split(". ")[0]),
                              ("majority", "simple majority of the votes cast", NINE.split(". ")[1])):
        models.ConstitutionFact.objects.create(reading=copy, clause=clause, key=key, label=key, found=found, quote=quote, confirmed=True)
    board_offices.add_office(people[0].credential, lo.organism_id, uuid4(), "CHAIR", "9", "1")
    voting_rules.say(lo, people[0], "BOARD", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 3},
                     models.ConstitutionClause.objects.get(reading=copy, number="15"))
    checks.say_the_rest(lo, people[0], but=[("BOARD", "take_part")])
    fixture.switch_voting_on(signed_in(people[0]), lo)
    place = scope | {"circle_uuid": board.circle_uuid}
    circles.activate(**place, request_uuid=uuid4())
    board_support.appoint_board_coordinator(lo, board, people[0], people[1])
    discussion.ensure_board(**place, request_uuid=uuid4())
    return lo, people, board


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheRuleBesideItsClauseTests(TransactionTestCase):
    def test_both_forms_say_where_an_answer_differs_and_the_board_reads_the_same_sentence(self):
        """Alpha-9's case (198 part 2). Clause 9 says one year and a simple majority; three years and two thirds are
        entered. Both check pages show the clause's own words and each difference before anything can be sent; a
        press from a page that did not show them sends nothing; the Topic carries the same differences; and the
        counting clause is kept in the Bylaw main holds. An answer that is the clause's own is never called agreed."""
        lo, people, board = a_chair_from_clause_nine()
        founder, org = signed_in(people[0]), lo.organism_id
        shared = {**rule_form.ANSWERS, "different": "on", "different_clause": "9.2", "win": "2/3", "key": str(uuid4())}
        forms = (("election_rule", {**shared, "clause": "9", "office": "CHAIR"}), ("election_rules", {**shared, "offices": "CHAIR"}))
        for name, answers in forms:
            with self.subTest(form=name):
                address = reverse(name, args=[org])
                shown = founder.post(address, {**answers, "do": "check"})
                self.assertContains(shown, NINE)
                self.assertContains(shown, TERM)
                self.assertContains(shown, SHARE)
                self.assertContains(shown, "This is what we want the Board to vote on")
                self.assertNotContains(shown, "This is what your constitution already says")
                blind = founder.post(address, {**answers, "do": "vote"})
                self.assertContains(blind, election_rule.LOOK_AGAIN, status_code=409)
                same = founder.post(address, {**answers, "do": "check", "term_length": "1", "win": "MAJORITY"})
                self.assertEqual((same.status_code, same.context["differs"]), (200, []))
                self.assertContains(same, NINE)
                self.assertNotContains(same, "agree")
        self.assertFalse(models.LawParticulars.objects.filter(law_class="BYLAW").exists(), "Nothing may be sent unread.")
        address, answers = reverse("election_rules", args=[org]), forms[1][1]
        shown = founder.post(address, {**answers, "do": "check"})
        sent = founder.post(address, {**answers, "do": "vote", "shown": shown.context["shown"]})
        self.assertEqual(sent.status_code, 303)
        topic = founder.get(sent["Location"].split("#")[0])
        # The Topic speaks to the Board, so it says "This proposal says" (the answer to QUESTION-2, direction 206).
        for line in (TERM, SHARE):
            self.assertContains(topic, line.replace("You have put", "This proposal says"))
        recorded, = [json.loads(row["content"]) for row in discussion._rows(
            "SELECT v.content FROM public.core_lawparticulars p JOIN public.core_libraryresource r ON r.id=p.resource_id"
            " JOIN public.core_libraryresourceversion v ON v.id=r.current_version_id WHERE p.law_class='BYLAW'", [])]
        self.assertEqual(recorded["counting_clauses"], {"9": "9.2"})
        self.assertEqual(recorded["elections"]["9"]["term"], {"months": 36})

    def test_where_intevia_cannot_tell_it_says_nothing_and_shows_the_words(self):
        """The founder answered nothing about clause 9. The page shows its words and claims no difference; a
        clause number the copy does not hold is said not to be shown."""
        lo, people, board = a_chair_from_clause_nine()
        models.ConstitutionFact.objects.filter(clause__number="9").update(confirmed=None)
        page = signed_in(people[0]).post(reverse("election_rule", args=[lo.organism_id]), {
            **rule_form.ANSWERS, "clause": "9", "office": "CHAIR", "different": "on", "different_clause": "88", "win": "2/3", "do": "check"})
        self.assertContains(page, NINE)
        self.assertEqual(page.context["differs"], [])
        self.assertContains(page, "INTEVIA cannot show this clause from your organisation's copy.")
