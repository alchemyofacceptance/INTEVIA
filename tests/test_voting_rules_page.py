"""How your organisation votes, the page: each rule with its clause, and the path to it. No database."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase

from core import voting_rules, voting_rules_page as page

BOARD = str(uuid4())
PLAIN = dict(voting_rules.USUAL_VALUES, enabled=True, provisions=[])


def cited(setting, value, clause, body=BOARD):
    return {"binding": "b", "version": 1, "provision": clause, "body": body, "decision": "ALL_DECISIONS", "stage": "VOTE",
            "denominator": "Those who may vote", "setting": setting, "value": value}


class HowYourOrganisationVotesPageTests(SimpleTestCase):
    def test_a_rule_from_a_clause_names_the_clause_and_says_the_constitution_sets_it(self):
        """The Board's quorum from clause 15.3 shows "At least 4 people", its clause, and "Change the clause first"."""
        settings = dict(PLAIN, provisions=[cited("CQPT", {"quorum_form": "ABSOLUTE", "quorum_value": 4, "waive_minimum": False}, "15.3")])
        first, second = page.body_lines(settings, ("ALL_BOARDS", BOARD), {"b": "/law/"}, silent={"carried"})[:2]
        self.assertEqual((first["words"], first["clause"], first["url"], first["locked"]),
                         ("At least 4 people", "15.3", "/law/", "Your constitution sets this. Change the clause first."))
        self.assertEqual((second["words"], second["source"]),
                         ("More than half", "INTEVIA's usual rule. Your constitution does not say."))

    def test_the_boards_clause_is_not_shown_as_the_members_rule(self):
        """A quorum cited for the Board leaves the members' line on INTEVIA's usual rule."""
        settings = dict(PLAIN, provisions=[cited("CQPT", {"quorum_form": "ABSOLUTE", "quorum_value": 4, "waive_minimum": False}, "15.3")])
        members = page.body_lines(settings, ("LO",), {})[0]
        self.assertEqual((members["words"], members["clause"]), ("More than half of those who may vote", None))

    def test_the_path_is_newest_first_and_says_what_each_version_changed(self):
        """Version 1 read the constitution's clause; version 2, by the Board's vote, changed what counts as carried."""
        at = datetime(2026, 12, 20, 16, 2, tzinfo=timezone.utc)
        one = dict(PLAIN, provisions=[cited("CQPT", {"quorum_form": "ABSOLUTE", "quorum_value": 4, "waive_minimum": False}, "15.3")])
        two = dict(one, threshold="FRACTION", numerator=2, denominator=3)
        steps = page.path([
            {"facts": {"settings": one, "previous": dict(PLAIN, enabled=False)}, "authority_source": {"kind": "OFFICE"},
             "effective_at": at, "actor_id": 7},
            {"facts": {"settings": two, "previous": one}, "authority_source": {"kind": "CQ_RESULT"}, "effective_at": at}],
            {7: "Amara Cole"})
        self.assertEqual([(step["title"], step["line"], step["clauses"]) for step in steps], [
            ("Version 2 · What counts as carried: At least two thirds", "By the Board's vote", ""),
            ("Version 1 · Voting switched on", "Amara Cole", "Clause 15.3.")])


class RecordedByHandTests(SimpleTestCase):
    def test_equal_choices_travel_with_a_change_and_switch_on(self):
        """Keep explicit votes cast and No beside the new minimum and share, even though both equal the stored values."""
        form = page.ByHandForm({"take_part": "ABSOLUTE", "take_part_value": "4", "carried": "2/3", "base": "VOTES_CAST",
                                "abstain": "no", "switch_on": "on"})
        self.assertTrue(form.is_valid(), form.errors.as_text())
        self.assertEqual(page.by_hand_changes(form.cleaned_data, dict(PLAIN, enabled=False)), {
            "quorum_form": "ABSOLUTE", "quorum_value": 4, "threshold": "FRACTION", "numerator": 2, "denominator": 3,
            "threshold_base": "VOTES_CAST", "abstention": False, "enabled": True})

    def test_two_people_cannot_be_recorded_by_hand(self):
        """INTEVIA holds fewer than three people only as a clause of a constitution, and the form says so."""
        form = page.ByHandForm({"take_part": "ABSOLUTE", "take_part_value": "2", "carried": "MAJORITY", "base": "VOTES_CAST",
                                "abstain": "no"})
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["take_part_value"], ["Give a number of people, 3 or more."])


class ByHandBesideTheConstitutionTests(SimpleTestCase):
    def test_a_quorum_of_four_confirmed_is_shown_beside_more_than_half_entered(self):
        """Direction 166: the founder confirmed "four trustees" from clause 12. More than half, entered by hand, is not recorded unseen."""
        clause = SimpleNamespace(number="12", heading="Proceedings of trustees", left_out_note="")
        four = SimpleNamespace(pk=1, clause_id=1, key="quorum", found="The quorum is four trustees", entered="", confirmed=True,
                               quote="The quorum is four trustees", clause=clause)
        form = page.ByHandForm({"take_part": "MAJORITY", "carried": "MAJORITY", "base": "VOTES_CAST", "abstain": "no"})
        self.assertTrue(form.is_valid(), form.errors.as_text())
        with mock.patch.object(page.voting_rules, "answered", return_value=[four]), \
                mock.patch.object(page.voting_rules, "chosen", return_value={"whose": {}}), \
                mock.patch.object(page.voting_rules, "has_board", return_value=True), \
                mock.patch.object(page.voting_rules, "_told", return_value={}):
            rows = page.by_hand_differences(object(), form.cleaned_data)
            same = page.ByHandForm({"take_part": "ABSOLUTE", "take_part_value": "4", "carried": "MAJORITY",
                                    "base": "VOTES_CAST", "abstain": "no"})
            self.assertTrue(same.is_valid(), same.errors.as_text())
            self.assertEqual(page.by_hand_differences(object(), same.cleaned_data), [])
        self.assertEqual([(row["clause"], row["said"], row["reads"], row["entered"]) for row in rows],
                         [("12", "The quorum is four trustees", "At least 4 people", "More than half of all trustees in office when the vote closes")])


class DefaultAnswersTests(SimpleTestCase):
    """An unanswered line and an explicit answer can have the same effective value."""

    def answers(self, **choices):
        """Use the four new first options unless this example deliberately chooses a rule."""
        form = page.ByHandForm(dict.fromkeys(page.CHANGED, page.DEFAULT) | choices)
        self.assertTrue(form.is_valid(), form.errors)
        return form.cleaned_data

    def test_default_is_first_and_omits_the_whole_rule(self):
        """A blank choice sends no values, even if the browser retained a number from an abandoned choice."""
        form = page.ByHandForm()
        for key in page.CHANGED:
            self.assertEqual(form[key].value(), page.DEFAULT)
            self.assertEqual(tuple(form.fields[key].choices[0]), (page.DEFAULT, "INTEVIA's default"))
        self.assertFalse(form["switch_on"].value())
        self.assertEqual(page.by_hand_changes(self.answers(take_part_value="6", carried_percent="110"), PLAIN), {})
        self.assertEqual(page.by_hand_changes(self.answers(switch_on="on"), PLAIN), {"enabled": True})

    def test_explicit_equal_groups_include_the_fields_needed_to_clear_old_numbers(self):
        """Majority is a real answer and clears the components of an earlier fraction or minimum."""
        data = self.answers(take_part="MAJORITY", carried="MAJORITY")
        self.assertEqual(page.by_hand_changes(data, PLAIN), {
            "quorum_form": "MAJORITY", "quorum_value": None, "threshold": "MAJORITY",
            "numerator": None, "denominator": None})

    def test_default_uses_the_right_body_and_preserves_an_earlier_choice(self):
        """An omitted basis is all trustees for the Board and votes cast for members until named."""
        data = self.answers()
        board = page.entered_rule(data, "BOARD")
        self.assertEqual((board["threshold_base"], board["quorum_form"]), ("ELIGIBLE", "NO_FLOOR"))
        self.assertEqual(page.entered_rule(data, "MEMBERS"), voting_rules.USUAL_VALUES)
        held = dict(PLAIN, quorum_form="ABSOLUTE", quorum_value=6)
        kept = page.entered_rule(dict(data, _held=held, _named={"take_part", "base"}), "BOARD")
        self.assertEqual((kept["threshold_base"], kept["quorum_form"], kept["quorum_value"]), ("VOTES_CAST", "ABSOLUTE", 6))

    def test_every_offered_share_and_percentage_reopens_without_choosing_an_unrelated_line(self):
        """Value matching alone must neither invent an answer nor lose a numeric choice."""
        for choice in [*page.SHARES, "PERCENT", "MAJORITY"]:
            with self.subTest(choice=choice):
                data = self.answers(take_part="PERCENT", take_part_value="60", carried=choice, carried_percent="75")
                rule = page.entered_rule(data)
                self.assertEqual(page._initial_choices(rule, {}), {})
                initial = page._initial_choices(rule, {"take_part", "carried"})
                self.assertEqual(initial["carried"], choice)
                self.assertEqual(initial["take_part_value"], 60)
                if choice == "PERCENT":
                    self.assertEqual(initial["carried_percent"], 75)
                self.assertNotIn("base", initial)

    def test_default_compares_against_the_confirmed_clause_before_switching(self):
        """A default cannot silently displace a six-trustee minimum confirmed beside a clause."""
        check = SimpleNamespace(clause_number="12", clause_words="Six trustees must take part.",
                                rule={"quorum_form": "ABSOLUTE", "quorum_value": 6})
        with mock.patch.object(voting_rules, "placed", return_value=({"found": {}, "gaps": []}, {})):
            diff = page.by_hand_differences(object(), self.answers(switch_on="on"), {("BOARD", "take_part"): check})
            self.assertEqual((diff[0]["clause"], diff[0]["reads"]), ("12", "At least 6 people"))
            same = self.answers(take_part="ABSOLUTE", take_part_value="6")
            self.assertEqual(page.by_hand_differences(object(), same, {("BOARD", "take_part"): check}), [])

    def test_the_record_keeps_four_but_only_explains_six_and_its_equivalent_share(self):
        """The dated minimum is visible even when the majority already requires more people."""
        at = datetime(2026, 3, 4, tzinfo=timezone.utc)
        named = dict.fromkeys(["take_part", "abstain"], {"effective_at": at, "kind": "OFFICE"})
        for kind, value, extra in [("ABSOLUTE", 6, True), ("ABSOLUTE", 4, False),
                                   ("PERCENT", 60, True), ("PERCENT", 51, False)]:
            with self.subTest(kind=kind, value=value):
                rules = dict(PLAIN, quorum_form=kind, quorum_value=value)
                lines = page.body_lines(rules, ("ALL_BOARDS", BOARD), {}, who="trustees", named=named, held=9)
                expected = (f"At least {value}% of all trustees in office when the vote closes"
                            if kind == "PERCENT" else f"At least {value} people")
                self.assertEqual(lines[0]["words"], expected)
                members = page.body_lines(rules, ("LO",), {}, who="members", named=named)
                self.assertEqual(members[0]["words"], voting_rules.take_part_words(rules))
                self.assertIn("Recorded by hand · 4 March 2026", lines[0]["source"])
                self.assertEqual("Six trustees must take part." in lines[0]["source"], extra)
                self.assertEqual("If four stay silent, five votes for are not enough." in lines[0]["source"], extra)
                self.assertEqual(lines[2]["words"], page.ALL_TRUSTEES)
                self.assertEqual(lines[3]["source"], "Recorded by hand · 4 March 2026")
                example = page._hand_context(page.ByHandForm(), named, rules, 9)["example"]
                self.assertEqual(example["percentages"][60], 6)
                self.assertEqual((example["votes"]["MAJORITY"], example["votes"]["2/3"]), (5, 6))

    def test_a_switch_does_not_invent_a_minimum_or_displace_a_boards_clause(self):
        """Only the Board with no separate minimum loses that line after the switch."""
        lines = page.body_lines(PLAIN, ("ALL_BOARDS", BOARD), {}, who="trustees", named={})
        self.assertEqual(lines[0]["label"], "What counts as carried")
        members = page.body_lines(PLAIN, ("ALL_BOARDS", "LO"), {}, who="members", named={})
        self.assertEqual(members[0]["label"], "How many must take part")
        self.assertEqual(members[2]["words"], "The votes cast")
        law = cited("CQPT", {"quorum_form": "ABSOLUTE", "quorum_value": 4}, "15.3")
        lines = page.body_lines(dict(PLAIN, provisions=[law]), ("ALL_BOARDS", BOARD), {"b": "/law/"},
                                who="trustees", named={}, held=9)
        self.assertEqual((lines[0]["words"], lines[0]["clause"], lines[0]["url"]), ("At least 4 people", "15.3", "/law/"))
