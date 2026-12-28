"""A clause for a meeting cannot set the Board's numbers for Discussion."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from core import voting_rules, voting_rules_check, voting_rules_page
from tests import test_voting_rules_from_constitution as examples


def fact(key, words, heading, number="15"):
    item = examples.fact(key, words, number, heading)
    item.pk = item.clause.pk = int(number)
    item.clause.words = words
    item.clause.reading_id = 1
    item.clause_id = item.clause.pk
    return item


class DiscussionClauseScopeTests(SimpleTestCase):
    def test_meeting_and_discussion_are_distinct_and_a_general_rule_is_both(self):
        """A readable number is still kept for its own kind of vote, not borrowed."""
        for heading, words, expected in (
            ("Board meetings", "a majority of the votes cast at a meeting", "MEETING"),
            ("Board meetings", "a majority of the votes cast in writing", "MEETING"),
            ("Trustees' decisions", "a majority of the votes cast", "BOTH"),
            ("Trustees' decisions", "All decisions of the trustees are made by a majority of the votes cast", "BOTH"),
            ("Board meetings and decisions outside a meeting", "a majority of the votes cast", "BOTH"),
            ("Decisions outside a meeting", "a majority of the votes cast", "OUTSIDE"),
            ("Board meetings", "All decisions at a meeting are made by a majority of the votes cast", "MEETING"),
            ("Trustees' decisions", "Decisions of the trustees, whether at a meeting or in writing, are made by a majority of the votes cast", "BOTH"),
            ("Trustees' decisions", "Decisions in Discussion are made by a majority of the votes cast", "OUTSIDE"),
        ):
            with self.subTest(heading=heading, words=words):
                reading = voting_rules.read([fact("majority", words, heading)])
                keys = {("BOARD", "carried"), ("BOARD", "base")}
                self.assertEqual(set(reading["found"]), keys if expected != "MEETING" else set())
                self.assertEqual(set(reading["meeting"]), keys if expected != "OUTSIDE" else set())
                entries = [*reading["found"].values(), *(e for rows in reading["meeting"].values() for e in rows)]
                self.assertTrue(entries)
                self.assertEqual({e["where"] for e in entries}, {expected})
                self.assertEqual({e["value"]["threshold_base"] for e in entries if e["line"] == "base"}, {"VOTES_CAST"})

    def test_a_meeting_number_and_share_are_not_taken_into_discussion(self):
        """Neither half of a compound meeting quorum may enter a Discussion ballot."""
        rule = fact("quorum", "The quorum is four trustees or one third of the trustees, whichever is greater",
                    "Board meetings")
        reading = voting_rules.read([rule], {"rounding": {rule.pk: "UP"}})
        self.assertEqual(reading["found"], {})
        self.assertEqual(reading["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], 4)
        self.assertEqual(reading["meeting"][("BOARD", "share")][0]["value"]["quorum_share_numerator"], 1)
        self.assertEqual(voting_rules.lines(reading)[2]["words"], "All the trustees")

    def test_members_keep_their_meeting_rule(self):
        """The change is not an alteration to members' existing Discussion rules."""
        reading = voting_rules.read([fact("majority", "a majority of the votes cast", "General meetings")])
        self.assertTrue(reading["found"][("MEMBERS", "base")]["from_meeting"])
        self.assertEqual(reading["found"][("MEMBERS", "base")]["value"], {"threshold_base": "VOTES_CAST"})

    def test_suggestion_and_checked_press_cannot_cite_a_meeting_only_clause(self):
        """A meeting clause does not become a suggested or manually named Discussion provision."""
        item = fact("majority", "a majority of the votes cast at a meeting", "Board meetings")
        with patch.object(voting_rules, "owners", return_value=(
                [item], {"whose": {item.pk: ("BOARD",)}, "at_birth": {}}, True, set())):
            card = voting_rules.suggested(None)[("BOARD", "carried")]
        self.assertFalse(card["found"])
        self.assertEqual(card["clauses"], [])
        self.assertEqual(card["rule"], voting_rules.usual_rule("carried"))
        with patch.object(voting_rules.constitution_import, "approved", return_value=SimpleNamespace(pk=1)), \
                patch.object(voting_rules, "_write_check") as write:
            with self.assertRaisesMessage(ValueError, voting_rules.MEETING_ONLY):
                voting_rules.say(None, object(), "BOARD", "carried", card["rule"], item.clause)
            write.assert_not_called()

    def test_a_prior_meeting_check_is_not_sent_but_a_general_one_is(self):
        """Old check history stays put; only a standing Discussion check can be sent."""
        meeting = fact("majority", "a majority of the votes cast at a meeting", "Board meetings")
        general = fact("majority", "a majority of the votes cast", "Trustees' decisions")
        rule = voting_rules.usual_rule("carried")
        board = uuid4()
        for item, expected in ((meeting, []), (general, ["BASE", "CQT"])):
            with self.subTest(heading=item.clause.heading):
                row = SimpleNamespace(rule=rule, clause_id=item.pk, clause=item.clause,
                                      clause_words=item.clause.words, clause_number=item.clause.number)
                with patch.object(voting_rules.constitution_import, "approved", return_value=SimpleNamespace(pk=1)), \
                        patch.object(voting_rules, "review_marks", return_value=(None, {})), \
                        patch.object(voting_rules, "bodies_of", return_value=("BOARD",)), \
                        patch.object(voting_rules, "_newest", return_value={("BOARD", "carried"): row}), \
                        patch.object(voting_rules, "_law", return_value={"binding": str(uuid4()), "version": 1}):
                    preview = voting_rules.as_switched_on(None, board, {"provisions": []})
                    sent = voting_rules.changes(None, SimpleNamespace(organism_id=uuid4()), board, {"provisions": []})
                self.assertEqual([entry["setting"] for entry in preview["provisions"]], expected)
                self.assertEqual([entry["setting"] for entry in sent.get("provisions", [])], expected)
                self.assertEqual(row.rule, rule)


    def test_settling_sends_the_whole_answer_not_only_changed_fields(self):
        """The named basis and minimum survive even when their raw values already match."""
        organisation = SimpleNamespace(organism_id=uuid4())
        for part, said, held in (
            ("carried", voting_rules.usual_rule("carried"),
             {"threshold": "FRACTION", "numerator": 2, "denominator": 3, "threshold_base": "VOTES_CAST"}),
            ("take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 4},
             {"quorum_form": "ABSOLUTE", "quorum_value": 3}),
            ("abstain", {"abstention": False}, {"abstention": True}),
        ):
            with self.subTest(part=part), patch.object(voting_rules_check.cq, "change_settings") as change:
                current = {"version": uuid4(), "settings": held}
                row = {"id": f"BOARD.{part}", "part": part, "said": said, "mark": "shown"}
                voting_rules_check.settle({}, organisation, object(), current, [row],
                                          {"settle": row["id"], "mark": "shown", "right": "said"})
                self.assertEqual(change.call_args.kwargs["changes"], said)

    def test_the_same_board_preview_follows_only_named_or_cited_values(self):
        """A default acknowledgement cannot silently become a named votes-cast choice."""
        board = uuid4()
        current = dict(voting_rules.USUAL_VALUES, provisions=[])
        default = voting_rules.main_counts_by(current, "BOARD", board, {})
        self.assertEqual((default["threshold_base"], default["quorum_form"]), ("ELIGIBLE", "NO_FLOOR"))
        named = voting_rules.main_counts_by(current, "BOARD", board, {"base"})
        self.assertEqual((named["threshold_base"], named["quorum_form"]), ("VOTES_CAST", "MAJORITY"))
        cited = dict(current, provisions=[{"body": str(board), "decision": "ALL_DECISIONS", "stage": "VOTE",
                                           "value": {"threshold_base": "VOTES_CAST"}}])
        self.assertEqual(voting_rules.main_counts_by(cited, "BOARD", board, {})["threshold_base"], "VOTES_CAST")
        self.assertEqual(voting_rules.main_counts_by(current, "MEMBERS", board, {})["threshold_base"], "VOTES_CAST")


    def test_a_separate_sentence_that_limits_decisions_to_meetings_is_not_lost(self):
        """A copied number alone must not escape a meeting-only restriction in the clause."""
        item = fact("quorum", "The quorum is four trustees", "Trustees' decisions")
        item.clause.words = "The trustees may act only at a meeting at which there is a quorum. The quorum is four trustees."
        reading = voting_rules.read([item])
        self.assertEqual(reading["found"], {})
        self.assertEqual(reading["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], 4)
        self.assertFalse(voting_rules.board_clause_applies(item.clause, "take_part"))


    def test_an_unread_meeting_number_does_not_conflict_with_a_rule_by_hand(self):
        """An unread meeting rule is still shown but does not obstruct a Discussion choice."""
        words = "The quorum is four trustees, or five if the Chair is absent"
        for heading, expected in (("Board meetings", 0), ("Trustees' decisions", 1)):
            with self.subTest(heading=heading):
                reading = voting_rules.read([fact("quorum", words, heading)])
                self.assertEqual(reading["found"], {})
                self.assertEqual(len(reading["gaps"]), 1)
                self.assertTrue(voting_rules.meeting_lines(reading))
                with patch.object(voting_rules, "placed", return_value=(reading, {})),                         patch.object(voting_rules_page, "entered_rule", return_value=voting_rules.USUAL_VALUES):
                    self.assertEqual(len(voting_rules_page.by_hand_differences(None, {})), expected)


    def test_writing_at_a_meeting_is_not_a_second_kind_of_vote(self):
        """A method of answering at a meeting does not make that number a Discussion rule."""
        for sentence in (
            "Decisions at a meeting are made by a majority of the votes cast in writing",
            "Decisions at a meeting are made by a majority of the votes cast by e-mail",
        ):
            with self.subTest(sentence=sentence):
                reading = voting_rules.read([fact("majority", sentence, "Trustees' decisions")])
                self.assertEqual(reading["found"], {})
                self.assertEqual(reading["meeting"][("BOARD", "base")][0]["value"], {"threshold_base": "VOTES_CAST"})


    def test_a_rule_for_every_kind_of_decision_is_never_called_a_meeting_rule(self):
        """A stricter rule that also names a meeting is followed or asked about. It is never dropped as a meeting's own."""
        two_thirds = "Decisions of the trustees are made by a two-thirds majority of all the trustees"
        for heading, sentence, words, read in (
            ("Trustees' decisions", "Decisions of the trustees, whether at a meeting, in writing or by e-mail, are made by a two-thirds "
                                    "majority of all the trustees", None, False),
            ("Trustees' decisions", two_thirds + " at a meeting or by written resolution", None, False),
            ("Trustees' decisions", two_thirds + ", whether or not a meeting is held", None, False),
            ("Trustees' decisions", two_thirds + ", whether at a meeting or not", None, False),
            ("Trustees' decisions", two_thirds + ", at a meeting or otherwise", None, False),
            ("Meetings and decisions of the trustees", two_thirds, None, True),
            ("Trustees' decisions", two_thirds, two_thirds + ". A trustee may be removed only at a meeting.", True),
        ):
            with self.subTest(heading=heading, words=words or sentence):
                item = fact("majority", sentence, heading)
                item.clause.words = words or sentence
                reading = voting_rules.read([item])
                self.assertEqual(("BOARD", "carried") in reading["found"], read)
                self.assertEqual({gap["where"] for gap in reading["gaps"]}, set() if read else {"BOTH"})
                self.assertTrue(voting_rules.board_clause_applies(item.clause, "carried"))

    def test_the_part_a_clause_stands_in_and_its_other_sentences_can_limit_it_to_meetings(self):
        """A short heading of its own does not take a clause out of the part on meetings."""
        for key, heading, part, sentence, before in (
            ("majority", "Voting", "Meetings of the trustees", "Decisions are made by a majority of the votes cast", ""),
            ("quorum", "Quorum", "Meetings of the trustees", "The quorum is three trustees", ""),
            ("quorum", "Proceedings of trustees", "", "The quorum is three trustees",
             "No decision shall be taken at a meeting unless a quorum is present. "),
            ("majority", "Trustees' decisions", "", "Decisions of the trustees are made by a majority of the votes cast",
             "The trustees may decide only at a meeting. "),
        ):
            with self.subTest(heading=heading, part=part, before=before):
                item = fact(key, sentence, heading)
                item.clause.section, item.clause.words = part, before + sentence + "."
                self.assertEqual({k for k in voting_rules.read([item])["found"] if k[0] == "BOARD"}, set())
                self.assertFalse(voting_rules.board_clause_applies(item.clause, "take_part" if key == "quorum" else "carried"))

    def test_a_second_sentence_for_decisions_in_writing_is_asked_about(self):
        """A meeting's majority and a stricter one for decisions in writing stand in one clause. INTEVIA asks, and chooses nothing."""
        words = ("Decisions at a meeting require a simple majority. Decisions in writing require a two-thirds majority of all "
                 "the trustees.")
        for text, asked in ((words, True), ("Decisions at a meeting require a simple majority. Each trustee has one vote.", False)):
            with self.subTest(text=text):
                item = fact("majority", "a simple majority", "Trustees' decisions")
                item.quote = item.clause.words = text
                with patch.object(voting_rules, "owners", return_value=(
                        [item], {"whose": {item.pk: ("BOARD",)}, "at_birth": {}}, True, set())):
                    card = voting_rules.suggested(None)[("BOARD", "carried")]
                self.assertEqual((card["found"], card["rule"] is None, bool(card["ask"])), (asked, asked, asked))

    def test_permission_to_meet_does_not_cancel_a_share_for_every_decision(self):
        """Permission is not a restriction. An express restriction still governs."""
        rule = "All decisions of the trustees are made by a two-thirds majority of all the trustees"
        for verb, expected in (("may decide at a meeting", True), ("can vote at a meeting", True),
                               ("may only decide at a meeting", False), ("may decide only at a meeting", False),
                               ("may decide at a meeting only", False), ("must decide at a meeting", False),
                               ("may decide at a meeting and not otherwise", False),
                               ("may decide at a meeting, but not outside one", False),
                               ("may decide at a meeting only, and not by e-mail", False),
                               ("may take decisions at a meeting of the trustees only", False),
                               ("may decide at a meeting only if a quorum is present", True)):
            with self.subTest(verb=verb):
                item = fact("majority", rule, "Trustees' decisions")
                item.clause.words = f"The trustees {verb}. {rule}."
                reading = voting_rules.read([item])
                self.assertEqual(("BOARD", "carried") in reading["found"], expected)
                self.assertEqual(voting_rules.board_clause_applies(item.clause, "carried"), expected)
                if expected:
                    share = reading["found"][("BOARD", "carried")]["value"]
                    self.assertEqual((share["numerator"], share["denominator"]), (2, 3))

    def test_one_vote_each_does_not_extend_a_meeting_majority_to_discussion(self):
        """Only the sentence setting the share gives this majority its scope."""
        item = fact("majority", "Decisions at a meeting require a simple majority", "Trustees' decisions")
        item.clause.words += ". Each trustee has one vote."
        with patch.object(voting_rules.constitution_import, "approved", return_value=SimpleNamespace(pk=1)), \
                patch.object(voting_rules, "_write_check") as write:
            with self.assertRaisesMessage(ValueError, voting_rules.MEETING_ONLY):
                voting_rules.say(None, object(), "BOARD", "carried", voting_rules.usual_rule("carried"), item.clause)
            write.assert_not_called()
        item.clause.words += " The Chair has a casting vote."
        self.assertFalse(voting_rules.board_clause_applies(item.clause, "carried"))
        item.clause.words += " Decisions in writing require two thirds of all votes."
        self.assertTrue(voting_rules.board_clause_applies(item.clause, "carried"))
        # With one vote each set aside, the share is still read by its own sentence, not by the rest of the clause.
        for share, applies in (("A motion is carried if two thirds are in favour.", True),
                               ("At a meeting a motion is carried if two thirds are in favour.", False)):
            item.clause.words = f"Each trustee has one vote. {share} Meetings are held each quarter."
            self.assertEqual(voting_rules.board_clause_applies(item.clause, "carried"), applies)
