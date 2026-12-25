"""The election rule form: what a trustee reads on the check page, and the wording that would be adopted."""
from django.test import SimpleTestCase

from core import election_rule

TREASURER = {"code": "TREASURER", "label": "Treasurer", "body": "GOVERNANCE", "who": "The Board",
             "nomination": election_rule.NOMINATION["C"], "cited": "Treasurer"}
ANSWERS = {"clause": "12.3", "office": "TREASURER", "win": "MAJORITY", "base": "VOTES_CAST", "abstention": "yes",
           "quorum": "MAJORITY", "quorum_value": "", "term_length": "3", "term_unit": "years", "notice_days": "14",
           "vacancy": "BY_ELECTION"}


def cleaned(**changes):
    form = election_rule.ElectionRuleForm(ANSWERS | changes, known=[TREASURER])
    if not form.is_valid():
        raise AssertionError(form.errors.as_text())
    return form.cleaned_data


class ElectionRuleFormTests(SimpleTestCase):
    def test_the_check_page_reads_the_term_and_the_notice_back_in_words(self):
        """TAR-1: direction 107 box 2. Three years and 14 days are read back as a trustee would say them."""
        lines = election_rule.words(cleaned(), TREASURER)
        self.assertIn("A term lasts 3 years, from the day the result is declared.", lines)
        self.assertIn("An election needs 14 days of notice. Voting opens that long after the election is called.", lines)
        self.assertIn("The Board elects the Treasurer.", lines)

    def test_the_rule_is_filed_under_the_name_the_office_already_cites(self):
        """TAR-1: 0184 E4. The wording carries a 36 month term and the notice under the office's own citation."""
        wording = election_rule.bylaw(cleaned(), TREASURER | {"cited": "Officers"})
        self.assertEqual(wording["elections"]["Officers"]["term"], {"months": 36})
        self.assertEqual(wording["elections"]["Officers"]["notice_days"], 14)
        self.assertNotIn("nomination", wording["elections"]["Officers"])

    def test_a_quorum_the_engine_cannot_hold_is_refused_in_plain_words(self):
        """TAR-1: 0074 cq_check_values. Two people is below the engine's floor of three."""
        form = election_rule.ElectionRuleForm(ANSWERS | {"quorum": "ABSOLUTE", "quorum_value": "2", "different": "on",
                                                         "different_clause": "12.3"}, known=[TREASURER])
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["quorum_value"], ["Give a number of people, 3 or more."])

    def test_an_unticked_form_says_nothing_about_counting_so_the_organisations_rules_are_followed(self):
        """Direction 141 box 3: with the box unticked the Bylaw carries no counting, whatever answers came with it."""
        data = cleaned(win="2/3", quorum="ABSOLUTE", quorum_value="9")
        self.assertNotIn("counting", election_rule.bylaw(data, TREASURER)["elections"]["Treasurer"])
        self.assertIn(election_rule.FOLLOWS, election_rule.words(data, TREASURER))

    def test_a_different_count_needs_its_clause_and_is_then_recorded_and_read_back(self):
        """Direction 141 box 3: "something different" is refused without its clause, and with it is filed and said."""
        ticked = ANSWERS | {"different": "on", "win": "2/3"}
        refused = election_rule.ElectionRuleForm(ticked, known=[TREASURER])
        self.assertFalse(refused.is_valid())
        self.assertEqual(refused.errors["different_clause"], [election_rule.NEEDS_CLAUSE])
        data = cleaned(different="on", different_clause="12.4", win="2/3")
        self.assertEqual(election_rule.bylaw(data, TREASURER)["elections"]["Treasurer"]["counting"]["numerator"], 2)
        self.assertIn("Clause 12.4 gives this office its own way of counting.", election_rule.words(data, TREASURER))
        # The clause is kept in what the Board adopts, beside the rule: main refuses an unknown key inside it (0184).
        self.assertEqual(election_rule.bylaw(data, TREASURER)["counting_clauses"], {"Treasurer": "12.4"})
        self.assertNotIn("counting_clauses", election_rule.bylaw(cleaned(), TREASURER))

    def test_a_starting_value_says_which_clause_it_came_from(self):
        """TAR-1: direction 106. A value the reader filled in names its clause and asks the person to check it."""
        form = election_rule.ElectionRuleForm(initial={"notice_days": "21"}, known=[TREASURER],
                                              sources={"notice_days": "14.2"})
        self.assertIn("INTEVIA read this from clause 14.2.", form.fields["notice_days"].help_text)
        self.assertIn('value="21"', str(form["notice_days"]))
