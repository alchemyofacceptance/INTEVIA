"""Read the public words without changing a result or choosing a rule for anyone."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from core import discussion_pages, discussion_forms, discussion_vote, education_messages, vote_tests, voting_rules, voting_rules_check
from src.intevia.services import cq_reads, decision_words

MINIMUM = "A Board vote needs at least 3 trustees in office and at least 1 who can vote."
MAJORITY = "More than half of all trustees in office when the vote closes"


class BoardWords(SimpleTestCase):
    def test_an_empty_count_is_not_a_contest(self):
        """Distinguish no access, silence, abstention and a real tie from the closing figures."""
        rule = dict(total="SEATED_AT_CLOSE", threshold_base="ELIGIBLE", threshold="MAJORITY")
        for eligible, answers, yes, sentence in (
            (0, 0, 0, "Nobody could vote at the close."), (9, 0, 0, "Nobody eligible at the close answered."),
            (9, 2, 0, "No votes for or against counted at the close."), (9, 2, 1, "The vote was tied at 1 for and 1 against."),
        ):
            with self.subTest(eligible=eligible, answers=answers, yes=yes):
                count = dict(kind=vote_tests.TIE, board_total=9, eligible=eligible, participated=answers,
                             qualified=yes, not_qualified=yes, abstained=answers-2*yes, required=0)
                row, = vote_tests.result_tests(count, rule)
                self.assertEqual(row["text"], sentence)
                post = cq_reads._present(dict(count=count.copy(), ballot="vote", board_rule=rule,
                                              invalid_provisions=None, reporting_rule={"value": "TOTALS_ONLY"}, participants=[]))
                self.assertEqual(post["count"], count)
                self.assertIn("The vote was tied." if yes else sentence, post["markdown"])
                if not eligible:
                    self.assertIn("None of the 9 could vote.", post["markdown"])

    def test_only_a_released_real_tie_gets_the_casting_vote_note(self):
        """A hidden post cannot supply counts and a zero tie cannot invite a casting vote."""
        for hidden, yes in ((True, 1), (False, 0), (False, 1)):
            vote = dict(phase="RESULT", body_kind="BOARD", outcome=vote_tests.TIE, ballot_uuid="ballot")
            vote["line"] = discussion_vote.vote_line(vote)
            count = dict(kind=vote_tests.TIE, board_total=3, eligible=3, qualified=yes, not_qualified=yes,
                         participated=2 * yes)
            post = dict(hidden=hidden, ballot="ballot", post_type="GROUP_GAZE", count=count)
            with patch.object(discussion_vote, "casting_note", return_value="Casting vote") as note:
                discussion_pages._closed_vote_ring(dict(board_org="org", posts=[post], vote=vote))
            self.assertEqual(note.called, bool(yes and not hidden))
            self.assertEqual("tied" in vote["line"], bool(yes and not hidden))
            self.assertEqual("Nobody eligible at the close answered." in vote["line"], not yes and not hidden)

    def test_only_board_refusals_describe_seats(self):
        """A committee or membership vote still needs three eligible voters."""
        request = SimpleNamespace(resolver_match=SimpleNamespace(url_name="discussion_prepare"), method="POST")
        for board in (False, True):
            with patch.object(discussion_forms, "render") as render, patch.object(discussion_forms, "reader_help"):
                discussion_forms.refusal(request, "CQ_THREE", {"governance_board": board})
                self.assertEqual(render.call_args.args[2]["why"], MINIMUM if board else
                                 "At least three eligible members are needed to open the vote.")

    def test_education_refers_to_the_body_deciding(self):
        """The same course proposal refusal must make sense in either Circle."""
        for board in (False, True):
            circle = {"kind": "GOVERNANCE" if board else "GENERIC"}
            page = Mock(task="visibility", course=None, context={"actions": [], "circle": circle})
            education_messages.recovery(page, SimpleNamespace(code="CQ_THREE"))
            self.assertEqual(page.page.call_args.kwargs["error"][1], MINIMUM if board else "Fewer than three eligible voters remain.")

    def test_a_board_losing_its_third_seat_is_not_a_loss_of_eligible_members(self):
        """An opened ballot keeps the closing count and the reason it could not decide."""
        kind = "NO_DECISION_FEWER_THAN_THREE"
        vote = dict(phase="RESULT", ballot_uuid="ballot", body_kind="BOARD", outcome=kind)
        vote["line"] = discussion_vote.vote_line(vote)
        post = dict(hidden=False, ballot="ballot", post_type="GROUP_GAZE",
                    count=dict(kind=kind, board_total=2, eligible=2, qualified=0, not_qualified=0))
        discussion_pages._closed_vote_ring(dict(vote=vote, posts=[post]))
        self.assertIn("fewer than 3 trustees in office", vote["line"])
        self.assertNotIn("eligible members", vote["line"])

    def test_no_ballot_and_recorded_reason_agree(self):
        """Closed Topics and old reasons need the Board rule only on Board decisions."""
        vote = dict(phase="RESULT", head_operation="NO_BALLOT", outcome="NO_DECISION_FEWER_THAN_THREE")
        self.assertIn("Fewer than three eligible voters remained", discussion_vote.vote_line(dict(vote, body_kind="COMMITTEE")))
        self.assertIn(MINIMUM.rstrip("."), discussion_vote.vote_line(dict(vote, body_kind="BOARD")))
        election = dict(vote, body_kind="BOARD", election=True)
        self.assertIn("Fewer than three eligible voters remained", discussion_vote.vote_line(election))
        self.assertIn(MINIMUM.rstrip("."), discussion_vote.vote_line(dict(election, board_confirmation=True)))
        for reason in ("CQ_THREE", "Fewer than three eligible members remain. Voting cannot open."):
            self.assertEqual(decision_words.vote_reason(reason, board=True), MINIMUM)
            self.assertEqual(decision_words.vote_reason(reason), "Fewer than three eligible members remain. Voting cannot open.")

    def test_majority_and_percentage_include_trustees_with_a_conflict(self):
        """A seated minimum must never shrink to those with permission to answer."""
        for form, expected in (("MAJORITY", MAJORITY), ("PERCENT", "At least 60% of all trustees in office when the vote closes")):
            rule = dict(quorum_form=form, quorum_value=60 if form == "PERCENT" else None)
            self.assertEqual(voting_rules.rule_words("take_part", rule, "trustees"), expected)
            self.assertIn("those who may vote", voting_rules.rule_words("take_part", rule, "members"))
            entry = dict(body="BOARD", value=rule, clause="7", where="BOTH", said="Quorum")
            self.assertEqual(voting_rules.lines({"found": {("BOARD", "take_part"): entry}})[0]["words"], expected)

    def test_the_clause_on_a_refused_switch_says_who_counts(self):
        """The explanation of a refused switch must use the same people as the proposed rule."""
        law = dict(body="board", decision="ALL_DECISIONS", setting="CQPT", provision="12",
                   value={"quorum_form": "MAJORITY", "quorum_value": None})
        base = dict(law, setting="BASE", value={"threshold_base": "ELIGIBLE"})
        patch_sent = {"provisions": [law, base, dict(law, body="LO")]}
        minimum, basis, members = voting_rules.sent_words(patch_sent, "board")
        self.assertIn(MAJORITY.lower(), minimum)
        self.assertIn("all trustees in office when the vote closes", basis)
        self.assertIn("more than half of those who may vote", members)

    def test_without_a_settings_record_the_check_still_shows_the_board_default(self):
        """A stored usual-rule marker is not a choice to use the votes cast."""
        keys = [("BOARD", "carried"), ("BOARD", "take_part"), ("MEMBERS", "carried")]
        made = {k: dict(clauses=[], rule=voting_rules.usual_rule(k[1]), found=False, ask="", read=None,
                        read_clause=None, ask_whose=False) for k in keys}
        with patch.multiple(voting_rules, **{name: Mock(return_value=value) for name, value in (
                ("_newest", {}), ("suggested", made), ("checked", {}), ("waiting", {}), ("clauses_to_name", []),
                ("bodies_of", ("BOARD", "MEMBERS")), ("required", keys))}):
            board, minimum, members = voting_rules_check.cards(None)
        self.assertIn("all the trustees", board["words"])
        self.assertEqual(board["rule"]["threshold_base"], "VOTES_CAST")
        self.assertIn("votes cast", members["words"])
        self.assertEqual(minimum["words"], "No separate minimum for taking part")
        self.assertEqual(dict(minimum["take_part_options"])["MAJORITY"], MAJORITY)
        self.assertEqual(dict(board["base_options"])["VOTES_CAST"], "The votes cast")

    def test_the_result_page_names_the_wording_by_whether_a_vote_opened(self):
        """Where no vote opened nobody voted on the words, so the page says what they were at closure, as the Topic does."""
        for ballot, kind, heading in (
            (None, "NO_DECISION_OPEN_QUESTION", "Wording at closure"),
            (None, "NO_DECISION_CLARITY_THRESHOLD", "Wording at closure"),
            (None, "NO_DECISION_COORDINATOR_CLOSED", "Wording at closure"),
            ("ballot", vote_tests.INSUFFICIENT, "Wording voted on"), ("ballot", vote_tests.TIE, "Wording decided"),
        ):
            with self.subTest(kind=kind):
                now = datetime(2026, 12, 28, 14, tzinfo=timezone.utc)
                record = dict(ballot=ballot, count=dict(kind=kind, eligible=3, participated=0, required=0, qualified=0,
                                                        not_qualified=0), effective_at=now, recorded_at=now)
                self.assertEqual(discussion_pages._result_context(record)["wording_heading"], heading)
