"""Read a Board's numbers where the trustee reads them, before and after the close."""

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, vote_tests as words, vote_words
from core.discussion_pages import _result_context
from src.intevia.services import cq
from tests import test_board_discussion_count as counted
from tests.test_board_discussion_audience import fixture_membership_state
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import path, FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class TrusteeVotePages(TransactionTestCase):
    """Use the real writer, screens and stored result without substituting the count."""

    board = counted.BoardDiscussionCountTests.board
    topic = counted.BoardDiscussionCountTests.topic
    begin = counted.BoardDiscussionCountTests.begin
    answer = counted.BoardDiscussionCountTests.answer
    close = counted.BoardDiscussionCountTests.close
    results = counted.BoardDiscussionCountTests.results

    def start(self, *, clear=None, conflicts=(), **settings):
        """Read as a trustee who can open both the Topic and the result."""
        self.lo, scope, self.people, self.circle = self.board(clarity_on=clear is not None, **settings)
        self.journey, self.ballot = self.begin(scope, self.people, self.circle, clear=clear, conflicts=conflicts)
        self.url = path(self.lo, self.circle, self.journey["thread_uuid"])
        self.client = signed_in(self.people[1])

    def finish(self, choices):
        """Read the recorded outcome on its own URL, not a calculation in the test."""
        self.answer(self.journey, self.ballot, self.people[:len(choices)], choices)
        self.close(self.journey, self.ballot)
        result, = self.results(self.journey)
        # Advancing past the deadline can also expire the reader’s session.
        self.client = signed_in(self.people[1])
        return self.client.get(reverse("discussion_result", args=(self.lo.organism_id, self.circle.circle_uuid,
                                                                 self.journey["thread_uuid"], result["act_uuid"])))

    def test_no_replies_on_the_topic_and_the_result(self):
        """The stored tie must not tell readers that two sides voted when neither did."""
        self.start(size=3)
        with patch("core.voting_rules.casting_note", return_value="Read the casting vote clause."):
            result = self.finish([])
            topic = self.client.get(self.url)
        self.assertEqual(self.results(self.journey)[0]["facts"]["count"]["kind"], "NOT_QUALIFIED_TIE")
        for page in (result, topic):
            with self.subTest(page=page.request["PATH_INFO"]):
                self.assertContains(page, "Nobody eligible at the close answered.")
                self.assertContains(page, "Not carried")
                self.assertNotContains(page, "tied")
                self.assertNotContains(page, "casting vote")

    def test_the_only_answer_came_from_a_trustee_who_left(self):
        """A lost seat removes an answer from the count, not from history."""
        self.start(size=4)
        self.answer(self.journey, self.ballot, self.people[-1:], ["QUALIFIED"])
        counted.BoardDiscussionCountTests.leave_seat(self, self.lo, self.people[-1])
        live = self.client.get(self.url)
        with self.subTest(stage="open"):
            self.assertNotContains(live, "Nobody has answered yet.")
            self.assertContains(live, "Nobody currently eligible has answered.")
        result = self.finish([])
        count = self.results(self.journey)[0]["facts"]["count"]
        self.assertEqual((count["eligible"], count["participated"]), (3, 0))
        for page in (result, self.client.get(self.url)):
            with self.subTest(stage=page.request["PATH_INFO"]):
                self.assertNotContains(page, "Nobody answered.")
                self.assertContains(page, "Nobody eligible at the close answered.")
                self.assertContains(page, "Not carried")

    def test_everyone_steps_out_after_the_ballot_opens(self):
        """If nobody could answer by the close, the record must not call their absence silence."""
        self.start(size=3)
        for person in self.people:
            cq.declare_conflict(**(self.journey | {"credential": person.credential}),
                                basis="Interest in the proposal", request_uuid=uuid4())
        result = self.finish([])
        count = self.results(self.journey)[0]["facts"]["count"]
        self.assertEqual((count["kind"], count["board_total"], count["eligible"]), ("NOT_QUALIFIED_TIE", 3, 0))
        for page in (result, self.client.get(self.url)):
            with self.subTest(page=page.request["PATH_INFO"]):
                self.assertContains(page, "Nobody could vote at the close.")
                self.assertContains(page, "None of the 3 could vote.")
                self.assertNotContains(page, "Nobody eligible at the close answered.")
                self.assertNotContains(page, "tied")

    def test_five_clear_of_nine_still_need_five_to_take_part(self):
        """Three answers cannot satisfy a majority of nine even if only five can answer."""
        self.start(clear=range(1, 5), changes={"quorum_form": "MAJORITY"})
        self.answer(self.journey, self.ballot, self.people[:3], ["QUALIFIED"] * 3)
        page = self.client.get(self.url)
        self.assertContains(page, "5 can vote and 4 cannot.")
        self.assertContains(page, "At least 5 trustees must take part.")
        self.assertContains(page, "2 more must answer to meet the minimum.")
        self.assertNotContains(page, "Enough have taken part")
        self.assertEqual(cq.board_topic_vote(**self.journey)["ballot"]["required"], 5)

    def test_default_counts_all_nine_and_totals_only_stays_anonymous(self):
        """Only the five clear trustees can vote, but they must all agree and the result names nobody."""
        self.start(clear=range(1, 5), beta=True, changes={"reporting": "TOTALS_ONLY"})
        page = self.client.get(self.url)
        self.assertContains(page, "5 of the 9 trustees must vote for the proposal.")
        self.assertContains(page, "counts in the total at the close but cannot vote")
        self.assertNotContains(page, "must take part")
        result = self.finish(["QUALIFIED"] * 5)
        self.assertContains(result, "9 trustees were in office when voting closed.")
        self.assertContains(result, "5 could vote and 4 could not.")
        self.assertContains(result, "5 votes for were needed out of 9 trustees.")
        self.assertContains(result, "Carried")
        self.assertNotContains(result, "eligible members")
        self.assertNotContains(result, "vote-names")
        self.assertNotContains(result, "No minimum")
        for person in self.people[2:]:
            self.assertNotContains(result, person.display_name)
        topic = self.client.get(self.url)
        self.assertContains(topic, "5 votes for were needed out of 9 trustees.")
        self.assertNotContains(topic, "0 required.")

    def test_three_in_office_and_two_allowed_to_answer_can_carry(self):
        """The Board minimum checks seats and must not hide the rule when one trustee steps out."""
        self.start(size=3, conflicts=(2,))
        page = self.client.get(self.url)
        self.assertContains(page, "2 can vote and 1 cannot.")
        self.assertContains(page, "2 of the 3 trustees must vote for the proposal.")
        self.assertNotContains(page, "cannot be carried")
        self.assertContains(self.finish(["QUALIFIED"] * 2), "2 votes for were needed out of 3 trustees.")

    def test_a_conflict_and_suspension_leave_seven_and_then_only_four(self):
        """The warning follows who can still vote without reading how anyone answered."""
        self.start(conflicts=(8,))
        for i in (7, 6, 5, 4):
            fixture_membership_state(self.lo, self.people[0], self.people[i], models.OrganismMembership.State.SUSPENDED)
            if i == 7:
                page = self.client.get(self.url)
                self.assertContains(page, "7 can vote and 2 cannot.")
                self.assertNotContains(page, "cannot be carried")
        page = self.client.get(self.url)
        self.assertContains(page, "The proposal cannot be carried as things stand")
        self.assertContains(page, "Only 4 trustees can vote, but 5 votes for are needed.")

    def test_six_required_blocks_five_votes_for(self):
        """A real minimum is still tested before the majority and explained on the result."""
        self.start(changes={"quorum_form": "ABSOLUTE", "quorum_value": 6})
        result = self.finish(["QUALIFIED"] * 5)
        self.assertContains(result, "5 took part and 6 were needed.")
        self.assertContains(result, "The majority was not tested")
        self.assertContains(result, "5 votes for were needed out of 9 trustees.")

    def test_old_board_ballot_keeps_the_original_words(self):
        """An earlier ballot has no marker even when it belongs to the same Governance Circle."""
        with counted.legacy_opening():
            self.start(size=3)
        page = self.client.get(self.url)
        self.assertContains(page, "Majority: more than half of the For and Against answers are For.")
        self.assertNotContains(page, "trustees are in office now")
        self.assertContains(self.finish(["QUALIFIED"] * 3), "3 of 3 eligible Board members took part")


class TrusteeSentences(SimpleTestCase):
    """Cover thresholds and retained words without a database for the arithmetic examples."""

    def test_fraction_and_separate_minimum_each_have_their_own_warning(self):
        """A two-thirds rule rounds up while an independent minimum can be higher still."""
        rule = dict(total="SEATED_AT_CLOSE", threshold="FRACTION", numerator=2, denominator=3, threshold_base="ELIGIBLE")
        ballot = dict(rule=rule, board_total=8, eligible=5, answered=1, required=0)
        self.assertIn("6 votes for are needed", words.board_open_words(ballot)["warning"])
        self.assertIn("7 must take part", words.board_open_words(dict(ballot, eligible=6, required=7))["warning"])
        self.assertEqual(words.vote_rule_rows(5, 0, rule, board_total=8)[0]["text"], "6 of the 8 trustees must vote for the proposal.")

    def test_the_members_and_committee_keep_their_own_rules(self):
        """A ballot without a seated total must never borrow the Board's wording."""
        for label in ("members", "committee members"):
            with self.subTest(label=label):
                rule = dict(threshold_base="VOTES_CAST", threshold="MAJORITY")
                rows = words.vote_rule_rows(5, 3, rule, label)
                self.assertEqual(rows[0]["text"], f"Participation: at least 3 of the 5 eligible {label} take part.")
                self.assertEqual(rows[1]["text"], "Majority: more than half of the For and Against answers are For.")

    def test_a_true_election_has_no_board_summary(self):
        """The election retains its own outcome and never shows the ordinary majority test."""
        context = _result_context(dict(event_kind="ELECTION", ballot="one", count={"kind": "QUALIFIED"},
                                       effective_at=datetime(2026, 12, 28, 14, tzinfo=timezone.utc)))
        self.assertIsNone(context["tests"])
        self.assertIsNone(context["trustees"])
        self.assertIsNone(context["outcome_word"])

    def test_a_tie_and_a_lost_majority_have_different_explanations(self):
        """Neither outcome invents a participation test just because the total is nine."""
        rule = {"total": "SEATED_AT_CLOSE", "threshold_base": "ELIGIBLE", "threshold": "MAJORITY"}
        count = dict(board_total=9, eligible=9, qualified=4, not_qualified=4, required=0, participated=8)
        tied, = words.result_tests(dict(count, kind=words.TIE), rule)
        lost, = words.result_tests(dict(count, kind=words.NOT_CARRIED, not_qualified=3, participated=7), rule)
        self.assertIn("tied at 4 for and 4 against", tied["text"])
        self.assertEqual(lost["state"], "not_met")
        self.assertIn("4 voted for", lost["text"])

    def test_a_board_clause_does_not_borrow_the_members_minimum(self):
        """A share for the Board uses seated trustees while members keep the ordinary floor."""
        from core import voting_rules
        values = dict(voting_rules.USUAL_VALUES, quorum_form="PERCENT", quorum_value=60)
        self.assertIn("60% of all trustees in office", vote_words._rule_words(values, "take_part", "trustees"))
        self.assertIn("minimum of 3", vote_words._rule_words(values, "take_part", "members"))
        motion = vote_words._settings({"changes": {"quorum_form": "PERCENT", "quorum_value": 60}},
                                      "Fennimere Meadow Trust", board="board")
        self.assertIn("60% of all trustees in office", motion)
        self.assertIn("60% of those who may vote, with a minimum of 3 people", motion)

    def test_a_repeated_percentage_names_the_people_it_is_counted_from(self):
        """A repeat must not suggest that the Board and the members count the same people."""
        from core import voting_rules, voting_rules_page as page

        choices = dict(quorum_form="PERCENT", quorum_value=60, threshold_base="ELIGIBLE")
        settings = dict(voting_rules.USUAL_VALUES, **choices)
        lines = page._receipt_lines(settings, choices)
        self.assertEqual([value for _, value in lines], [
            "At least 60% of all trustees in office when the vote closes",
            "At least 60% of those who may vote",
            "All trustees in office when the vote closes",
            "Everyone who may vote",
        ])
        self.assertEqual(page._receipt_lines(settings, {"enabled": True}), [("Voting", "Switched on")])
        settings.update(quorum_form="MAJORITY", quorum_value=None)
        self.assertIn("More than half of all trustees", page._receipt_lines(settings, choices)[0][1])
