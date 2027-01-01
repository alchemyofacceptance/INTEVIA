from django.test import TransactionTestCase, override_settings

from core import models, rules_in_force as reader, voting_rules
from src.intevia.services import cq
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class RulesInForce(TransactionTestCase):
    def test_effective_lines_follow_the_settings_not_a_newer_answer(self):
        """A later incompatible check cannot displace the counted quorum or claim its source."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        fixture.yes_to_every_suggestion(lo, people[0])
        fixture.switch_voting_on(signed_in(people[0]), lo)
        stored = cq.settings(**scope)
        self.assertTrue(stored["settings"]["enabled"])
        rows = {(r["body"], r["line"]): r for r in reader.read(lo)}
        quorum = rows["BOARD", "take_part"]
        self.assertEqual(quorum["value"]["quorum_value"], 4)
        self.assertEqual(quorum["clauses"][0]["number"], "15")
        self.assertEqual(quorum["by"], people[0].pk)
        self.assertTrue(quorum["at"])
        self.assertFalse(quorum["confirmed"])
        self.assertEqual(rows["BOARD", "base"]["value"]["threshold_base"], "ELIGIBLE")
        self.assertEqual(rows["MEMBERS", "base"]["value"]["threshold_base"], "VOTES_CAST")
        self.assertEqual(rows["BOARD", "tie"]["value"], {"tie": "NOT_QUALIFIED"})
        self.assertEqual(rows["BOARD", "outside"]["value"], "SILENT")
        self.assertEqual(rows["BOARD", "members"]["value"], "YES")
        self.assertEqual(rows["BOARD", "abstain"]["words"], "No")
        self.assertEqual(rows["BOARD", "participates"]["answer"], "SILENT")
        check = models.VotingRuleCheck.objects.get(pk=quorum["check"])
        voting_rules.say(lo, people[1], "BOARD", "take_part", dict(check.rule, quorum_value=5), check.clause)
        now = next(r for r in reader.read(lo) if r["body"] == "BOARD" and r["line"] == "take_part")
        self.assertEqual(now["value"], quorum["value"])
        self.assertEqual((now["source"], now["by"]), ("unknown", None))
        self.assertEqual(cq.settings(**scope), stored)

    def test_rounding_keeps_its_own_speaker(self):
        """The rounding choice belongs to its speaker even when someone else checked the compound quorum."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(
            "The quorum is two trustees or one third of the trustees, whichever is the greater")
        fact = models.ConstitutionFact.objects.get(reading__living_organism=lo, key="quorum")
        voting_rules._keep_answer(fact.pk, "rounding", "UP", people[1])
        fixture.yes_to_every_suggestion(lo, people[0])
        fixture.switch_voting_on(signed_in(people[0]), lo)
        lines = reader.read(lo)
        entry = next(r for r in lines if r["body"] == "BOARD" and r["line"] == "take_part")
        self.assertEqual(entry["value"]["quorum_share_rounding"], "UP")
        self.assertEqual(entry["by"], people[0].pk)
        self.assertEqual(entry["choices"][0]["by"], people[1].pk)
        self.assertTrue(entry["choices"][0]["at"])
        self.assertIn(people[1].pk, reader.speakers(lines))
