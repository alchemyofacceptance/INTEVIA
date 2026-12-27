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
    def test_only_what_differs_is_sent_and_voting_goes_on_with_it(self):
        """Direction 155: a quorum of four and two thirds, recorded by hand, are sent with "on" in one change; the rest is left."""
        form = page.ByHandForm({"take_part": "ABSOLUTE", "take_part_value": "4", "carried": "2/3", "base": "VOTES_CAST",
                                "abstain": "no", "switch_on": "on"})
        self.assertTrue(form.is_valid(), form.errors.as_text())
        self.assertEqual(page.by_hand_changes(form.cleaned_data, dict(PLAIN, enabled=False)), {
            "quorum_form": "ABSOLUTE", "quorum_value": 4, "threshold": "FRACTION", "numerator": 2, "denominator": 3, "enabled": True})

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
                         [("12", "The quorum is four trustees", "At least 4 people", "More than half of those who may vote")])
