"""A current question holds a new Board decision, but not every body's vote."""

from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands, cq, cq_reads, discussion, discussion_posts
from tests import committee_support as committees, cq_authority_support as boards
from tests import discussion_support, election_support as elections
from tests import test_board_discussion_count as count_support
from tests import test_cq_clarity as clarity
from tests import test_election_mandates as mandates
from tests import test_law_acts as laws


class BoardClarityQuestionsTests(TransactionTestCase):
    """Exercise real Suggestion commands and their durable decisions."""

    topic = clarity.CQClarityTests.topic
    facts = count_support.BoardDiscussionCountTests.facts
    answer = count_support.BoardDiscussionCountTests.answer
    results = count_support.BoardDiscussionCountTests.results
    close = count_support.BoardDiscussionCountTests.close

    def seated(self, size=4, changes=None, offering="FREE", chair=False):
        """Seat trustees before activation, with the founder as lawful stand-in."""
        lo, founder = laws.ordinary_birth(offering_choice=offering, board_seats=size)
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in range(1, size)]
        scope = {"credential": founder.credential, "organism_uuid": lo.organism_id}
        if chair:
            boards.appoint_board_chairs(lo, founder, people[1])
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(),
                           changes={"enabled": True, "clarity_stage": True, **(changes or {})})
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        return lo, scope | {"circle_uuid": board.circle_uuid}, people, board

    def start(self, scope, *, attachment=None):
        """Keep the exact current wording and initiate/prepare receipts."""
        journey, _, post = self.topic(scope, title="Fennimere Meadow Trust: open the hall",
                                      markdown=attachment["text"] if attachment else "Open the hall on Saturdays.")
        kwargs = {"attachment": attachment} if attachment else {}
        start = cq.put_forward(**journey, version_uuid=post["version"], request_uuid=uuid4(), **kwargs)
        window = cq.mark_prepared(**journey, request_uuid=uuid4())
        return journey, post["version"], start, window

    def confirm(self, journey, version, *people):
        """Send one confirmation per trustee, with their own authority."""
        for person in people:
            cq.confirm_clarity(**(journey | {"credential": person.credential}),
                               version_uuid=version, request_uuid=uuid4())

    def question(self, journey, version, person):
        """Raise a question against the version being reviewed."""
        return cq.raise_clarity_question(**(journey | {"credential": person.credential}),
                                         version_uuid=version, request_uuid=uuid4())

    def conflict(self, journey, person):
        """A conflict changes eligibility, but never ends a seat."""
        cq.declare_conflict(**(journey | {"credential": person.credential}),
                            basis="I have an interest in this proposal.", request_uuid=uuid4())

    def status(self, journey, expected):
        """Check the actual phase, not whether a button is displayed."""
        state = cq.phase(**journey) if expected == "CLARITY" else cq_reads.vote_status(**journey)
        self.assertEqual(state["phase"], expected)
        return state

    def no_ballot(self, journey, kind):
        """Require the durable no-vote decision and absence of any ballot."""
        state = self.status(journey, "RESULT")
        self.assertIsNone(state["ballot"])
        self.assertEqual(state["result"]["count"]["kind"], kind)
        self.assertEqual(discussion._rows(
            """SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s
            AND operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')""", [journey["thread_uuid"]]), [])
        return self.facts(state["result_uuid"])

    def test_question_refuses_proceed_and_timeout_does_not_open_a_ballot(self):
        """Three clear of four cannot override the fourth's unanswered question without an extension."""
        _, scope, people, _ = self.seated()
        journey, version, start, window = self.start(scope)
        self.assertEqual(self.facts(start)["board_clarity_rule"], "SEATED_QUESTIONS")
        self.question(journey, version, people[3])
        self.confirm(journey, version, *people[1:3])
        with clarity.elapsed_clarity(window, response_due=False):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.finish_clarity(**journey, request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_OPEN_QUESTION")
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])

        facts = self.no_ballot(journey, "NO_DECISION_OPEN_QUESTION")
        self.check_responses(facts, people, ["AUTHOR_CLEAR", "CONFIRMED", "CONFIRMED", "QUESTION_UNCONFIRMED"])
        self.assertEqual(len(facts["open_questions"]), 1)

    def test_last_confirmation_resolves_question_and_opens_early(self):
        """A pending final confirmation must resolve its own earlier question in the same act."""
        _, scope, people, _ = self.seated()
        journey, version, _, _ = self.start(scope)
        self.question(journey, version, people[3])
        self.confirm(journey, version, *people[1:3])
        self.status(journey, "CLARITY")
        self.confirm(journey, version, people[3])
        ballot = self.status(journey, "VOTING")["ballot"]
        facts = self.facts(ballot)
        self.assertEqual(len(facts["roster"]), 4)
        self.check_responses(facts, people, ["AUTHOR_CLEAR"] + ["CONFIRMED"] * 3)
        self.assertEqual(facts["open_questions"], [])

    def test_conflicts_cannot_make_two_of_five_clear_enough(self):
        """The last conflict must not cause an automatic opening below the seated majority."""
        _, scope, people, _ = self.seated(size=5)
        journey, version, _, window = self.start(scope)
        self.confirm(journey, version, people[1])
        for person in people[2:]:
            self.conflict(journey, person)
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=False):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.finish_clarity(**journey, request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_CDPT")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        facts = self.no_ballot(journey, "NO_DECISION_CLARITY_THRESHOLD")
        self.assertEqual((facts["count"]["clarity_board_total"], facts["count"]["clarity_required"],
                          facts["count"]["clarity_confirmed"], facts["count"]["clarity_eligible"]), (5, 3, 2, 2))

    def test_chosen_percentage_counts_the_seats(self):
        """A chosen 75 percent requires four of five even if two have conflicts."""
        _, scope, people, _ = self.seated(size=5, changes={"cdpt_percent": 75})
        journey, version, _, window = self.start(scope)
        self.confirm(journey, version, *people[1:3])
        for person in people[3:]:
            self.conflict(journey, person)
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        facts = self.no_ballot(journey, "NO_DECISION_CLARITY_THRESHOLD")
        self.assertEqual((facts["count"]["clarity_board_total"], facts["count"]["clarity_required"],
                          facts["count"]["clarity_confirmed"], facts["count"]["clarity_eligible"]), (5, 4, 3, 3))

    def test_recused_questioner_cannot_bypass_the_hold(self):
        """A conflict cannot erase a current question while the trustee still holds a seat."""
        _, scope, people, _ = self.seated()
        journey, version, _, window = self.start(scope)
        self.question(journey, version, people[3])
        self.confirm(journey, version, *people[1:3])
        self.conflict(journey, people[3])
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        facts = self.no_ballot(journey, "NO_DECISION_OPEN_QUESTION")
        self.check_responses(facts, people, ["AUTHOR_CLEAR", "CONFIRMED", "CONFIRMED", "QUESTION_UNCONFIRMED"])

    def unchanged_question_road(self, journey, version, start, window, people):
        """Outside Board decisions, three of four still open automatically with an open question."""
        self.assertNotIn("board_clarity_rule", self.facts(start))
        self.question(journey, version, people[3])
        self.confirm(journey, version, *people[1:3])
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=journey["credential"])
        ballot = self.status(journey, "VOTING")["ballot"]
        opened = self.facts(ballot)
        self.assertEqual(len(opened["roster"]), 3)
        self.assertNotIn("clarity_board_total", self.facts(opened["pre_vote_act"]))
        return opened

    def test_members_keep_their_existing_question_rule(self):
        """A vote by the members has no Board Clarity marker and still opens on its usual threshold."""
        lo, scope, people, _ = boards.ordinary(4)
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True})
        self.unchanged_question_road(*self.start(scope), people)

    def test_other_circle_keeps_its_existing_question_rule(self):
        """An independent Circle coordinator and its three peers keep the existing procedure."""
        lo, founder = laws.ordinary_birth(offering_choice="FREE")
        general = {"credential": founder.credential, "organism_uuid": lo.organism_id}
        cq.change_settings(**general, predecessor=None, request_uuid=uuid4(), changes={"enabled": True})
        circle, leader = discussion_support.independent_circle(lo, founder)
        local = general | {"circle_uuid": circle.circle_uuid, "credential": leader.credential}
        people = [leader] + [laws.add_member(lo) for _ in range(3)]
        for person in people[1:]:
            committees.join(local, circle, person)
        self.unchanged_question_road(*self.start(local), people)

    def test_mandated_committee_keeps_its_existing_question_rule(self):
        """A real mandated committee is not converted to the Board Clarity procedure."""
        lo, scope, people, _ = self.seated(offering="COMPLIMENTARY_BETA")
        founder = people[0]
        general = {k: v for k, v in scope.items() if k != "circle_uuid"}
        committee = mandates.ElectionMandateTests.committee(self, general)
        for person in people[1:]:
            committees.join(general, committee, person)
        instrument, _ = committees.mandate(
            lo, founder, committee, "1", kind="AD_HOC", task="Review reserves",
            completion_body="GOVERNANCE", publisher=committees.first_version)
        journey, version, _, _ = self.start(scope, attachment=instrument)
        self.confirm(journey, version, *people[1:])
        ballot = self.status(journey, "VOTING")["ballot"]
        self.answer(journey, ballot, people, ["QUALIFIED"] * 4)
        self.close(journey, ballot)
        # A meeting-only rule for the trustees cannot close this separate vote.
        models.VotingRuleCheck.objects.create(living_organism=lo, body="BOARD", line="outside",
                                              checked_by=founder, rule={"answer": "NO"}, clause_number="18(b)")
        local = general | {"circle_uuid": committee.circle_uuid}
        self.unchanged_question_road(*self.start(local), people)

    def test_true_election_keeps_its_existing_question_rule(self):
        """A real office election on a Board is not marked as a Board decision at initiation."""
        rule = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
        lo, founder, scope, board, citation = elections.owner(seats=4, elected=(), rules=rule, voting=False)
        definition = elections.define_office(lo, founder, "CHAIR", "GOVERNANCE", "Chair", citation,
                                             board_members=True)
        people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in range(1, 4)]
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True})
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(lo, board, founder, people[1])
        # A meeting-only rule for the trustees cannot close this separate vote.
        models.VotingRuleCheck.objects.create(living_organism=lo, body="BOARD", line="outside",
                                              checked_by=founder, rule={"answer": "NO"}, clause_number="18(b)")
        assignment = elections.office_proposal(lo, founder, people[2], definition, self_proposed=True)
        local = scope | {"circle_uuid": board.circle_uuid, "credential": people[1].credential}
        journey = elections.call(self, local, citation, provision="Chair", place="CHAIR")
        elections.nominate(journey, people[2], assignment=assignment.assignment_uuid)
        start, = discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'",
                                 [journey["thread_uuid"]])
        # End the existing nomination/preparation window on its own rule.
        with clarity.elapsed_clarity(start["act_uuid"], response_due=False):
            cq.catch_up(credential=local["credential"])
        state = cq.phase(**journey)
        self.assertEqual(state["phase"], "CLARITY")
        actual_window, = discussion._rows("SELECT act_uuid FROM public.cq_phases WHERE thread_uuid=%s",
                                         [journey["thread_uuid"]])
        opened = self.unchanged_question_road(journey, state["version"], start["act_uuid"],
                                             actual_window["act_uuid"], [people[1], people[0], people[2], people[3]])
        self.assertEqual(opened["event_kind"], "ELECTION")

    def test_a_suggestion_started_before_the_rule_keeps_its_old_clarity(self):
        """Create a genuine pre-rule start without changing an act, then use the new writer."""
        _, scope, people, _ = self.seated()
        signature = "public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)"
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
            original, = cursor.fetchone()
            anchor = "IF public.cq_board_vote(p_board,p_thread)"
            self.assertEqual(original.count(anchor), 1)
            cursor.execute(original.replace(anchor, "IF false AND public.cq_board_vote(p_board,p_thread)"))
        try:
            journey, version, start, window = self.start(scope)
        finally:
            with connection.cursor() as cursor:
                cursor.execute(original)
        self.unchanged_question_road(journey, version, start, window, people)


    def check_responses(self, facts, people, expected):
        """The closing/opening act itself names the exact people by their stable identity references."""
        record = {entry["member"]["person"]: (entry["identity"], entry["response"])
                  for entry in facts["responses"]}
        self.assertEqual(len(facts["responses"]), len(people))
        self.assertEqual(record, {person.pk: (str(person.identity_id), response)
                                  for person, response in zip(people, expected, strict=True)})

    def test_nine_trustees_one_extension_then_five_for_carry(self):
        """The Chair cannot skip an open question; after one extension, and no second, exactly five clear trustees can carry."""
        _, scope, people, _ = self.seated(size=9, chair=True)
        journey, version, _, window = self.start(scope)
        chair = journey | {"credential": people[1].credential}
        question = self.question(journey, version, people[5])
        self.confirm(journey, version, *people[1:5])
        with clarity.elapsed_clarity(window, response_due=False):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.finish_clarity(**chair, request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_OPEN_QUESTION")
            extension = cq.extend_clarity(**chair, request_uuid=uuid4())
        self.status(journey, "CLARITY")
        with self.assertRaises(cq.CQRefused) as denied:
            cq.finish_clarity(**chair, request_uuid=uuid4())
        self.assertEqual(denied.exception.code, "CQ_OPEN_QUESTION")
        with clarity.elapsed_clarity(extension, response_due=False):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.extend_clarity(**chair, request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_EXTENDED_ONCE")
            ballot = cq.finish_clarity(**chair, request_uuid=uuid4())
        self.assertEqual(self.status(journey, "VOTING")["ballot"], ballot)
        facts = self.facts(ballot)
        self.assertEqual((facts["clarity_board_total"], facts["clarity_required"]), (9, 5))
        self.check_responses(facts, people, ["AUTHOR_CLEAR"] + ["CONFIRMED"] * 4
                             + ["QUESTION_UNCONFIRMED"] + ["NO_CONFIRMATION"] * 3)
        self.assertEqual([item["question"] for item in facts["open_questions"]], [str(question)])
        self.assertEqual({r["person"] for r in facts["roster"]}, {p.pk for p in people[:5]})
        for person in people[5:]:
            with self.assertRaises(cq.CQRefused) as denied:
                self.answer(journey, ballot, [person], ["QUALIFIED"])
            self.assertEqual(denied.exception.code, "CQ_SAT_OUT")
        self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 5)
        result = self.close(journey, ballot)
        self.assertEqual((result["count"]["kind"], result["count"]["board_total"],
                          result["count"]["qualified"], result["count"]["eligible"]),
                         ("QUALIFIED", 9, 5, 5))

    def test_four_of_nine_clear_ends_without_a_vote(self):
        """Even when conflicts leave only six eligible, four clear of nine cannot open voting."""
        _, scope, people, _ = self.seated(size=9, chair=True)
        journey, version, _, window = self.start(scope)
        for person in people[6:]:
            self.conflict(journey, person)
        self.confirm(journey, version, *people[1:4])
        with clarity.elapsed_clarity(window, response_due=False):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.finish_clarity(**(journey | {"credential": people[1].credential}), request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_CDPT")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        facts = self.no_ballot(journey, "NO_DECISION_CLARITY_THRESHOLD")
        self.assertEqual((facts["count"]["clarity_board_total"], facts["count"]["clarity_eligible"],
                          facts["count"]["clarity_confirmed"], facts["count"]["clarity_required"]), (9, 6, 4, 5))
        self.check_responses(facts, people, ["AUTHOR_CLEAR"] + ["CONFIRMED"] * 3
                             + ["NO_CONFIRMATION"] * 2 + ["NOT_ELIGIBLE"] * 3)
        self.assertIn("The stage required 5 of 9 trustees to be clear.",
                      cq_reads.vote_status(**journey)["result"]["markdown"])

    def test_two_clear_of_three_and_one_silent_open_and_carry(self):
        """A silent third trustee sits out, without stopping two clear trustees from deciding."""
        _, scope, people, _ = self.seated(size=3)
        journey, version, _, window = self.start(scope)
        self.confirm(journey, version, people[1])
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        ballot = self.status(journey, "VOTING")["ballot"]
        facts = self.facts(ballot)
        self.check_responses(facts, people, ["AUTHOR_CLEAR", "CONFIRMED", "NO_CONFIRMATION"])
        self.assertEqual((facts["clarity_board_total"], facts["clarity_required"]), (3, 2))
        with self.assertRaises(cq.CQRefused) as denied:
            self.answer(journey, ballot, people[2:], ["QUALIFIED"])
        self.assertEqual(denied.exception.code, "CQ_SAT_OUT")
        self.answer(journey, ballot, people[:2], ["QUALIFIED"] * 2)
        result = self.close(journey, ballot)
        self.assertEqual((result["count"]["kind"], result["count"]["board_total"],
                          result["count"]["qualified"]), ("QUALIFIED", 3, 2))

    def test_both_explicit_ways_to_end_clarity_keep_the_responses(self):
        """An authorised close or author withdrawal records clarity without inventing a ballot."""
        _, scope, people, _ = self.seated(chair=True)
        for withdraw in (False, True):
            with self.subTest(withdraw=withdraw):
                journey, version, _, window = self.start(scope)
                self.confirm(journey, version, people[1])
                question = self.question(journey, version, people[2])
                if withdraw:
                    end = cq.withdraw(**journey, request_uuid=uuid4())
                else:
                    with clarity.elapsed_clarity(window, response_due=False):
                        end = cq.close_without_vote(**(journey | {"credential": people[1].credential}), request_uuid=uuid4())
                facts = self.facts(end)
                self.assertEqual(facts["phase"], "WITHDRAWN" if withdraw else "CLOSED")
                self.check_responses(facts, people, ["AUTHOR_CLEAR", "CONFIRMED", "QUESTION_UNCONFIRMED", "NO_CONFIRMATION"])
                self.assertEqual(facts["open_questions"][0]["question"], str(question))
                self.assertFalse(discussion._rows(
                    "SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s AND operation IN ('PROCEED','OPEN_VOTE')",
                    [journey["thread_uuid"]]))

    def test_changed_words_end_old_questions_and_clear_answers(self):
        """The latest wording is the only wording that can hold or provide clarity for the ballot."""
        _, scope, people, _ = self.seated()
        journey, version, _, window = self.start(scope)
        self.confirm(journey, version, people[1])
        self.question(journey, version, people[3])
        post, = discussion._rows(
            """SELECT p.post_uuid,t.category_uuid FROM public.discp_posts p
            JOIN public.discp_threads t USING(thread_uuid)
            WHERE p.thread_uuid=%s AND p.post_number=1""", [journey["thread_uuid"]])
        revised = discussion_posts.edit_post(**journey, **post, predecessor=version,
            request_uuid=uuid4(), markdown="Open the hall on Sundays.")
        self.confirm(journey, revised["version"], *people[1:3])
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        ballot = self.status(journey, "VOTING")["ballot"]
        facts = self.facts(ballot)
        self.assertEqual(facts["version"], str(revised["version"]))
        self.assertEqual(facts["open_questions"], [])
        self.check_responses(facts, people, ["AUTHOR_CLEAR", "CONFIRMED", "CONFIRMED", "EARLIER_WORDING"])

    def test_a_second_extension_is_refused_and_the_chair_goes_on(self):
        """A Board extends Clarity once; a second is refused, and the Chair then opens the vote with the question kept."""
        _, scope, people, _ = self.seated(chair=True)
        journey, version, _, window = self.start(scope)
        chair = journey | {"credential": people[1].credential}
        self.question(journey, version, people[3])
        self.confirm(journey, version, *people[1:3])
        with clarity.elapsed_clarity(window, response_due=False):
            window = cq.extend_clarity(**chair, request_uuid=uuid4())
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=False):
            with self.assertRaises(cq.CQRefused) as said_no:
                cq.extend_clarity(**chair, request_uuid=uuid4())
            self.assertEqual(said_no.exception.code, "CQ_EXTENDED_ONCE")
            ballot = cq.finish_clarity(**chair, request_uuid=uuid4())
        self.assertEqual(self.status(journey, "VOTING")["ballot"], ballot)
        self.assertEqual(len(self.facts(ballot)["roster"]), 3)

    def test_an_ended_seat_no_longer_holds_the_question_or_counts(self):
        """Only continuing trustees count at the Clarity end, and a departed questioner cannot hold a vote."""
        lo, scope, people, _ = self.seated(size=5)
        journey, version, _, window = self.start(scope)
        self.question(journey, version, people[4])
        self.confirm(journey, version, *people[1:3])
        count_support.BoardDiscussionCountTests.leave_seat(self, lo, people[4])
        self.status(journey, "CLARITY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        ballot = self.status(journey, "VOTING")["ballot"]
        facts = self.facts(ballot)
        self.assertEqual((facts["clarity_board_total"], facts["clarity_required"], facts["open_questions"]),
                         (4, 3, []))
        self.check_responses(facts, people[:4], ["AUTHOR_CLEAR", "CONFIRMED", "CONFIRMED", "NO_CONFIRMATION"])

    def test_clarity_switched_off_admits_every_eligible_trustee(self):
        """Switching the phase off preserves the direct opening and admits trustees who never confirmed."""
        _, scope, people, _ = self.seated(size=3, changes={"clarity_stage": False})
        journey, _, start, _ = self.start(scope)
        self.assertEqual(self.facts(start)["board_clarity_rule"], "SEATED_QUESTIONS")
        ballot = self.status(journey, "VOTING")["ballot"]
        facts = self.facts(ballot)
        self.assertNotIn("clarity_board_total", facts)
        self.assertEqual({r["person"] for r in facts["roster"]}, {p.pk for p in people})
        self.answer(journey, ballot, people[:2], ["QUALIFIED"] * 2)
        self.assertEqual(self.close(journey, ballot)["count"]["kind"], "QUALIFIED")

    def test_too_few_voters_is_said_in_the_words_of_the_body_that_decides(self):
        """The refusal itself, and not only the page, says what a Board needs. The members keep their own words."""
        _, scope, people, _ = self.seated(size=3)
        journey, _, _, _ = self.start(scope)
        for person in people:
            self.conflict(journey, person)
        with self.assertRaises(cq.CQRefused) as denied:
            cq.finish_clarity(**journey, request_uuid=uuid4())
        self.assertEqual((denied.exception.code, str(denied.exception)), (
            "CQ_THREE", "A Board vote needs at least 3 trustees in office and at least 1 who can vote."))
        _, scope, people, _ = boards.ordinary(3)
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True})
        journey, _, _, _ = self.start(scope)
        self.conflict(journey, people[2])
        with self.assertRaises(cq.CQRefused) as denied:
            cq.finish_clarity(**journey, request_uuid=uuid4())
        self.assertEqual((denied.exception.code, str(denied.exception)), (
            "CQ_THREE", "Fewer than three eligible members remain. Voting cannot open."))
