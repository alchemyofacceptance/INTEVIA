"""Migration 0194: a Board below its smallest size does not vote, but to bring in a new trustee."""

import json
from uuid import uuid4

from django.test import TransactionTestCase

from core import board_seats, models
from src.intevia.services import circle_commands, cq
from src.intevia.services.clock import database_now
from tests import cq_authority_support as boards
from tests import cq_settings_support as ballots
from tests import test_cq_clarity as clarity
from tests import test_law_acts as laws


class BoardSmallestSizeTests(TransactionTestCase):
    def setUp(self):
        """A constitution that asks for at least four trustees, four seated, voting on, the Board open."""
        self.owner, self.founder = laws.ordinary_birth(board_seats=5, board_minimum=4)
        self.circle = models.Circle.objects.get(parent_organism=self.owner, kind="GOVERNANCE")
        self.people = [boards.seat_trustee(self.owner, self.founder, self.circle, number) for number in (1, 2, 3)]
        self.people.append(self.founder)
        scope = dict(credential=self.founder.credential, organism_uuid=self.owner.organism_id)
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, changes={"enabled": True, "clarity_stage": False},
                           request_uuid=uuid4())
        self.local = dict(scope, circle_uuid=self.circle.circle_uuid)
        circle_commands.activate(**self.local, request_uuid=uuid4())
        boards.appoint_board_coordinator(self.owner, self.circle, self.founder, self.people[0])

    def topic(self, title):
        journey, _, opening = clarity.CQClarityTests.topic(self, self.local, title=title, markdown=title + ".")
        return journey, opening

    def one_trustee_leaves(self):
        """The trustee seated last gives notice and leaves today. Three stay."""
        leaver = self.people.pop(2)
        member = models.OrganismMembership.objects.get(living_organism=self.owner, identity=leaver)
        board_seats.end_seat(leaver.credential, self.owner, board_seats._board(self.owner), member.pk, "notice",
                             database_now().date())
        self.assertEqual(len(board_seats._board(self.owner)["held"]), 3)

    def count(self, journey):
        row, = board_seats._rows("SELECT facts->'count' AS count FROM public.core_cqact WHERE thread_uuid=%s "
                                 "AND operation='SETTLE'", [journey["thread_uuid"]])
        # The count is JSON. Some readers give it as text, so it is decoded here (Astra, commission 137).
        return row["count"] if isinstance(row["count"], dict) else json.loads(row["count"])

    def test_an_election_to_an_office_closing_below_the_smallest_size_is_not_counted_either(self):
        """The closing-cut gate must refuse a qualified office election once its four-seat Board has fallen to three."""
        journey, opening = self.topic("Buy a photocopier")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        ballot = ballots.open_motion(journey, opening["version"], self.people)
        self.one_trustee_leaves()
        ballots.settle(journey, ballot, self.people)
        count = self.count(journey)
        self.assertEqual((count["kind"], count["counted_as"], count["board_seated"], count["board_smallest"]),
                         ("NO_DECISION_BOARD_BELOW_SMALLEST", "QUALIFIED", 3, 4))
        # Give the gate the same pre-gate qualified count, shaped as an office election.
        # The real seat notice preceded this ballot's close; the later read is not its cut.
        row, = board_seats._rows("""SELECT public.board_smallest_gate(jsonb_populate_record(a, jsonb_build_object(
              'facts', jsonb_set(a.facts || '{"event_kind":"ELECTION"}'::jsonb,'{count,kind}','"QUALIFIED"'::jsonb))),
              public.intevia_clock_statement())->'count'->>'kind' AS kind
              FROM public.core_cqact a WHERE a.thread_uuid=%s AND a.operation='SETTLE'""",
                                 [journey["thread_uuid"]])
        self.assertEqual(row["kind"], "NO_DECISION_BOARD_BELOW_SMALLEST")

    def test_the_smallest_size_is_read_from_the_law_and_is_never_fewer_than_three(self):
        """TAR-1: 0194 law. The database reads four from this organisation's own law, and three where the law gives no number."""
        self.assertEqual(board_seats.lawful_smallest(self.owner), 4)
        plain, _ = laws.ordinary_birth()
        self.assertEqual(board_seats.lawful_smallest(plain), 3)

    def test_a_board_at_its_smallest_size_decides_as_before(self):
        """TAR-1: 0194 at size. Four trustees where four are asked for: the vote is put forward, opens and carries."""
        journey, opening = self.topic("Buy a photocopier")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        ballots.settle(journey, ballots.open_motion(journey, opening["version"], self.people), self.people)
        self.assertEqual(self.count(journey)["kind"], "QUALIFIED")

    def test_below_its_smallest_size_the_board_puts_no_vote_forward_and_the_words_say_why(self):
        """TAR-1: 0194 refused. Three trustees where four are asked for: putting a vote forward is refused in plain words."""
        self.one_trustee_leaves()
        journey, opening = self.topic("Buy a photocopier")
        with self.assertRaises(cq.CQRefused) as refused:
            cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        self.assertEqual(refused.exception.code, "CQ_BOARD_SMALLEST")
        self.assertIn("only to bring in a new trustee", str(refused.exception))
        self.assertEqual(board_seats.size_line(3, board_seats.lawful_smallest(self.owner)),
                         "Your Board has 3 trustees. Your constitution asks for at least 4, so the Board can vote "
                         "only to bring in a new trustee.")

    def test_a_vote_open_when_the_board_falls_below_is_not_counted_as_a_decision_and_says_why(self):
        """TAR-1: 0194 not counted. Opened with four, closed with three: everyone says yes, and it is not a decision."""
        journey, opening = self.topic("Buy a photocopier")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        ballot = ballots.open_motion(journey, opening["version"], self.people)
        self.one_trustee_leaves()
        ballots.settle(journey, ballot, self.people)
        count = self.count(journey)
        self.assertEqual((count["kind"], count["counted_as"], count["board_seated"], count["board_smallest"]),
                         ("NO_DECISION_BOARD_BELOW_SMALLEST", "QUALIFIED", 3, 4))
        self.assertEqual(board_seats.decisions(self.owner, board_seats._board(self.owner), self.founder), [])

    def test_below_its_smallest_size_the_board_still_votes_to_bring_in_a_new_trustee(self):
        """TAR-1: 0194 new trustee. Three trustees where four are asked for: a vote whose subject is filling a seat carries."""
        self.one_trustee_leaves()
        newcomer = laws.add_member(self.owner)
        board = board_seats._board(self.owner)
        journey, opening = self.topic("Choose a trustee")
        models.BoardVoteSubject.objects.create(
            thread_uuid=journey["thread_uuid"], living_organism=self.owner, act="fill",
            seat_rule_uuid=board["rule"].rule_uuid,
            seat_id=next(seat for seat in board["seats"] if seat not in {held for held, _ in board["held"]}),
            membership=models.OrganismMembership.objects.get(living_organism=self.owner, identity=newcomer),
            no_term=True, words="Choose a trustee.", started_by=self.founder)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        ballots.settle(journey, ballots.open_motion(journey, opening["version"], self.people), self.people)
        self.assertEqual(self.count(journey)["kind"], "QUALIFIED")
