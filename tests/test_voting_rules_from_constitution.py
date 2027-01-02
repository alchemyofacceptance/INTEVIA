"""How an organisation votes, read from the founder's answers about its constitution. No database."""
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

from django.test import SimpleTestCase

from core import voting_rules


def fact(key, said, number, heading="Proceedings of trustees"):
    clause = SimpleNamespace(number=number, heading=heading, left_out_note="")
    return SimpleNamespace(key=key, found=said, entered="", confirmed=True, quote=said, clause=clause)


BOTH = "for votes in Discussion and at meetings"


class VotingRulesFromTheConstitutionTests(SimpleTestCase):
    def test_only_one_body_against_the_other_gets_the_specific_explanation(self):
        """AES. A plain Board sentence can contradict the heading, but a mixed sentence or heading cannot."""
        for heading, words, expected in (
                ("General meetings", "The Board decides by a majority of the votes cast.", "MEMBERS"),
                ("Board meetings", "The quorum is ten members.", "BOARD"),
                ("Board meetings", "The quorum at a general meeting is ten members including two trustees.", ""),
                ("Members and trustees", "The quorum is four trustees.", "")):
            with self.subTest(words):
                item = fact("majority" if "majority" in words else "quorum", words, "1", heading)
                self.assertEqual(voting_rules._opposite_heading(item), expected)
                if expected:
                    self.assertTrue(voting_rules.read([item])["unsure"])

    def test_an_open_quorum_without_a_named_body_is_not_silence_on_either_card(self):
        """An unresolved clause is shown on either empty card; a definite rule of its own still stands."""
        for heading in ("Voting", "Board and members’ decisions"):
            with self.subTest(heading=heading):
                open_ = fact("quorum", "The quorum is three people.", "7", heading)
                open_.pk, open_.label, open_.clause.pk, open_.clause.words = 7, "Quorum at a meeting", 7, open_.found
                own = fact("quorum", "The quorum is four members.", "8", "Members’ decisions")
                own.pk, own.label, own.clause.pk, own.clause.words = 8, "Quorum at members' meetings", 8, own.found
                for facts, whose in (([open_], {}), ([open_, own], {8: ("MEMBERS",)})):
                    with patch.object(voting_rules, "owners", return_value=(facts, {"whose": whose, "at_birth": {}}, True, {7})):
                        cards = voting_rules.suggested(None)
                    for body in ("BOARD", "MEMBERS"):
                        card = cards[(body, "take_part")]
                        if body == "MEMBERS" and whose:
                            self.assertEqual(card["clauses"], [own.clause])
                            self.assertEqual(card["rule"], {"quorum_form": "ABSOLUTE", "quorum_value": 4})
                        else:
                            self.assertEqual(card["clauses"], [open_.clause])
                            self.assertTrue(card["ask_whose"])
                            self.assertIsNone(card["rule"])
                    self.assertFalse(cards[("BOARD", "carried")]["found"])
                # A later answer settles the uncertainty; the other body's empty card is now genuinely empty.
                with patch.object(voting_rules, "owners", return_value=([open_], {"whose": {7: ("MEMBERS",)}, "at_birth": {}}, True, set())):
                    cards = voting_rules.suggested(None)
                self.assertFalse(cards[("BOARD", "take_part")]["found"])
                self.assertTrue(cards[("MEMBERS", "take_part")]["found"])

    def test_a_conflict_with_an_inherited_heading_is_still_asked(self):
        """An unheaded clause under a different body's heading does not get a certain owner."""
        from src.intevia.services import constitution_reader as reader
        from tests.test_constitution_reader import pdf

        for section, sentence, expected in (
                ("Board meetings", "The quorum at a general meeting is ten members.", "MEMBERS"),
                ("General meetings", "The quorum at a Board meeting is four trustees.", "BOARD")):
            with self.subTest(section=section):
                reading = reader.read(pdf([["Constitution of the Moss Trust",
                    "1. The trust is called the Moss Trust.",
                    "2. The trust protects moss in every glen.",
                    "3. The board must keep a full record of this matter.",
                    section, "4. The board must keep minutes.", "5. " + sentence,
                    "6. Decisions are made by majority vote.", "7. The Board keeps its accounts."]]))
                found = next(f for f in reading.facts if f.key == "quorum" and f.clause == "5")
                row = reading.clauses[found.at]
                self.assertEqual((row.heading, row.section), ("", section))
                item = fact("quorum", found.value, found.clause, row.heading)
                item.pk, item.label, item.quote, item.clause.section = 5, found.label, found.quote, row.section
                self.assertEqual(voting_rules._body(item), (expected, False))
                self.assertEqual([e["fact"] for e in voting_rules.read([item])["unsure"]], [5])
                # A matching inherited heading does not introduce a doubt.
                item.clause.section = "General meetings" if expected == "MEMBERS" else "Board meetings"
                self.assertEqual(voting_rules._body(item), (expected, True))

    def test_a_corrected_answer_naming_the_other_body_is_not_ascribed_to_the_original_one(self):
        """No: the founder entered a different body's rule. Ask whose rule it is rather than trusting the old label."""
        item = fact("quorum", "The quorum is four trustees.", "7", "Voting")
        item.pk, item.label = 7, "Quorum at Board meetings"
        item.confirmed, item.entered = False, "The quorum is ten members."
        self.assertEqual(voting_rules._body(item), ("MEMBERS", False))
        self.assertEqual([entry["fact"] for entry in voting_rules.read([item])["unsure"]], [7])
        item.entered = "The quorum is five trustees and ten members."
        self.assertEqual(voting_rules._body(item), ("BOARD", False))
        # A correction of the number alone does not create a new disagreement.
        item.entered = "The quorum is five trustees."
        self.assertEqual(voting_rules._body(item), ("BOARD", True))
        item.entered = "Five"
        self.assertEqual(voting_rules._body(item), ("BOARD", True))

    def test_a_written_vote_does_not_borrow_a_meeting_majoritys_base(self):
        """A majority and its counting base must come from the same rule, not separate kinds of vote."""
        written = fact("majority", "Decisions in writing are made by a two thirds majority.", "12")
        meeting = fact("majority", "Decisions are made by a majority of all the trustees.", "13", heading="Board meetings")
        written.pk, meeting.pk = 12, 13
        reading = voting_rules.read([written, meeting])
        self.assertEqual(reading["found"][("BOARD", "carried")]["clause"], "12")
        self.assertNotIn(("BOARD", "base"), reading["found"])
        self.assertIsNone(voting_rules._read_rule(reading, "BOARD", "carried"))
        self.assertIn("Clause 12 does not say", voting_rules.lines(reading)[2]["source"])
        self.assertEqual(voting_rules.meeting_lines(reading)[0]["clause"], "13")
        # With the base in the written rule itself, the whole answer is read.
        written.found = written.quote = "Decisions in writing are made by a two thirds majority of the votes cast."
        reading = voting_rules.read([written, meeting])
        self.assertEqual(reading["found"][("BOARD", "base")]["clause"], "12")
        self.assertEqual(voting_rules._read_rule(reading, "BOARD", "carried")["threshold_base"], "VOTES_CAST")

    def test_equal_shares_with_different_bases_are_different_rules(self):
        """A two-thirds vote of all trustees is not the same as two thirds of the votes cast."""
        a = fact("majority", "A two-thirds majority of all the trustees.", "12")
        b = fact("majority", "A two-thirds majority of the votes cast.", "13")
        a.pk, b.pk = 12, 13
        reading = voting_rules.read([a, b])
        self.assertNotIn(("BOARD", "carried"), reading["found"])
        self.assertNotIn(("BOARD", "base"), reading["found"])
        self.assertEqual({gap["clause"] for gap in reading["gaps"] if gap["line"] == "carried"}, {"12", "13"})
        b.found = b.quote = a.found
        reading = voting_rules.read([a, b])
        self.assertEqual(voting_rules._read_rule(reading, "BOARD", "carried")["threshold_base"], "ELIGIBLE")
        self.assertEqual(reading["found"][("BOARD", "carried")]["clause"], reading["found"][("BOARD", "base")]["clause"])

    def test_each_line_shows_its_clause_or_says_it_is_inteviass_usual_rule(self):
        """A quorum of four trustees in clause 12 and a two-thirds majority in clause 13 are shown with their clauses."""
        reading = voting_rules.read([fact("quorum", "The quorum is four trustees", "12"),
                                     fact("majority", "two-thirds majority", "13")])
        self.assertEqual([(line["label"], line["words"], line["source"]) for line in voting_rules.lines(reading)], [
            ("How many must take part", "At least 4 people", "Clause 12, " + BOTH),
            ("What counts as carried", "At least two thirds", "Clause 13, " + BOTH),
            # Clause 13 gives a share and nothing it is counted from: the page says so, and uses main's (direction 166).
            ("What it is counted from", "All the trustees", "Clause 13 does not say what it is counted from. INTEVIA's usual rule"),
            ("May a person abstain", "No", "INTEVIA's usual rule"),
            ("How long a vote lasts", "7 days. It is counted sooner when everyone has answered.", "INTEVIA's usual rule")])
        self.assertEqual(reading["gaps"], [])

    def test_a_majority_keeps_what_it_is_counted_from_out_of_the_same_sentence(self):
        """Direction 166: the copy kept "two-thirds majority" and the sentence says "of all the trustees". Both are followed, together."""
        kept = fact("majority", "two-thirds majority", "13")
        kept.quote = "A resolution in writing is passed by a two-thirds majority of all the trustees."
        reading = voting_rules.read([kept])
        self.assertEqual(reading["found"][("BOARD", "carried")]["said"], "two-thirds majority of all the trustees")
        self.assertEqual(reading["found"][("BOARD", "base")]["value"], {"threshold_base": "ELIGIBLE"})
        self.assertEqual(voting_rules.lines(reading)[2]["words"], "All the trustees")

    def test_two_thirds_of_all_the_trustees_is_read_without_the_word_majority(self):
        """Direction 174: "two-thirds of all the trustees" is two thirds of everyone who may vote, with or without "majority"."""
        reading = voting_rules.read([fact("majority", "two-thirds of all the trustees", "13")])
        self.assertEqual(reading["found"][("BOARD", "carried")]["value"],
                         {"threshold": "FRACTION", "numerator": 2, "denominator": 3})
        self.assertEqual(reading["found"][("BOARD", "base")]["value"], {"threshold_base": "ELIGIBLE"})

    def test_a_base_intevia_cannot_read_is_a_gap_and_the_share_is_not_used_alone(self):
        """"Two thirds of the trustees present" names a base INTEVIA does not hold. It is put as a gap, and "more than half" stays."""
        reading = voting_rules.read([fact("majority", "a two-thirds majority of the trustees present", "13")])
        self.assertEqual(reading["found"], {})
        self.assertEqual([gap["why"] for gap in reading["gaps"]], [voting_rules.GAP_BASE])
        self.assertEqual(voting_rules.lines(reading)[1]["words"], "More than half")

    def test_two_trustees_or_one_third_whichever_is_greater_is_read_whole_and_said_as_a_person_would(self):
        """Direction 172: the Charity Commission's model quorum is kept as a number and a share, and said with a worked example."""
        said = "The quorum is two trustees, or the number nearest to one third of the total number of trustees, whichever is greater"
        reading = voting_rules.read([fact("quorum", said, "12")])
        self.assertEqual(reading["found"][("BOARD", "take_part")]["value"],
                         {"quorum_form": "ABSOLUTE", "quorum_value": 2, "waive_minimum": True})
        self.assertEqual(reading["found"][("BOARD", "share")]["value"],
                         {"quorum_share_numerator": 1, "quorum_share_denominator": 3, "quorum_share_rounding": "NEAREST"})
        self.assertEqual(voting_rules.lines(reading, size=9)[0]["words"],
                         "At least 2 trustees, or one third of them, to the nearest whole person, whichever is greater. "
                         "With 9 trustees that is 3.")
        self.assertEqual(reading["gaps"], [])

    def test_a_number_with_no_noun_beside_a_share_is_read_and_one_part_is_never_counted_alone(self):
        """Direction 182: "at least two, or one third, whichever is greater" is two and a third, never a third alone; with one part unread it is a gap."""
        both = fact("quorum", "At least two, or one third of the trustees rounded up, whichever is greater", "12")
        reading = voting_rules.read([both])
        self.assertEqual(reading["found"][("BOARD", "take_part")]["value"],
                         {"quorum_form": "ABSOLUTE", "quorum_value": 2, "waive_minimum": True})
        self.assertEqual(reading["found"][("BOARD", "share")]["value"],
                         {"quorum_share_numerator": 1, "quorum_share_denominator": 3, "quorum_share_rounding": "UP"})
        one_part = voting_rules.read([fact("quorum", "One third of the trustees, whichever is greater", "12")])
        self.assertEqual(one_part["found"], {})
        self.assertEqual([(gap["clause"], gap["why"]) for gap in one_part["gaps"]], [("12", voting_rules.GAP_PART)])
        # A third with no "whichever is greater" is still a third, and "at any one meeting" is not a number of people.
        plain = voting_rules.read([fact("quorum", "One third of the trustees at any one meeting", "12")])
        self.assertEqual(plain["found"], {})
        self.assertEqual(plain["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], 33)

    def test_a_clause_number_or_any_second_number_is_never_the_quorum(self):
        """Commission 186: "Subject to clause 2, the quorum is at least three" is three. Where a second number is left, it is a gap."""
        third = ", or one third of the trustees rounded up, whichever is greater"
        for said, number in (("Subject to clause 2, the quorum is at least three" + third, 3),
                             ("Subject to article seven, the quorum is three trustees" + third, 3),
                             ("Under clauses 4 and 5 and section 9.2(b), the quorum is not less than 4 (four)" + third, 4),
                             ("The quorum is three (3)" + third, 3),
                             ("The quorum is one third of the trustees rounded up or at least five, whichever is greater", 5),
                             ("The quorum is twenty-five" + third, 25), ("The quorum is at least thirty" + third, 30),  # Whole (direction 237).
                             ("Subject to clause 2, the quorum is three trustees", 3)):
            with self.subTest(said):
                found = voting_rules.read([fact("quorum", said, "12")])["found"]
                self.assertEqual(found[("BOARD", "take_part")]["value"]["quorum_value"] if found else None, number)
        for said in ("Subject to 2 above, the quorum is at least three" + third,
                     "The quorum is five, or two for a committee" + third,
                     "The quorum is twenty or so" + third, "The quorum is at least one hundred or more" + third,
                     "The quorum is at least three, or three quarters of the trustees, whichever is greater",
                     "The quorum is one third of the trustees plus one", "One third of the trustees, and never fewer than four",
                     "One third of the trustees or 40 per cent of them", "A meeting of two trustees may set the quorum at five trustees",
                     # Commission 189: each of these was once read as a number near the true one.
                     "The quorum is more than two trustees", "The quorum is two trustees plus the Chair",
                     "The quorum is one in three trustees", "The quorum is three trustees, or one at an adjourned meeting",
                     "The quorum is two (3) trustees", "The quorum is one half of the trustees, or one third at an adjourned meeting",
                     "Two trustees or one half of all trustees or 25%, rounded up, whichever is greater",
                     "The quorum is three trustees, one of whom must be the Chair", "One third of the trustees rounded down",
                     "The quorum is three trustees, or one third of the members rounded up, whichever is greater"):
            with self.subTest(said):
                reading = voting_rules.read([fact("quorum", said, "12")])
                self.assertEqual((reading["found"], len(reading["gaps"])), ({}, 1))

    def test_what_counts_as_carried_is_read_whole_or_is_a_gap(self):
        """The sentence the share stands in is read to its last word. With any word left over, nothing is followed."""
        for said, held in (("Decisions are made by a two-thirds majority of the votes cast", "At least two thirds"),
                           ("Every question is decided by not less than 75% of the trustees", "At least three quarters"),
                           ("Decisions need more than a two-thirds majority of the votes cast", None),
                           ("Decisions need a two-thirds majority of the votes cast and the consent of the Chair", None),
                           ("Decisions need a two-thirds majority or, on a second vote, a simple majority", None),
                           ("Decisions need less than a two-thirds majority of the votes cast", None)):
            with self.subTest(said):
                kept = fact("majority", said[said.index("two-" if "two-" in said else "75%"):], "13")
                kept.quote = said
                found = voting_rules.read([kept])["found"].get(("BOARD", "carried"))
                self.assertEqual(found and voting_rules.carried_words(dict(voting_rules.USUAL_VALUES, **found["value"])), held)

    def test_where_the_clause_does_not_say_how_to_round_intevia_asks_and_does_not_choose(self):
        """"Two trustees or one third, whichever is the greater" says nothing of rounding. Nothing is followed until the founder says."""
        silent = fact("quorum", "The quorum is two trustees or one third of the trustees, whichever is the greater", "12")
        silent.pk = 7
        asked = voting_rules.read([silent])
        self.assertEqual(asked["found"], {})
        self.assertEqual([(entry["clause"], entry["ask_rounding"]) for entry in asked["ask_rounding"]],
                         [("12", ("NEAREST", "UP", "DOWN"))])
        self.assertEqual(voting_rules.meeting_lines(asked)[0]["why"], voting_rules.ASK_ROUNDING)
        answered = voting_rules.read([silent], {"rounding": {7: "UP"}})
        self.assertEqual(answered["found"][("BOARD", "share")]["value"]["quorum_share_rounding"], "UP")
        self.assertEqual(answered["ask_rounding"], [])

    def test_a_majority_for_one_kind_of_decision_is_not_made_the_rule_for_every_vote(self):
        """75% to amend the constitution is put as a gap; the Board's ordinary votes keep "more than half"."""
        reading = voting_rules.read([fact("majority", "75% of those voting", "30", heading="Amendment of constitution")])
        self.assertEqual([gap["why"] for gap in reading["gaps"]], [voting_rules.GAP_KIND])
        self.assertEqual(voting_rules.lines(reading)[1]["words"], "More than half")
        self.assertEqual(voting_rules.meeting_lines(reading), [])

    def test_both_rules_are_kept_each_for_its_own_kind_of_vote(self):
        """Direction 150: in writing, a majority of all the trustees (clause 13); at a meeting, two thirds (clause 15). Neither is lost."""
        reading = voting_rules.read([
            fact("majority", "a two-thirds majority of the trustees present and voting", "15", heading="Board meetings"),
            fact("majority", "a simple majority of all the trustees, in writing or electronic form", "13")])
        carried, base = voting_rules.lines(reading)[1], voting_rules.lines(reading)[2]
        self.assertEqual((carried["words"], carried["source"]), ("More than half", "Clause 13, for votes in Discussion"))
        self.assertEqual(base["words"], "All the trustees")
        self.assertEqual([(line["label"], line["words"], line["clause"]) for line in voting_rules.meeting_lines(reading)],
                         [("What counts as carried", "At least two thirds", "15"), ("What it is counted from", "The votes cast", "15")])

    def test_one_third_and_two_people_are_each_held_for_the_board(self):
        """Direction 148: "one third of the trustees" and "two trustees" are held, each with main's own waiver of its floor of three."""
        third = voting_rules.read([fact("quorum", "one third of the trustees", "15")])
        self.assertEqual(third["found"][("BOARD", "take_part")]["value"],
                         {"quorum_form": "PERCENT", "quorum_value": 33, "waive_minimum": True})
        self.assertEqual(voting_rules.lines(third)[0]["words"], "At least one third of all trustees in office when the vote closes")
        two = voting_rules.read([fact("quorum", "The quorum is two trustees", "15")])
        self.assertEqual(two["found"][("BOARD", "take_part")]["value"],
                         {"quorum_form": "ABSOLUTE", "quorum_value": 2, "waive_minimum": True})

    def test_one_third_of_a_membership_is_a_gap_and_is_not_sent(self):
        """Direction 150: a membership can pass 100 people, where 33% is no longer one third, so it is said and not counted by."""
        reading = voting_rules.read([fact("quorum", "one third of the members", "9", heading="General meetings")])
        self.assertNotIn(("MEMBERS", "take_part"), reading["found"])
        self.assertEqual([(gap["clause"], gap["why"]) for gap in reading["gaps"]], [("9", voting_rules.GAP_THIRD_MEMBERS)])

    def test_of_the_trustees_is_counted_from_everyone_who_may_vote(self):
        """Direction 155: "two thirds of the trustees" is counted from all the trustees; "of the trustees present and voting" is not."""
        every = voting_rules.read([fact("majority", "a two-thirds majority of the trustees", "15")])
        self.assertEqual(every["found"][("BOARD", "base")]["value"], {"threshold_base": "ELIGIBLE"})
        present = voting_rules.read([fact("majority", "a two-thirds majority of the trustees present and voting", "15")])
        self.assertEqual(present["found"][("BOARD", "base")]["value"], {"threshold_base": "VOTES_CAST"})

    def test_trustees_and_members_each_keep_their_own_rule(self):
        """A quorum for general meetings is held for the members, and the Board's own quorum for the Board."""
        reading = voting_rules.read([fact("quorum", "The quorum is three trustees", "12"),
                                     fact("quorum", "The quorum is 10 members", "9", heading="General meetings")])
        self.assertEqual(voting_rules.lines(reading, "BOARD")[0]["words"], "At least 3 people")
        self.assertEqual(voting_rules.lines(reading, "MEMBERS")[0]["words"], "At least 10 people")


class WhatAnElectionsPagePromisesTests(SimpleTestCase):
    def test_the_call_shows_the_boards_quorum_clause_and_not_the_general_setting(self):
        """Direction 155: the general setting says more than half; clause 15 says four trustees. The ballot uses four, so the call says four."""
        board = "7c1f0a52-5d0e-4d0b-9d3e-3f0c7a0f2b11"
        clause = {"binding": "b", "version": 1, "provision": "15", "body": board, "decision": "ALL_DECISIONS", "stage": "VOTE",
                  "denominator": "the trustees", "setting": "CQPT",
                  "value": {"quorum_form": "ABSOLUTE", "quorum_value": 4, "waive_minimum": False}}
        held = dict(voting_rules.USUAL_VALUES, enabled=True, threshold="FRACTION", numerator=2, denominator=3,
                    threshold_base="ELIGIBLE", provisions=[clause])
        counted = voting_rules.as_an_election_counts(held, board)
        self.assertEqual((counted["quorum_form"], counted["quorum_value"]), ("ABSOLUTE", 4))
        # A general two thirds is not an election's rule: without a clause, an election is more than half of the votes cast.
        self.assertEqual((counted["threshold"], counted["threshold_base"]), ("MAJORITY", "VOTES_CAST"))
        self.assertNotIn("provisions", counted)
        other = voting_rules.as_an_election_counts(held, "00000000-0000-4000-8000-000000000000")
        self.assertEqual(other["quorum_form"], "MAJORITY", "Another Board's clause is not laid over this one.")
        ruled = voting_rules.as_an_election_counts(held, board, {"method": "PLURALITY", "quorum_form": "NO_FLOOR"})
        self.assertEqual(ruled["quorum_form"], "NO_FLOOR", "The election rule's own counting is laid over last.")
        self.assertNotIn("method", ruled)
