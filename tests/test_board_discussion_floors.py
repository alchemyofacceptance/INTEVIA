"""A Board's lawful seated size is distinct from its eligible answer roster."""

from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase
from django.utils.dateparse import parse_datetime

from core import board_seats, models
from intevia.test_postgresql_backend import clock
from src.intevia.services import circle_commands, cq, cq_reads, discussion, policy_proposals
from src.intevia.services.clock import database_now
from tests import committee_support as committees, cq_authority_support as boards
from tests import election_support as elections
from tests import test_board_discussion_count as counts
from tests import test_c1b_departure as departures
from tests import test_c500_policy_settlement as policies, test_c500_recovery as recovery
from tests import test_cq_clarity as clarity, test_election_mandates as mandates
from tests import test_law_acts as laws, test_office_record_services as offices
from tests import test_sr_office_actions as role_fixtures
from src.intevia.services.organism_role_service import OrganismRoleService


class BoardDiscussionFloorTests(TransactionTestCase):
    """Exercise the real seat, preparation, answer and departure routes."""

    topic = clarity.CQClarityTests.topic
    facts = counts.BoardDiscussionCountTests.facts
    results = counts.BoardDiscussionCountTests.results
    answer = counts.BoardDiscussionCountTests.answer
    close = counts.BoardDiscussionCountTests.close
    leave_seat = counts.BoardDiscussionCountTests.leave_seat
    check_count = counts.BoardDiscussionCountTests.check_count

    def seated(self, *, size=3, minimum=3, clarity_on=False):
        """Open a real Board with its own constitution and an unchanged default counting rule."""
        lo, founder = laws.ordinary_birth(offering_choice="FREE", board_seats=size, board_minimum=minimum)
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in range(1, size)]
        general = {"credential": founder.credential, "organism_uuid": lo.organism_id}
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(general["organism_uuid"])
        cq.change_settings(**general, predecessor=None, changes={"enabled": True, "clarity_stage": clarity_on},
                           request_uuid=uuid4())
        circle_commands.activate(**general, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        return lo, general | {"circle_uuid": board.circle_uuid}, people, board

    def start_motion(self, scope, *, title="Review the opening hours"):
        """Put a fresh Suggestion forward so conflicts can be declared before opening."""
        journey, _, topic = self.topic(scope, title=title, markdown=title + ".")
        cq.put_forward(**journey, version_uuid=topic["version"], request_uuid=uuid4())
        return journey, topic["version"]

    def conflict(self, journey, person):
        """Record a conflict through the writer, rather than dropping the person from a fixture roster."""
        cq.declare_conflict(**(journey | {"credential": person.credential}),
                            basis="I have an interest in this proposal.", request_uuid=uuid4())

    def opened(self, journey, eligible):
        """Read the durable opening and check its actual frozen answer roster."""
        status = cq_reads.vote_status(**journey)
        self.assertEqual(status["phase"], "VOTING")
        ballot = status["ballot"]
        self.assertIsNotNone(ballot)
        self.assertEqual(len(self.facts(ballot)["roster"]), eligible)
        return ballot

    def prepare(self, scope, *, title="Review the opening hours", conflicts=(), eligible=3):
        """Prepare with Clarity off, allowing conflict declarations before the ballot opens."""
        journey, _ = self.start_motion(scope, title=title)
        for person in conflicts:
            self.conflict(journey, person)
        cq.mark_prepared(**journey, request_uuid=uuid4())
        return journey, self.opened(journey, eligible)

    def assert_excluded(self, journey, ballot, person):
        """A seated person excluded from the frozen roster cannot regain a vote merely by having a seat."""
        self.assertNotIn(str(person.pk), {str(m["person"]) for m in self.facts(ballot)["roster"]})
        with self.assertRaises((cq.CQRefused, discussion.DiscussionUnavailable)):
            self.answer(journey, ballot, [person], ["QUALIFIED"])
        self.assertEqual(self.results(journey), [])

    def test_two_unconflicted_trustees_can_vote_and_must_agree(self):
        """A three-seat Board opens with two eligible; two For carry, a split does not."""
        _, scope, people, _ = self.seated()
        for choices, kind in (
            (["QUALIFIED", "QUALIFIED"], "QUALIFIED"),
            (["QUALIFIED", "NOT_QUALIFIED"], "NOT_QUALIFIED_TIE"),
        ):
            with self.subTest(kind=kind):
                journey, ballot = self.prepare(scope, conflicts=people[2:], eligible=2)
                self.assert_excluded(journey, ballot, people[2])
                self.answer(journey, ballot, people[:1], choices[:1])
                self.assertEqual(self.results(journey), [], "One saved answer must not settle a two-voter Board.")
                self.answer(journey, ballot, people[1:2], choices[1:])
                self.check_count(self.close(journey, ballot), total=3, eligible=2,
                                 yes=choices.count("QUALIFIED"), no=choices.count("NOT_QUALIFIED"), kind=kind)
        # One eligible trustee can open, but cannot carry a decision alone.
        journey, ballot = self.prepare(scope, conflicts=people[1:], eligible=1)
        self.answer(journey, ballot, people[:1], ["QUALIFIED"])
        self.check_count(self.close(journey, ballot), total=3, eligible=1, yes=1, kind="NOT_QUALIFIED_VOTE")

    def test_two_active_trustees_can_vote_while_the_third_is_suspended(self):
        """Suspension bars an answer without ending the seat or reducing the majority of three."""
        lo, scope, people, board = self.seated()
        offices.fixture_membership_state(lo, people[0], people[2], models.OrganismMembership.State.SUSPENDED)
        state, = discussion._rows("SELECT public.disc_member_state(%s,%s,public.intevia_clock_statement()) AS state",
                                   [lo.pk, people[2].pk])
        self.assertEqual(state["state"], "SUSPENDED")
        self.assertEqual(len(board_seats._board(lo)["held"]), 3)
        for choices, kind in (
            (["QUALIFIED", "QUALIFIED"], "QUALIFIED"),
            (["QUALIFIED", "NOT_QUALIFIED"], "NOT_QUALIFIED_TIE"),
        ):
            with self.subTest(kind=kind):
                journey, ballot = self.prepare(scope, eligible=2)
                self.assert_excluded(journey, ballot, people[2])
                self.answer(journey, ballot, people[:2], choices)
                self.check_count(self.close(journey, ballot), total=3, eligible=2,
                                 yes=choices.count("QUALIFIED"), no=choices.count("NOT_QUALIFIED"), kind=kind)

    def test_two_clear_trustees_open_early_or_at_the_clarity_deadline(self):
        """The same floor applies both to the final response and to the automatic due opening."""
        _, scope, people, _ = self.seated(clarity_on=True)
        journey, version = self.start_motion(scope)
        cq.mark_prepared(**journey, request_uuid=uuid4())
        self.conflict(journey, people[2])
        cq.confirm_clarity(**(journey | {"credential": people[1].credential}),
                           version_uuid=version, request_uuid=uuid4())
        ballot = self.opened(journey, 2)
        self.answer(journey, ballot, people[:2], ["QUALIFIED"] * 2)
        self.check_count(self.close(journey, ballot), total=3, eligible=2, yes=2, kind="QUALIFIED")

        journey, version = self.start_motion(scope)
        window = cq.mark_prepared(**journey, request_uuid=uuid4())
        cq.confirm_clarity(**(journey | {"credential": people[1].credential}),
                           version_uuid=version, request_uuid=uuid4())
        self.assertEqual(cq.phase(**journey)["phase"], "CLARITY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=scope["credential"])
        ballot = self.opened(journey, 2)
        self.answer(journey, ballot, people[:2], ["QUALIFIED"] * 2)
        self.check_count(self.close(journey, ballot), total=3, eligible=2, yes=2, kind="QUALIFIED")

    def test_losing_a_voter_during_the_vote_never_closes_it_on_the_rest(self):
        """One For is saved, then the third trustee can no longer vote. The second trustee's For still counts.

        A conflict or a suspension leaves three in office, so two For carry. Leaving the organisation leaves two in
        office, so there is no decision. Each vote closes once, however often the rule looks again."""
        def suspend(lo, journey, people):
            offices.fixture_membership_state(lo, people[0], people[2], models.OrganismMembership.State.SUSPENDED)

        def leave(lo, journey, people):
            member = models.OrganismMembership.objects.get(living_organism=lo, identity=people[2])
            at = database_now()
            departures.memberships.OrganismMembershipService(authority=boards.authority(), clock=database_now).leave_organism(
                departures.DepartureTests().command(member, occurred_at=at, effective_at=at))

        for loss, total, kind in ((lambda lo, journey, people: self.conflict(journey, people[2]), 3, "QUALIFIED"),
                                  (suspend, 3, "QUALIFIED"), (leave, 2, "NO_DECISION_FEWER_THAN_THREE")):
            with self.subTest(kind=kind, total=total):
                lo, scope, people, _ = self.seated()
                journey, ballot = self.prepare(scope)
                self.answer(journey, ballot, people[:1], ["QUALIFIED"])
                loss(lo, journey, people)
                self.assertEqual(self.results(journey), [], "The second trustee has not answered yet.")
                self.answer(journey, ballot, people[1:2], ["QUALIFIED"])
                count = self.close(journey, ballot)["count"]
                self.assertEqual((count["kind"], count["board_total"], count["eligible"], count["qualified"]),
                                 (kind, total, 2, 2))
                clock.advance(timedelta(days=9))
                cq.catch_up(credential=scope["credential"])
                self.assertEqual(len(self.results(journey)), 1)

    def test_departure_to_two_does_not_end_a_vote_until_all_remaining_answer(self):
        """A departure alone cannot close an unfinished ballot; it can close one with no unanswered voter."""
        lo, scope, people, _ = self.seated()
        unfinished, first = self.prepare(scope, title="Open the hall")
        answered, second = self.prepare(scope, title="Repair the hall")
        self.answer(unfinished, first, people[:1], ["QUALIFIED"])
        self.answer(answered, second, people[:2], ["QUALIFIED"] * 2)
        self.assertEqual(self.results(answered), [])
        self.leave_seat(lo, people[2])
        self.assertEqual(len(board_seats._board(lo)["held"]), 2)
        self.assertEqual(self.results(unfinished), [])
        self.assertEqual(cq_reads.vote_status(**unfinished)["phase"], "VOTING")
        settled, = self.results(answered)
        self.assertEqual(settled["facts"]["ballot"], str(second))
        self.answer(unfinished, first, people[1:2], ["QUALIFIED"])
        for journey, ballot in ((unfinished, first), (answered, second)):
            facts = self.close(journey, ballot)
            count = facts["count"]
            self.assertEqual((count["kind"], count["board_total"], count["eligible"], count["qualified"],
                              count["cqt_applied"], facts["restart"]),
                             ("NO_DECISION_FEWER_THAN_THREE", 2, 2, 2, False, False))
            self.assertEqual(len(self.results(journey)), 1)

    def test_constitutional_smallest_is_read_at_the_actual_close_not_the_later_press(self):
        """One departure after the first deadline and before the second close distinguishes their lawful sizes."""
        lo, scope, people, _ = self.seated(size=4, minimum=4)
        earlier, first = self.prepare(scope, title="Open the hall", eligible=4)
        self.answer(earlier, first, people[:3], ["QUALIFIED"] * 3)
        first_deadline = parse_datetime(self.facts(first)["deadline"])
        clock.advance(timedelta(days=1))
        later, second = self.prepare(scope, title="Repair the hall", eligible=4)
        self.answer(later, second, people[:3], ["QUALIFIED"] * 3)
        second_deadline = parse_datetime(self.facts(second)["deadline"])
        self.assertLess(first_deadline, second_deadline)
        clock.advance_to(first_deadline + timedelta(seconds=1))
        self.leave_seat(lo, people[3])
        # The second ballot settles on the departure, while the first is due at an earlier cut.
        second_result, = self.results(later)
        self.assertEqual(second_result["facts"]["count"]["kind"], "NO_DECISION_BOARD_BELOW_SMALLEST")
        self.assertEqual((second_result["facts"]["count"]["board_seated"],
                          second_result["facts"]["count"]["board_smallest"],
                          second_result["facts"]["count"]["counted_as"]), (3, 4, "QUALIFIED"))
        cq.catch_up(credential=scope["credential"])
        first_result, = self.results(earlier)
        facts = first_result["facts"]
        self.assertEqual(parse_datetime(facts["closed_at"]), first_deadline)
        self.check_count(facts, total=4, eligible=4, yes=3, kind="QUALIFIED")
        self.assertGreater(parse_datetime(facts["settled_at"]), first_deadline)
        self.assertEqual(len(self.results(earlier)), 1)

    def test_a_board_below_its_constitutional_smallest_can_still_vote_to_fill_a_seat(self):
        """The existing exception for filling a seat survives even with one of three trustees conflicted."""
        lo, scope, people, board = self.seated(size=4, minimum=4)
        self.leave_seat(lo, people[3])
        newcomer = laws.add_member(lo)
        places = board_seats._board(lo)
        journey, _, topic = self.topic(scope, title="Choose a trustee", markdown="Choose a trustee.")
        models.BoardVoteSubject.objects.create(
            thread_uuid=journey["thread_uuid"], living_organism=lo, act="fill",
            seat_rule_uuid=places["rule"].rule_uuid,
            seat_id=next(s for s in places["seats"] if s not in {held for held, _ in places["held"]}),
            membership=models.OrganismMembership.objects.get(living_organism=lo, identity=newcomer),
            no_term=True, words="Choose a trustee.", started_by=people[0])
        cq.put_forward(**journey, version_uuid=topic["version"], request_uuid=uuid4())
        self.conflict(journey, people[2])
        cq.mark_prepared(**journey, request_uuid=uuid4())
        ballot = self.opened(journey, 2)
        self.answer(journey, ballot, people[:2], ["QUALIFIED"] * 2)
        self.check_count(self.close(journey, ballot), total=3, eligible=2, yes=2, kind="QUALIFIED")

    def test_members_and_a_mandated_committee_still_need_three_eligible_voters(self):
        """Two eligible trustees do not gain a Board exception while acting as members or as a committee."""
        self.topic_category_ids = {}
        lo, founder = laws.ordinary_birth(board_seats=3)
        lo, general, governed, people = mandates.ElectionMandateTests.activate_board(self, lo, founder)
        committee = mandates.ElectionMandateTests.committee(self, general)
        for person in people[1:]:
            committees.join(general, committee, person)
        forming, _ = committees.mandate(
            lo, founder, committee, "1", kind="AD_HOC", task="Review reserves",
            completion_body="GOVERNANCE", publisher=committees.first_version)
        committees.decide_instrument(self, governed, forming, people)
        for circle in (None, committee):
            with self.subTest(committee=circle is not None):
                local = general | ({"circle_uuid": circle.circle_uuid} if circle else {})
                journey, _ = self.start_motion(local)
                self.conflict(journey, people[2])
                cq.mark_prepared(**journey, request_uuid=uuid4())
                status = cq_reads.vote_status(**journey)
                self.assertIsNone(status["ballot"])
                self.assertEqual(status["result"]["count"]["kind"], "NO_DECISION_FEWER_THAN_THREE")
                self.assertNotIn("board_total", status["result"]["count"])

    def test_a_true_board_election_still_needs_three_eligible_voters(self):
        """A constitutional election to an office does not receive the Board decision exception."""
        rules = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
        lo, founder, scope, board, citation = elections.owner(seats=3, elected=(), rules=rules, voting=False)
        definition = elections.define_office(lo, founder, "CHAIR", "GOVERNANCE", "Chair", citation,
                                            board_members=True)
        people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in (1, 2)]
        elections.enable_voting(scope)
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(lo, board, founder, people[1])
        candidate = people[2]
        assignment = elections.office_proposal(lo, founder, candidate, definition, self_proposed=True)
        local = scope | {"circle_uuid": board.circle_uuid, "credential": people[1].credential}
        journey = elections.call(self, local, citation, provision="Chair", place="CHAIR")
        elections.nominate(journey, candidate, assignment=assignment.assignment_uuid)
        self.conflict(journey, founder)
        self.assertIsNone(elections.end_preparation_by_rule(journey))
        status = cq_reads.vote_status(**journey)
        self.assertEqual(status["result"]["count"]["kind"], "NO_DECISION_FEWER_THAN_THREE")
        self.assertNotIn("board_total", status["result"]["count"])

    def test_recovery_closes_a_three_seat_board_with_its_two_saved_answers(self):
        """After restoration the two saved For carry, with one settlement at the recovery cut."""
        prepared = boards.ordinary(3, board=True)
        lo, _, people, _ = prepared
        founder = people[0]
        extra = laws.add_member(lo)
        role = models.OrganismRoleDefinition.objects.get(
            living_organism=lo, scope="LIVING_ORGANISM", code="COORDINATOR", active=True)
        proposal = elections.office_proposal(lo, founder, extra, role, self_proposed=False)
        service = OrganismRoleService(authority=boards.authority(), clock=database_now)
        service.transition_assignment(role_fixtures.SROfficeActionTests()._transition_command(proposal, "ASSIGN", founder))
        signed, journey, last = policies.ready(self, prepared_board=prepared)
        member_signature = signed | {"credential": last["credential"], "request_uuid": uuid4(),
            "author_ids": sorted(set([*signed["author_ids"], last["credential"].intevia_identity.pk]))}
        policy_proposals.sign_revision(**member_signature)
        journey = journey | {"credential": last["credential"]}
        lo, role = recovery.lose_coordinator(journey, extra)
        self.assertEqual(self.results(journey), [])
        with self.assertRaises(cq.CQRefused):
            cq.answer(**last)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity__credential=last["credential"])
        recovery.restore(lo, role, member)
        with policies.policy_trial():
            cq.catch_up(credential=last["credential"])
            cq.catch_up(credential=last["credential"])
        result, = self.results(journey)
        self.check_count(result["facts"], total=3, eligible=3, yes=2, kind="QUALIFIED")
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertEqual(cq_reads.vote_status(**journey, ballot_uuid=last["ballot_uuid"])["phase"], "RESULT")
