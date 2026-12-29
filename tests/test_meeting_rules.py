"""Read only what a Board can use in the room."""
from unittest import TestCase
from unittest.mock import patch

from core import meeting_rules as rules, service_project_review as review


def lines(words, heading="Meetings of the trustees", facts=(), rounding=None, section=""):
    return rules.read([dict(id=7, words=words, heading=heading, section=section,
                            facts=facts, omitted="")], rounding)


class Reader(TestCase):
    def test_scope(self):
        """A Discussion-only rule is excluded while a rule of both routes keeps its exact source."""
        outside = lines("Decisions of the trustees outside a meeting are made by a majority of the votes cast.")
        self.assertTrue(outside["majority"]["usual"])
        both = lines("Decisions of the trustees at and outside a meeting are made by a majority of the votes cast.")
        self.assertEqual(both["majority"]["value"]["threshold_base"], "VOTES_CAST")
        self.assertEqual(both["majority"]["citations"], [{"clause": 7, "scope": "BOTH"}])

    def test_body(self):
        """Neither an ambiguous heading nor a working group's or limited right grants the Board a casting vote."""
        for heading in ("Meetings", "Trustees’ meetings – procedural matters only",
                        "Meetings of the trustees’ working group", "Trustees' meetings – land transactions"):
            row = lines("The Chair has a casting vote.", heading)["casting"]
            self.assertTrue(row["usual"] or row["unclear"], heading)
        self.assertTrue(lines("The Chair has a casting vote.", section="Procedural matters only")["casting"]["unclear"])
        self.assertTrue(lines("The quorum is three.", "Meetings")["quorum"]["unclear"])

    def test_unknown_rounding(self):
        """A greater-of share waits for rounding, and the original exact fraction survives."""
        words = "The quorum is three trustees or one third of the total number of trustees, whichever is greater."
        self.assertTrue(lines(words)["quorum"]["unclear"])
        value = lines(words, rounding="UP")["quorum"]["value"]
        self.assertEqual(value["quorum_value"], 3)
        self.assertEqual(value["share"]["quorum_share_denominator"], 3)
        self.assertEqual(value["share"]["quorum_share_rounding"], "UP")

    def test_tie(self):
        """An unusual tie is visible, while a known casting clause coexists with an all-trustee majority."""
        for words in ("If the ayes and noes are equal, the Chair decides.",
                      "The Chair decides when the same number is on either side."):
            self.assertTrue(lines(words)["casting"]["unclear"])
        known = lines("Questions arising at a meeting shall be decided by a majority of those eligible to vote. "
                      "In the case of an equality of votes, the person who chairs the meeting has a second or casting vote.")
        self.assertEqual(known["majority"]["value"]["threshold_base"], "ELIGIBLE")
        self.assertEqual(known["casting"]["value"]["holder"], "LEADER")
        self.assertTrue(known["lead"]["usual"])

    def test_meanings(self):
        """The two approved readings of one vote remain distinct and no answer is invented."""
        words = "The Chair has a casting vote but not a second vote."
        self.assertTrue(lines(words)["casting"]["unclear"])
        for meaning in ("ONE_VOTE_DECIDES", "ONLY_IF_NOT_ANSWERED"):
            fact = dict(key="casting_vote", found=rules.reader.casting_vote(words)[0],
                        quote=words, confirmed=True, meaning=meaning)
            self.assertEqual(lines(words, facts=[fact])["casting"]["value"], {"holder": "CHAIR", "meaning": meaning})

    def test_review_33(self):
        """The correction reader follows an actual latest-round search beyond the first 32 threads."""
        with patch.object(review, "_thread", side_effect=lambda p, n: n), patch.object(
                rules.board_confirmation, "rounds_of", side_effect=lambda threads: threads[:33]):
            self.assertEqual(review.latest(object()), 33)

    def test_whole_terms(self):
        """Absent lines use the meeting defaults while an explicit abstention or notice is shown."""
        got = lines("Trustees may abstain. Seven days’ notice must be given.")
        self.assertIs(got["abstention"]["value"], True)
        self.assertIn("Seven", got["notice"]["value"])
        self.assertEqual(got["lead"]["value"]["order"], "VICE_CHOICE")
        self.assertTrue(got["duration"]["usual"])
        self.assertTrue(lines("A motion requires a mysterious majority.")["majority"]["unclear"])

    def test_topic_in_heading(self):
        """An unfamiliar instruction with its topic only in the heading is flagged and cannot supply a default."""
        for heading, key in (("Board quorum", "quorum"), ("Who leads Board meetings", "lead"),
                             ("Board casting vote", "casting")):
            self.assertTrue(lines("See the schedule.", heading)[key]["unclear"])

    def test_words_unknown(self):
        """A rule in words that INTEVIA does not know stops the Board, and is never taken for a silent constitution."""
        for key, words in (
                ("quorum", "No business shall be done with fewer than four trustees."),
                ("quorum", "A meeting may transact business only if three trustees attend."),
                ("quorum", "The meeting is not valid without half the trustees."),
                ("majority", "The quorum is three trustees and questions are settled by a majority of the votes cast."),
                ("majority", "Every decision needs the agreement of all the trustees."),
                ("majority", "Decisions are made by consensus."),
                ("majority", "No decision may be made if any trustee objects."),
                ("lead", "The oldest trustee shall be in the chair."),
                ("lead", "Meetings are facilitated by each trustee in turn."),
                ("casting", "In a deadlock the Chair decides.")):
            self.assertTrue(lines(words)[key]["unclear"], words)
        # The heading names the rule and the sentence speaks of something else as well.
        self.assertTrue(lines("Three trustees at a meeting, in person or by video.", "Quorum")["quorum"]["unclear"])
        self.assertTrue(lines("The longest serving trustee, with ten days’ notice.", "Who chairs")["lead"]["unclear"])

    def test_words_left(self):
        """A clause about meetings that is not recognised, or was left out of the copy, is named beside the usual rule."""
        self.assertEqual(lines("The trustees must hold at least two meetings each year.")["quorum"]["unread"], [7])
        left_out = rules.read([dict(id=9, words="The quorum is five trustees.", heading="Quorum", section="", facts=[],
                                    omitted="An old clause")])
        self.assertTrue(left_out["quorum"]["usual"])
        self.assertEqual(left_out["quorum"]["unread"], [9])
        source = {"clauses": [dict(id=9, words="The quorum is five trustees.", heading="Quorum", section="", facts=[],
                                   omitted="An old clause")]}
        with patch.object(rules.models.MeetingRule, "objects") as none:
            none.filter.return_value.select_related.return_value.order_by.return_value = []
            self.assertIn("Read the clauses", rules._current(None, source)["quorum"]["warning"])

    def test_words_elsewhere(self):
        """Everyday clauses about other things do not stop a vote."""
        for words in ("The Chair or any two trustees may call a meeting on seven days’ notice.",
                      "A resolution in writing agreed by all of the trustees shall be as valid as if passed at a meeting.",
                      "A document is signed by at least two of the trustees.",
                      "All trustees present at a meeting must act in the interest of the charity.",
                      "If fewer than three trustees remain, they may act only to call a meeting."):
            for key in ("quorum", "majority"):
                self.assertFalse(lines(words)[key]["unclear"], (key, words))
