"""INTEVIA reads, the founder says (direction 196 with addition A): what stops a landing, each proved once."""
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from src.intevia.services import cq
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in

USUAL_CARRIED = voting_rules.usual_rule("carried")
USUAL_TAKE_PART = voting_rules.usual_rule("take_part")


def say_the_rest(lo, person, but=()):
    """Every line INTEVIA found nothing for, said right as its usual rule, as the page asks it."""
    for body, line in voting_rules.REQUIRED:
        if (body, line) not in but:
            voting_rules.say(lo, person, body, line, voting_rules.usual_rule(line))


@override_settings(ALLOWED_HOSTS=["testserver"])
class OnlyWhatAPersonSaid(TransactionTestCase):
    def test_the_preview_shows_the_rule_that_the_switch_then_uses(self):
        """Finding 127. A member reads the checked quorum and its clause before voting is switched on, and the same after."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        clause = models.ConstitutionClause.objects.get(reading__living_organism=lo, number="15")
        voting_rules.say(lo, people[0], "BOARD", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 5}, clause)
        say_the_rest(lo, people[0], but=[("BOARD", "take_part")])

        def line():
            page = signed_in(people[1]).get(reverse("voting_rules", args=[lo.organism_id]))
            shown = page.context["bodies"][0]["lines"][0]
            return shown["words"], shown["clause"]
        before = line()
        fixture.switch_voting_on(signed_in(people[0]), lo)
        self.assertEqual(voting_rules.main_counts_by(cq.settings(**scope)["settings"], "BOARD", board.circle_uuid)["quorum_value"], 5)
        self.assertEqual((before, line()), (("At least 5 people", "15"),) * 2)

    def test_no_ballot_is_counted_by_a_rule_that_no_person_said_is_right(self):
        """INTEVIA reads "four trustees" in clause 15. Until a person says a rule is right, voting cannot be
        switched on and main is sent nothing. Then main holds what the person said, which is not what was read."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        clause = models.ConstitutionClause.objects.get(reading__living_organism=lo, number="15")
        read = voting_rules.suggested(lo)[("BOARD", "take_part")]
        page = signed_in(people[1]).get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertNotContains(page, "Your constitution does not say", msg_prefix="Nobody has checked that yet.")
        self.assertEqual((read["rule"], [one.pk for one in read["clauses"]]),
                         ({"quorum_form": "ABSOLUTE", "quorum_value": 4}, [clause.pk]), "The fixture's clause must be read.")
        before = cq.settings(**scope)
        self.assertEqual(voting_rules.changes(scope["credential"], lo, board.circle_uuid, before["settings"]), {},
                         "A rule that was only read must never be sent.")
        pressed = fixture.switch_voting_on(signed_in(people[0]), lo)
        self.assertContains(pressed, "Still to be checked: Your Board, how many must take part")
        held = cq.settings(**scope)["settings"]
        self.assertEqual((held["enabled"], held.get("provisions", [])), (False, []))
        # The trustees later decided on five, as clause 15 lets them. The person says so, beside the clause.
        voting_rules.say(lo, people[0], "BOARD", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 5}, clause)
        say_the_rest(lo, people[0], but=[("BOARD", "take_part")])
        fixture.switch_voting_on(signed_in(people[0]), lo)
        held = cq.settings(**scope)["settings"]
        self.assertTrue(held["enabled"])
        self.assertEqual([(law["provision"], law["body"], law["setting"], law["value"]) for law in held["provisions"]],
                         [("15", str(board.circle_uuid), "CQPT",
                           {"quorum_form": "ABSOLUTE", "quorum_value": 5, "waive_minimum": False})])
        check = voting_rules.checked(lo)[("BOARD", "take_part")]
        self.assertEqual((check.checked_by_id, check.clause_words, check.clause_number, bool(check.checked_at)),
                         (people[0].pk, fixture.QUORUM + ".", "15", True), "Who, when, and the clause's exact words are kept.")

    def test_a_check_falls_away_when_its_clauses_words_change(self):
        """A person said the rule beside the clause as it read then. When the clause reads differently, that
        check no longer stands: the line is asked again, nothing of it is sent, and voting cannot be switched on."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        clause = models.ConstitutionClause.objects.get(reading__living_organism=lo, number="15")
        voting_rules.say(lo, people[0], "BOARD", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 4}, clause)
        say_the_rest(lo, people[0], but=[("BOARD", "take_part")])
        self.assertEqual(voting_rules.to_check(lo), [])
        sent = voting_rules.changes(scope["credential"], lo, board.circle_uuid, cq.settings(**scope)["settings"])
        self.assertEqual([law["value"]["quorum_value"] for law in sent["provisions"]], [4])
        clause.words = "The quorum is four trustees, or five where a trustee is to be removed."
        clause.save(update_fields=["words"])
        self.assertNotIn(("BOARD", "take_part"), voting_rules.checked(lo))
        self.assertEqual(voting_rules.to_check(lo), [("BOARD", "take_part")])
        self.assertEqual(voting_rules.changes(scope["credential"], lo, board.circle_uuid, cq.settings(**scope)["settings"]), {})
        pressed = fixture.switch_voting_on(signed_in(people[0]), lo)
        self.assertContains(pressed, "Still to be checked: Your Board, how many must take part")
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"])

    def test_alpha_9s_six_clauses_are_each_asked_and_none_is_followed_unchecked(self):
        """Commission 194's six clauses. For each, INTEVIA either asks with nothing chosen or suggests; in no
        case is anything sent before a person says the rule, and a share is never given a base nobody read."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        clause = models.ConstitutionClause.objects.get(reading__living_organism=lo, number="15")
        quorum = models.ConstitutionFact.objects.get(clause=clause, key="quorum")
        majority = models.ConstitutionFact.objects.create(reading=clause.reading, clause=clause, key="majority",
                                                          label="Majorities", found="", quote="", confirmed=True)
        asked = voting_rules.ASK_SEVERAL
        cases = [
            ("sentence order", "Decisions at a meeting require a simple majority. Decisions in writing require a "
             "two-thirds majority of all the trustees.", None, "a simple majority", "carried", asked),
            ("who counts", "Decisions require a two-thirds majority of all trustees.", None,
             "a two-thirds majority", "carried", None),
            ("whose vote", "The quorum is 75% of the members. Decisions require a two-thirds majority of all the members.",
             "The quorum is 75% of the members", "a two-thirds majority of all the members", "carried", asked),
            ("missing condition", "Decisions require a two-thirds majority; it is counted from all the trustees.", None,
             "a two-thirds majority", "carried", asked),
            ("larger quorum", "The quorum is two trustees or such larger number as the trustees may decide from time to "
             "time. The trustees have decided that the quorum is four trustees.",
             "The quorum is two trustees or such larger number as the trustees may decide from time to time", None,
             "take_part", asked),
            ("minimum", "The quorum is 60% of the trustees rounded up.", "The quorum is 60% of the trustees rounded up",
             None, "take_part", None),
        ]
        for name, words, quorum_found, majority_found, line, ask in cases:
            with self.subTest(clause=name):
                models.ConstitutionClause.objects.filter(pk=clause.pk).update(words=words)
                for fact, found in ((quorum, quorum_found), (majority, majority_found)):
                    # A fact with no words is one the reader did not find: it is not among the answered facts.
                    models.ConstitutionFact.objects.filter(pk=fact.pk).update(
                        found=found or "", quote=words if found else "", confirmed=True if found else None)
                made = voting_rules.suggested(lo)[("BOARD", line)]
                self.assertEqual([one.pk for one in made["clauses"]], [clause.pk], "The whole clause is put beside the rule.")
                if ask:
                    self.assertEqual((made["rule"], made["ask"]), (None, ask), "Asked, with nothing chosen for the person.")
                if line == "carried" and made["rule"]:
                    self.assertEqual(made["rule"]["threshold_base"], "ELIGIBLE",
                                     "A share of all the trustees is never suggested as a share of the votes cast.")
                self.assertEqual(voting_rules.to_check(lo), list(voting_rules.REQUIRED))
                self.assertEqual(voting_rules.changes(scope["credential"], lo, board.circle_uuid,
                                                      cq.settings(**scope)["settings"]), {})


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheCheckPage(TransactionTestCase):
    def test_the_example_on_the_page_is_what_mains_own_counting_does_to_a_ballot(self):
        """The page says "With your 5 trustees, 4 must agree". Main's own counting of a ballot of five carries
        with that many in favour and does not with one fewer; and the same for how many must take part, where
        three trustees in office need two replies, while members still need three."""
        from django.db import connection
        import json
        import re

        def main_counts(rules, size, yes, no):
            with connection.cursor() as cursor:
                cursor.execute("SELECT public.cq_count_decision(%s::jsonb,%s,%s,%s,0)->>'kind'", [json.dumps(rules), size, yes, no])
                return cursor.fetchone()[0]

        for rule, size in (({"threshold": "FRACTION", "numerator": 2, "denominator": 3, "threshold_base": "ELIGIBLE"}, 5),
                           ({"threshold": "FRACTION", "numerator": 1, "denominator": 1, "threshold_base": "ELIGIBLE"}, 5),
                           ({"threshold": "FRACTION", "numerator": 60, "denominator": 100, "threshold_base": "VOTES_CAST"}, 7),
                           ({"threshold": "MAJORITY", "numerator": None, "denominator": None, "threshold_base": "VOTES_CAST"}, 4)):
            with self.subTest(rule=rule, size=size):
                said = voting_rules.example("carried", voting_rules.rule_of("carried", rule), size)
                agree = int(re.search(r"(\d+) must agree", said)[1])
                ballot = dict(voting_rules.USUAL_VALUES, **rule)
                self.assertEqual(main_counts(ballot, size, agree, size - agree), "QUALIFIED", said)
                self.assertNotEqual(main_counts(ballot, size, agree - 1, size - agree + 1), "QUALIFIED", said)
        self.assertEqual(voting_rules.example("carried", voting_rules.rule_of("carried", {
            "threshold": "FRACTION", "numerator": 2, "denominator": 3, "threshold_base": "ELIGIBLE"}), 5),
            "With your 5 trustees, 4 must agree.")
        # The Charity Commission's model quorum, a number or a share: said whole, and its example is main's.
        model = voting_rules.rule_of("take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 2, "quorum_share_numerator": 1,
                                                   "quorum_share_denominator": 3, "quorum_share_rounding": "NEAREST"})
        self.assertEqual(voting_rules.rule_words("take_part", model, "trustees"),
                         "At least 2 trustees, or one third of them, to the nearest whole person, whichever is greater.")
        self.assertEqual(voting_rules.example("take_part", model, 9), "With your 9 trustees, 3 must take part.")
        # Sixty per cent of three trustees is two. Members still need three replies.
        sixty = voting_rules.rule_of("take_part", {"quorum_form": "PERCENT", "quorum_value": 60})
        said = voting_rules.example("take_part", sixty, 3)
        self.assertEqual(said, "With your 3 trustees, 2 must take part.")
        self.assertEqual(voting_rules.example("take_part", sixty, 3, "members"),
                         "With your 3 members, 3 must take part. Your rule alone gives 2. INTEVIA asks for at least "
                         "three people to take part, so it uses 3.")
        sent = dict(voting_rules.USUAL_VALUES, **dict(voting_rules.provisions_of("take_part", sixty))["CQPT"])
        board = dict(sent, waive_minimum=True, total="SEATED_AT_CLOSE")
        self.assertEqual(main_counts(board, 3, 1, 0), "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION")
        self.assertEqual(main_counts(board, 3, 2, 0), "QUALIFIED")
        self.assertEqual(main_counts(sent, 3, 2, 0), "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION")
        self.assertEqual(main_counts(sent, 3, 3, 0), "QUALIFIED")

    def test_a_person_checks_each_rule_beside_its_clause_and_main_takes_everyone(self):
        """The founder opens the page. Each rule stands beside its whole clause. "Yes" keeps INTEVIA's
        suggestion under their name; where INTEVIA found nothing they choose, here "Everyone", beside the clause;
        "something else" makes voting wait. With every line checked, voting switches on and main holds each rule."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        clause = models.ConstitutionClause.objects.get(reading__living_organism=lo, number="15")
        founder, address = signed_in(people[0]), reverse("voting_rules_check", args=[lo.organism_id])
        self.assertEqual(signed_in(people[1]).get(address).status_code, 404, "Only the founder or the Organisation Coordinator.")
        from unittest import mock
        with mock.patch("core.voting_rules_page._seats", return_value=5):  # The Board's size as the founder gave it.
            opened = founder.get(address)
        self.assertContains(opened, fixture.QUORUM + ".")
        self.assertContains(opened, "At least 4 people.")
        self.assertContains(opened, "With your 5 trustees, 4 must take part.")
        self.assertContains(opened, "INTEVIA found nothing in your constitution about this.")
        self.assertNotContains(opened, "INTEVIA read these rules from your constitution.")
        self.assertContains(opened, "I choose this rule for Discussion")
        self.assertContains(opened, "0 of 4 rules checked")
        # "Change it" is a button beside "Yes" that opens the same choices on the same page, with no script.
        self.assertContains(opened, '<a class="button secondary" href="?change=BOARD.take_part#board-take-part">Change it</a>', html=True)
        self.assertNotContains(opened, 'name="tp"')
        self.assertContains(founder.get(address + "?change=BOARD.take_part"), 'name="tp"')
        shown = {card["id"]: card for card in opened.context["cards"]}
        stale = founder.post(address, {"line": "BOARD.take_part", "mark": "0" * 24, "say": "yes"})
        self.assertEqual((stale.status_code, models.VotingRuleCheck.objects.count()), (409, 0))
        founder.post(address, {"line": "BOARD.take_part", "mark": shown["BOARD.take_part"]["mark"], "say": "yes"})
        check = voting_rules.checked(lo)[("BOARD", "take_part")]
        self.assertEqual((check.rule, check.checked_by_id, check.clause_id),
                         ({"quorum_form": "ABSOLUTE", "quorum_value": 4}, people[0].pk, clause.pk))
        # INTEVIA found nothing about a majority. A rule other than its usual one needs its clause.
        other = founder.post(address, {"line": "BOARD.carried", "mark": shown["BOARD.carried"]["mark"], "say": "change",
                                       "agree": "OTHER", "base": "ELIGIBLE"})
        self.assertEqual(other.status_code, 302)
        self.assertEqual(voting_rules.waiting(lo), [("BOARD", "carried")])
        self.assertContains(founder.get(address), "INTEVIA does not hold this rule yet. Voting waits for this line.")
        # An old page does not replace what was said since (direction 209), so the page is read again.
        shown = {card["id"]: card for card in founder.get(address).context["cards"]}
        for line in ("BOARD.carried", "MEMBERS.take_part", "MEMBERS.carried"):
            founder.post(address, {"line": line, "mark": shown[line]["mark"], "say": "yes"})
        self.assertContains(founder.get(address), "4 of 4 rules checked")
        # "Decisions in writing are agreed by all the trustees": said beside clause 15, as Everyone of all of them.
        voting_rules.say(lo, people[0], "BOARD", "carried", voting_rules.rule_of("carried", {
            "threshold": "FRACTION", "numerator": 1, "denominator": 1, "threshold_base": "ELIGIBLE"}), clause)
        fixture.switch_voting_on(founder, lo)
        held = cq.settings(**scope)["settings"]
        self.assertTrue(held["enabled"], "Main must take Everyone, counted from all who may vote.")
        self.assertEqual(sorted((law["setting"], str(sorted(law["value"].items(), key=str))) for law in held["provisions"]), sorted([
            ("BASE", str(sorted({"threshold_base": "ELIGIBLE"}.items(), key=str))),
            ("CQT", str(sorted({"threshold": "FRACTION", "numerator": 1, "denominator": 1}.items(), key=str))),
            ("CQPT", str(sorted({"quorum_form": "ABSOLUTE", "quorum_value": 4, "waive_minimum": False}.items(), key=str)))]))
        self.assertEqual(founder.get(address).context.get("closed"), "Voting is on. Once there is a Board, a change to these "
                                                                    "rules is decided by its vote.")
