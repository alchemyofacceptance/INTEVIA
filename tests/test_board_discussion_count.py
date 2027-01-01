"""The Board counts its seated trustees, not only those allowed to answer."""

from contextlib import contextmanager
from datetime import date, timedelta
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models, outside_meeting, voting_rules
from core.founding import constitution_words
from intevia.test_postgresql_backend.clock import advance
from src.intevia.services import circle_commands, cq, cq_reads, discussion, law_acts, library_policy
from src.intevia.services.clock import database_now
from tests import cq_authority_support as boards, cq_settings_support as ballots
from tests import test_cq_clarity as clarity, test_law_acts as law
from tests import test_c1b_departure as departures
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import switch_voting_on, yes_to_every_suggestion


MAJORITY = "Decisions of the trustees are made by a majority of all the trustees"


def board_with_clause(clauses, *, seats=9, title="Our constitution", check_page=None):
    """Record the constitution before seating peers, so the rules really are cited."""
    lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=seats)
    scope = {"credential": founder.credential, "organism_uuid": lo.organism_id}
    board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
    now = database_now()
    kept = models.ConstitutionFile.objects.create(
        living_organism=lo, sha256="0" * 64, name="constitution.pdf", kind="pdf",
        size=1, content=b"%", added_at=now, added_by=founder)
    reading = models.ConstitutionImport.objects.create(
        living_organism=lo, file=kept, jurisdiction="ENGLAND_AND_WALES",
        title=title, read_at=now, approved_at=now, approved_by=founder)
    text = []
    for position, (key, words) in enumerate(clauses, 1):
        number = str(14 + position)
        row = models.ConstitutionClause.objects.create(
            reading=reading, position=position, number=number, heading="Decisions of the trustees",
            words=words + ".", checked=True)
        models.ConstitutionFact.objects.create(
            reading=reading, clause=row, key=key, label=key.title(), found=words, quote=words,
            confirmed=True)
        text.append(f"[#{number}] Decisions of the trustees\n{words}.")
    made = constitution_words.names(lo.organism_id)
    version = library_policy.draft_own_document(
        **scope, route="COORDINATOR_ROUTE", request_uuid=made["draft"],
        resource_reference=made["reference"], content="\n\n".join(text),
        agreed_by="MEMBERS", agreed_on=date(2019, 5, 1))
    library_policy.publish_policy(**scope, route="COORDINATOR_ROUTE", version_id=version.pk,
                                  request_uuid=made["publication"])
    receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
        credential=scope["credential"], idempotency_key=made["adoption"].hex,
        request_reference="law:" + made["adoption"].hex,
        proposal=law_acts.LawProposal(organism=lo.organism_id, resource=made["reference"],
            proposal=made["binding"], law_class="ARTICLE", operation="ADOPT", intent="ADOPT", version=1)))
    assert receipt.status == "ADOPT", receipt.message
    people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in range(1, seats)]
    client = signed_in(founder)
    if check_page is not None:
        address = reverse("voting_rules_check", args=[lo.organism_id])
        page = client.get(address)
        assert page.status_code == 200
        card = next(row for row in page.context["cards"] if row["id"] == "BOARD.carried")
        assert card["rule"] is not None
        assert bool(card["clauses"]) == check_page
        assert card["words"] == ("More than half, counted from: the votes cast" if check_page else
                                 "More than half, counted from: all the trustees")
        assert client.post(address, {"line": card["id"], "mark": card["mark"], "say": "yes"}).status_code == 302
        for (body, line), made in voting_rules.suggested(lo).items():
            if (body, line) != ("BOARD", "carried"):
                assert made["rule"] is not None
                voting_rules.say(lo, founder, body, line, made["rule"], made["clauses"][0] if made["clauses"] else None)
    else:
        yes_to_every_suggestion(lo, founder)
    switch_voting_on(client, lo)
    circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
    return lo, scope, people, board


@contextmanager
def legacy_opening():
    """Make a real ballot with the old rules, without reversing a migration or changing a saved row."""
    signature = "public.cq_board_rules(bigint,jsonb,timestamptz)"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
        original, = cursor.fetchone()
        cursor.execute("""CREATE OR REPLACE FUNCTION public.cq_board_rules(
            p_lo bigint,p_rules jsonb,p_cut timestamptz) RETURNS jsonb
            LANGUAGE sql STABLE AS $$ SELECT p_rules $$""")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(original)


@override_settings(ALLOWED_HOSTS=["testserver"])
@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class BoardDiscussionCountTests(TransactionTestCase):
    """Use real seated Boards and read their stored ballot and result facts."""

    topic = clarity.CQClarityTests.topic

    def board(self, *, clarity_on=True, size=9, capacity=None, beta=False, changes=None):
        """Choose settings before activation, and never name a default accidentally."""
        lo, founder = law.ordinary_birth(
            offering_choice="COMPLIMENTARY_BETA" if beta else "FREE",
            board_seats=capacity or size)
        scope = {"credential": founder.credential, "organism_uuid": lo.organism_id}
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in range(1, size)]
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(),
                           changes={"enabled": True, "clarity_stage": clarity_on, **(changes or {})})
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        return lo, scope, people, board

    def facts(self, act):
        """Read the ballot's frozen rules rather than today's settings."""
        row, = discussion._rows("SELECT facts FROM public.core_cqact WHERE act_uuid=%s", [act])
        return row["facts"]

    def results(self, journey):
        """Require exactly one settlement per ballot, even after another catch-up."""
        return discussion._rows(
            "SELECT act_uuid,facts FROM public.core_cqact WHERE thread_uuid=%s AND operation='SETTLE' ORDER BY ordinal",
            [journey["thread_uuid"]])

    def begin(self, scope, people, board=None, *, clear=None, conflicts=()):
        """Provide Clarity only from the named people; silence and recusal stay distinct."""
        local = scope | ({"circle_uuid": board.circle_uuid} if board else {})
        journey, _, topic = self.topic(local)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        cq.mark_prepared(**journey, request_uuid=uuid4())
        for index in conflicts:
            cq.declare_conflict(**(journey | {"credential": people[index].credential}),
                                basis="Interest in the proposal", request_uuid=uuid4())
        if cq.phase(**journey)["phase"] == "CLARITY":
            for index in (range(1, len(people)) if clear is None else clear):
                cq.confirm_clarity(**(journey | {"credential": people[index].credential}),
                                   request_uuid=uuid4(), version_uuid=topic["version"])
            if cq.phase(**journey)["phase"] == "CLARITY":
                advance(timedelta(days=11))
                cq.catch_up(credential=people[0].credential)
        ballot = cq_reads.vote_status(**journey)["ballot"]
        self.assertIsNotNone(ballot)
        return journey, ballot

    def answer(self, journey, ballot, people, choices):
        """Send each answer through the real voting writer."""
        for person, choice in zip(people, choices, strict=True):
            cq.answer(**(journey | {"credential": person.credential}),
                      ballot_uuid=ballot, choice=choice, request_uuid=uuid4())

    def close(self, journey, ballot):
        """Let the ballot settle early or catch up once its own deadline is past."""
        if not any(r["facts"]["ballot"] == str(ballot) for r in self.results(journey)):
            advance(timedelta(days=8))
            cq.catch_up(credential=journey["credential"])
        cq.catch_up(credential=journey["credential"])
        result, = [r for r in self.results(journey) if r["facts"]["ballot"] == str(ballot)]
        return result["facts"]

    def check_count(self, facts, *, total, eligible, yes, kind, required=0, no=0, abstain=0,
                    denominator=None):
        """Confirm the distinct total, electorate, participation and decision on the record."""
        count = facts["count"]
        self.assertEqual(
            (count["board_total"], count["eligible"], count["qualified"], count["not_qualified"],
             count["abstained"], count["participated"], count["kind"], count["required"]),
            (total, eligible, yes, no, abstain, yes + no + abstain, kind, required))
        if denominator is None and required == 0:
            denominator = total
        if denominator is not None:
            self.assertEqual(count["qualification_denominator"], denominator)

    def leave_seat(self, lo, person):
        """End the seat, not merely eligibility to answer, through the notice writer."""
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=person)
        board_seats.end_seat(person.credential, lo, board_seats._board(lo), member.pk,
                             "notice", database_now().date())

    def change_by_vote(self, scope, people, board, changes):
        """Change a voting rule as main does today, by a carried vote in the organisation's own discussion."""
        previous = cq.settings(**scope)["version"]
        journey, version = ballots.propose(self, scope, changes, previous)
        ballot = ballots.open_motion(journey, version, people)
        result = ballots.settle(journey, ballot, people)
        self.assertEqual(result["disposition"], "APPLIED")
        self.assertNotEqual(cq.settings(**scope)["version"], previous)
        return previous

    def test_the_imported_constitution_needs_every_trustee_in_office(self):
        """Four of five cannot confirm an imported constitution, but five can on the next asking."""
        from core import board_confirmation

        lo, scope, people, board = board_with_clause([("majority", MAJORITY)], seats=5)
        scope = scope | {"circle_uuid": board.circle_uuid}
        discussion.ensure_board(**scope, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        for last, outcome in (("NOT_QUALIFIED", "NOT_QUALIFIED_VOTE"), ("QUALIFIED", "QUALIFIED")):
            thread = board_confirmation.open_vote(scope["credential"], lo.organism_id, (board.circle_uuid, category))
            journey = scope | {"thread_uuid": thread}
            ballot = ballots.open_motion(journey, cq.phase(**journey)["version"], people)
            self.answer(journey, ballot, people, ["QUALIFIED"] * 4 + [last])
            result = self.close(journey, ballot)
            self.assertEqual(result["count"]["kind"], outcome)
            self.assertEqual(result["count"]["qualification_denominator"], 5)
            self.assertEqual(bool(board_confirmation.waiting(lo.organism_id)), last != "QUALIFIED")

    def test_three_for_of_nine_trustees_is_not_a_majority_of_all_the_trustees(self):
        """The constitution's majority of all trustees still needs five when only five are clear."""
        lo, scope, people, board = board_with_clause([("majority", MAJORITY)])
        held = cq.settings(**scope)["settings"]
        self.assertIn(("15", "BASE", {"threshold_base": "ELIGIBLE"}),
                      [(p["provision"], p["setting"], p["value"]) for p in held["provisions"]])
        self.assertEqual(voting_rules.example("carried", {"threshold": "MAJORITY", "numerator": None,
            "denominator": None, "threshold_base": "ELIGIBLE"}, 9), "With your 9 trustees, 5 must agree.")
        journey, ballot = self.begin(scope, people, board, clear=range(1, 5))
        self.answer(journey, ballot, people[:3], ["QUALIFIED"] * 3)
        result = self.close(journey, ballot)
        self.check_count(result, total=9, eligible=5, yes=3, kind="NOT_QUALIFIED_VOTE")
        row, = self.results(journey)
        self.assertEqual(signed_in(people[1]).get(reverse("discussion_result", args=(
            lo.organism_id, board.circle_uuid, journey["thread_uuid"], row["act_uuid"])), follow=True).status_code, 200)

    def test_the_meeting_clause_cannot_carry_four_of_nine_but_the_general_clause_can(self):
        """Check, apply and count the same majority in its two different constitutional scopes."""
        for sentence, cited, base, required, denominator, outcome in (
            ("Decisions at a meeting are made by a majority of the votes cast",
             [], "ELIGIBLE", 0, 9, "NOT_QUALIFIED_VOTE"),
            ("All decisions of the trustees are made by a majority of the votes cast",
             ["BASE", "CQT"], "VOTES_CAST", 5, 5, "QUALIFIED"),
        ):
            with self.subTest(sentence=sentence):
                lo, scope, people, board = board_with_clause(
                    [("majority", sentence)], title="Constitution of Fennimere Meadow Trust", check_page=bool(cited))
                current = cq.settings(**scope)["settings"]
                self.assertTrue(current["enabled"])
                self.assertEqual([p["setting"] for p in current["provisions"] if p["provision"] == "15"], cited)
                page = signed_in(people[0]).get(reverse("voting_rules", args=[lo.organism_id]))
                self.assertContains(page, "When the Board votes at a meeting")
                if not cited:
                    self.assertContains(page, "INTEVIA does not use it for votes in Discussion")
                journey, ballot = self.begin(scope, people, board, clear=range(1, 5))
                rules = self.facts(ballot)["rules"]
                self.assertEqual((rules["total"], rules["threshold_base"]), ("SEATED_AT_CLOSE", base))
                self.assertEqual([p["setting"] for p in rules["applied_provisions"] if p["provision"] == "15"], cited)
                self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 4 + ["NOT_QUALIFIED"])
                self.check_count(self.close(journey, ballot), total=9, eligible=5, yes=4, no=1,
                                 required=required, denominator=denominator, kind=outcome)

    def test_the_default_counts_silent_and_conflicted_trustees(self):
        """Three or four votes do not carry nine; five do, even with four silent at Clarity."""
        _, scope, people, board = self.board()
        cases = [
            (5, (), 3, 0, "NOT_QUALIFIED_VOTE"),
            (5, (), 5, 0, "QUALIFIED"),
            (6, (), 4, 2, "NOT_QUALIFIED_VOTE"),
            (5, (7, 8), 4, 0, "NOT_QUALIFIED_VOTE"),
        ]
        for clear, conflicts, yes, no, kind in cases:
            with self.subTest(clear=clear, conflicts=conflicts, yes=yes):
                journey, ballot = self.begin(scope, people, board, clear=range(1, clear), conflicts=conflicts)
                rules = self.facts(ballot)["rules"]
                self.assertEqual((rules["total"], rules["threshold_base"], rules["quorum_form"]),
                                 ("SEATED_AT_CLOSE", "ELIGIBLE", "NO_FLOOR"))
                for index in conflicts:
                    with self.assertRaises(cq.CQRefused):
                        self.answer(journey, ballot, [people[index]], ["QUALIFIED"])
                self.answer(journey, ballot, people[:yes + no], ["QUALIFIED"] * yes + ["NOT_QUALIFIED"] * no)
                self.check_count(self.close(journey, ballot), total=9, eligible=clear, yes=yes, no=no, kind=kind)

    def test_clarity_off_still_needs_five_and_has_no_separate_floor(self):
        """Five answering carry nine; four answering fail by the vote rather than turnout."""
        _, scope, people, board = self.board(clarity_on=False)
        for yes, kind in ((5, "QUALIFIED"), (4, "NOT_QUALIFIED_VOTE")):
            with self.subTest(yes=yes):
                journey, ballot = self.begin(scope, people, board)
                self.answer(journey, ballot, people[:yes], ["QUALIFIED"] * yes)
                result = self.close(journey, ballot)
                self.check_count(result, total=9, eligible=9, yes=yes, kind=kind)
                self.assertFalse(result["retry_requested"])

    def test_two_departing_trustees_and_their_answers_leave_the_count(self):
        """Seven continuing trustees need four; two earlier answers from leavers do not count."""
        lo, scope, people, board = self.board(clarity_on=False)
        journey, ballot = self.begin(scope, people, board)
        self.answer(journey, ballot, people[-2:], ["NOT_QUALIFIED", "QUALIFIED"])
        self.answer(journey, ballot, people[:4], ["QUALIFIED"] * 4)
        for person in people[-2:]:
            self.leave_seat(lo, person)
        self.assertEqual(cq.phase(**journey)["phase"], "VOTING")
        self.check_count(self.close(journey, ballot), total=7, eligible=7, yes=4, kind="QUALIFIED")

    def test_a_rule_recorded_by_hand_keeps_its_equal_value(self):
        """Naming the old votes-cast base beside a real settings change preserves that choice."""
        _, scope, people, board = self.board(changes={"threshold_base": "VOTES_CAST"})
        journey, ballot = self.begin(scope, people, board, clear=range(1, 5))
        saved = self.facts(ballot)["rules"]
        previous = self.change_by_vote(scope, people, board, {"abstention": True})
        with self.assertRaises(cq.CQRefused):
            cq.change_settings(**scope, predecessor=previous, changes={"threshold_base": "ELIGIBLE"},
                               request_uuid=uuid4())
        self.assertEqual(self.facts(ballot)["rules"], saved)
        self.assertEqual(saved["threshold_base"], "VOTES_CAST")
        self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 3 + ["NOT_QUALIFIED"] * 2)
        self.check_count(self.close(journey, ballot), total=9, eligible=5, yes=3, no=2,
                         required=5, denominator=5, kind="QUALIFIED")

    def test_an_open_old_ballot_and_its_retry_keep_the_old_count(self):
        """Only new openings get the marker; a retry of an old ballot keeps the original rules."""
        _, scope, people, board = self.board(beta=True, changes={
            "threshold_base": "ELIGIBLE", "low_turnout": "NEW_CQ"})
        with legacy_opening():
            old, old_ballot = self.begin(scope, people, board, clear=range(1, 5))
        old_rules = self.facts(old_ballot)["rules"]
        self.assertNotIn("total", old_rules)
        self.change_by_vote(scope, people, board, {"abstention": True})
        self.assertEqual(self.facts(old_ballot)["rules"], old_rules)
        self.answer(old, old_ballot, people[:3], ["QUALIFIED"] * 3)
        result = self.close(old, old_ballot)
        self.assertEqual((result["count"]["kind"], result["count"]["eligible"]),
                         ("QUALIFIED", 5))
        self.assertNotIn("board_total", result["count"])
        with legacy_opening():
            retry, first = self.begin(scope, people, board, clear=range(1, 5))
        first_result = self.close(retry, first)
        self.assertEqual(first_result["count"]["kind"], "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION")
        second = cq_reads.vote_status(**retry)["ballot"]
        self.assertNotEqual(second, first)
        self.assertEqual(self.facts(second)["rules"], self.facts(first)["rules"])
        self.answer(retry, second, people[:3], ["QUALIFIED"] * 3)
        self.assertEqual(self.close(retry, second)["count"]["kind"], "QUALIFIED")
        new, later = self.begin(scope, people, board, clear=range(1, 5))
        self.answer(new, later, people[:3], ["QUALIFIED"] * 3)
        self.check_count(self.close(new, later), total=9, eligible=5, yes=3, kind="NOT_QUALIFIED_VOTE")

    def test_a_departure_known_after_the_cut_does_not_change_the_old_total(self):
        """A member's later-recorded resignation with an earlier effective time cannot rewrite a closed vote."""
        lo, scope, people, board = self.board(clarity_on=False)
        journey, ballot = self.begin(scope, people, board)
        self.answer(journey, ballot, people[:4], ["QUALIFIED"] * 4)
        self.answer(journey, ballot, [people[-1]], ["NOT_QUALIFIED"])
        before = self.facts(ballot)
        # The real membership departure route composes a seat end; the seat-notice
        # page deliberately refuses past dates.
        from django.utils.dateparse import parse_datetime
        cut = parse_datetime(before["deadline"])
        advance(timedelta(days=8))
        person = people[-1]
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=person)
        effect = cut - timedelta(seconds=1)
        service = departures.memberships.OrganismMembershipService(authority=boards.authority(), clock=database_now)
        service.leave_organism(departures.DepartureTests().command(member, occurred_at=effect, effective_at=effect))
        end = models.CircleParticipationEnd.objects.get(participation__membership=member,
                                                        participation__circle=board)
        self.assertLess(end.effective_at, cut)
        self.assertGreater(max(end.received_at, end.recorded_at), cut)
        self.check_count(self.close(journey, ballot), total=9, eligible=9, yes=4, no=1,
                         kind="NOT_QUALIFIED_VOTE")
        row, = discussion._rows("""SELECT public.cq_board_total(b.board_uuid,%s) AS at_cut,
                    public.cq_board_total(b.board_uuid,public.intevia_clock_statement()) AS now_total
                    FROM public.core_discboard b WHERE b.circle_id=%s""", [cut, board.pk])
        self.assertEqual((row["at_cut"], row["now_total"]), (9, 8))

    def test_members_and_a_mandated_committee_keep_their_count(self):
        """Three answers including two For retain the old votes-cast result on either non-Board road."""
        from tests import committee_support as committees
        from tests.test_election_mandates import ElectionMandateTests

        # Formation requires the real Board, its instrument and accepted committee places.
        self.topic_category_ids = {}
        lo, founder = law.ordinary_birth(board_seats=5)
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        extra = [boards.seat_trustee(lo, founder, board, n) for n in (3, 4)]
        lo, general, governed, people = ElectionMandateTests.activate_board(self, lo, founder)
        people += extra
        committee = ElectionMandateTests.committee(self, general)
        for person in people[1:]:
            committees.join(general, committee, person)
        forming, _ = committees.mandate(
            lo, founder, committee, "1", kind="AD_HOC", task="Review reserves",
            completion_body="GOVERNANCE", publisher=committees.first_version)
        committees.decide_instrument(self, governed, forming, people)
        # These are the same five people, including trustees, exercising two different bodies' powers.
        for circle in (None, committee):
            with self.subTest(committee=circle is not None):
                journey, ballot = self.begin(general, people, circle)
                self.assertFalse(outside_meeting.before_board(lo))
                rules = self.facts(ballot)["rules"]
                self.assertNotIn("total", rules)
                self.assertEqual(rules["threshold_base"], "VOTES_CAST")
                from core.vote_tests import vote_rule_rows
                label = "committee members" if circle else "members"
                rows = vote_rule_rows(5, 3, rules, label)
                self.assertIn(f"3 of the 5 eligible {label}", rows[0]["text"])
                self.assertEqual(rows[1]["text"], "Majority: more than half of the For and Against answers are For.")
                self.answer(journey, ballot, people[:3], ["QUALIFIED", "QUALIFIED", "NOT_QUALIFIED"])
                result = self.close(journey, ballot)
                self.assertNotIn("board_total", result["count"])
                self.assertEqual(
                    (result["count"]["kind"], result["count"]["eligible"], result["count"]["required"],
                     result["count"]["qualification_denominator"]),
                    ("QUALIFIED", 5, 3, 3))

    def test_a_real_board_election_keeps_its_own_votes_cast_rule(self):
        """Two For of three answers can elect a person on the true-election road, without a Board marker."""
        from tests import election_support as fx

        rule = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
        lo, founder, scope, board, citation = fx.owner(seats=5, elected=(), rules=rule, voting=False)
        definition = fx.define_office(lo, founder, "CHAIR", "GOVERNANCE", "Chair", citation,
                                      board_members=True)
        people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in range(1, 5)]
        fx.enable_voting(scope)
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(lo, board, founder, people[1])
        candidate = people[2]
        assignment = fx.office_proposal(lo, founder, candidate, definition, self_proposed=True)
        local = scope | {"circle_uuid": board.circle_uuid, "credential": people[1].credential}
        journey = fx.call(self, local, citation, provision="Chair", place="CHAIR")
        fx.nominate(journey, candidate, assignment=assignment.assignment_uuid)
        ballot = fx.end_preparation_by_rule(journey)
        self.assertEqual(self.facts(ballot)["event_kind"], "ELECTION")
        self.assertFalse(outside_meeting.before_board(lo))
        self.assertNotIn("total", self.facts(ballot)["rules"])
        self.answer(journey, ballot, people[:3], ["QUALIFIED", "QUALIFIED", "NOT_QUALIFIED"])
        facts = self.close(journey, ballot)
        self.assertEqual(facts["event_kind"], "ELECTION")
        result_id = self.results(journey)[0]["act_uuid"]
        shown = cq_reads.result_post(**journey, result_uuid=result_id)
        self.assertIn("3 of 5 eligible took part.", shown["markdown"])
        self.assertNotIn("trustees were in office", shown["markdown"])
        count = facts["count"]
        self.assertNotIn("board_total", count)
        self.assertEqual((count["kind"], count["eligible"], count["participated"], count["winner"]),
                         ("QUALIFIED", 5, 3, str(candidate.identity_id)))

    def test_an_all_trustees_clause_overrides_a_rule_recorded_by_hand(self):
        """The constitution's two-thirds threshold is frozen and needs six of nine, not four of five."""
        words = "Decisions of the trustees are made by a two-thirds majority of the trustees"
        _, scope, people, board = board_with_clause([("majority", words)])
        # INTEVIA switches voting on only while no rule disagrees with a clause, so the rule comes by a later vote.
        self.change_by_vote(scope, people, board, {"threshold_base": "VOTES_CAST", "abstention": True})
        for clear, yes, kind in ((5, 4, "NOT_QUALIFIED_VOTE"), (6, 6, "QUALIFIED")):
            with self.subTest(yes=yes):
                journey, ballot = self.begin(scope, people, board, clear=range(1, clear))
                rules = self.facts(ballot)["rules"]
                self.assertEqual((rules["threshold_base"], rules["threshold"], rules["numerator"], rules["denominator"]),
                                 ("ELIGIBLE", "FRACTION", 2, 3))
                self.assertIn("15", [p["provision"] for p in rules["applied_provisions"]])
                self.answer(journey, ballot, people[:yes], ["QUALIFIED"] * yes)
                self.check_count(self.close(journey, ballot), total=9, eligible=clear, yes=yes, kind=kind)

    def test_a_constitutional_quorum_still_needs_six_to_take_part(self):
        """Five For need one more participant when the constitution requires six, and an abstention suffices."""
        _, scope, people, board = board_with_clause(
            [("majority", MAJORITY), ("quorum", "The quorum is six trustees")])
        self.change_by_vote(scope, people, board, {"abstention": True})
        for abstain, kind in ((0, "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION"), (1, "QUALIFIED")):
            with self.subTest(abstain=abstain):
                journey, ballot = self.begin(scope, people, board, clear=range(1, 6))
                rules = self.facts(ballot)["rules"]
                self.assertEqual((rules["quorum_form"], rules["quorum_value"]), ("ABSOLUTE", 6))
                self.assertIn("16", [p["provision"] for p in rules["applied_provisions"]])
                self.answer(journey, ballot, people[:5 + abstain], ["QUALIFIED"] * 5 + ["ABSTAIN"] * abstain)
                self.check_count(self.close(journey, ballot), total=9, eligible=6, yes=5,
                                 abstain=abstain, required=6, kind=kind,
                                 denominator=9 if abstain else None)

    def test_a_newly_seated_trustee_counts_but_cannot_answer_an_open_ballot(self):
        """Two open votes keep their eight-person roster and deadline; the new ninth seat counts at their close."""
        lo, scope, people, board = self.board(clarity_on=False, size=8, capacity=9)
        first, old = self.begin(scope, people, board)
        second, later = self.begin(scope, people, board)
        saved = [self.facts(old), self.facts(later)]
        candidate = law.add_member(lo)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=candidate)
        offer = board_seats.offer_seat(people[0], lo, member.pk, no_term=True,
                                      members_chose_on=database_now().date())
        self.assertIsNotNone(offer)
        current = board_seats._board(lo)
        board_seats.accept(candidate.credential, lo, current, offer)
        _, request = next((made, request) for made, request in board_seats._open_offers(lo, current)
                          if made.pk == offer.pk)
        board_seats.seat(people[0].credential, lo, offer, request)
        self.assertEqual(len(board_seats._board(lo)["held"]), 9)
        for journey, ballot, opening, yes, kind in (
            (first, old, saved[0], 4, "NOT_QUALIFIED_VOTE"),
            (second, later, saved[1], 5, "QUALIFIED"),
        ):
            self.assertEqual(self.facts(ballot)["deadline"], opening["deadline"])
            self.assertEqual(self.facts(ballot)["roster"], opening["roster"])
            with self.assertRaises(cq.CQRefused):
                self.answer(journey, ballot, [candidate], ["QUALIFIED"])
            self.answer(journey, ballot, people[:yes], ["QUALIFIED"] * yes)
        self.check_count(self.close(first, old), total=9, eligible=8, yes=4, kind="NOT_QUALIFIED_VOTE")
        self.check_count(self.close(second, later), total=9, eligible=8, yes=5, kind="QUALIFIED")

    def test_a_suspended_trustee_counts_in_the_total_and_cannot_answer(self):
        """A suspended trustee still holds the seat: four of nine do not carry, though eight could answer."""
        from tests.test_board_discussion_audience import fixture_membership_state

        lo, scope, people, board = self.board(clarity_on=False)
        journey, ballot = self.begin(scope, people, board)
        fixture_membership_state(lo, people[0], people[-1], models.OrganismMembership.State.SUSPENDED)
        with self.assertRaises(cq.CQRefused):
            self.answer(journey, ballot, [people[-1]], ["QUALIFIED"])
        self.answer(journey, ballot, people[:4], ["QUALIFIED"] * 4)
        self.check_count(self.close(journey, ballot), total=9, eligible=8, yes=4, kind="NOT_QUALIFIED_VOTE")

    def test_a_trustee_seated_after_the_close_is_not_in_a_late_count(self):
        """The result is recorded late, after a ninth trustee is seated: the total is still the eight."""
        lo, scope, people, board = self.board(clarity_on=False, size=8, capacity=9)
        journey, ballot = self.begin(scope, people, board)
        self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 5)
        advance(timedelta(days=20))
        candidate = law.add_member(lo)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=candidate)
        offer = board_seats.offer_seat(people[0], lo, member.pk, no_term=True,
                                      members_chose_on=database_now().date())
        current = board_seats._board(lo)
        board_seats.accept(candidate.credential, lo, current, offer)
        _, request = next((made, request) for made, request in board_seats._open_offers(lo, current)
                          if made.pk == offer.pk)
        board_seats.seat(people[0].credential, lo, offer, request)
        self.assertEqual(len(board_seats._board(lo)["held"]), 9)
        self.assertEqual(self.results(journey), [], "The result must still be due when the ninth is seated.")
        self.check_count(self.close(journey, ballot), total=8, eligible=8, yes=5, kind="QUALIFIED")

    def named_person_vote(self):
        """Create a genuine office vacancy and its one-candidate Board confirmation on nine seats."""
        from tests import election_support as fx, test_sr_office_actions as offices
        from tests.test_election_mandates import ElectionMandateTests
        from src.intevia.services import elections
        from src.intevia.services.organism_role_service import OrganismRoleService

        lo, founder = law.ordinary_birth(offering_choice="COMPLIMENTARY_BETA", board_seats=9)
        terms = {"Treasurer": {"type": "OFFICE", "place": "TREASURER", "body": "GOVERNANCE"}}
        vacancies = {"Interim Treasurer": {"type": "OFFICE", "place": "TREASURER",
            "route": "COOPTION", "authority": "GOVERNANCE", "election": "Treasurer"}}
        rule = fx.provision(founder, lo, terms, vacancies=vacancies)
        definition = fx.define_office(lo, founder, "TREASURER", "GOVERNANCE", "Treasurer", rule,
                                      board_members=True)
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        extras = [boards.seat_trustee(lo, founder, board, n) for n in range(3, 9)]
        _, general, governed, people = ElectionMandateTests.activate_board(self, lo, founder, appoint_chair=True)
        people += extras
        _, chair, third = people[:3]
        assignment = fx.office_proposal(lo, founder, third, definition, self_proposed=True)
        original = fx.call(self, governed, rule, provision="Treasurer", place="TREASURER")
        fx.nominate(original, third, assignment=assignment.assignment_uuid)
        election = fx.open_election(original)
        self.answer(original, election, people, ["QUALIFIED"] * 9)
        self.assertEqual(self.close(original, election)["count"]["kind"], "QUALIFIED")
        models.EssentialCoverageRequirement.objects.create(
            living_organism=lo, roster_version=1, responsibility_domain_code="TREASURY",
            qualifying_role_code="TREASURER", scope=definition.scope, minimum_active_occupants=1,
            effective_from=database_now())
        roles = OrganismRoleService(authority=boards.authority(), clock=database_now)
        helper = offices.SROfficeActionTests()
        helper.actor, helper.organism = founder, lo
        roles.transition_assignment(helper._transition_command(assignment, "END", actor=third))
        end = models.ContextualRoleAssignmentStateEvent.objects.get(assignment=assignment, action="END")
        spec = elections.attachment(organism_uuid=lo.organism_id, **rule, provision="Treasurer",
                                     place="TREASURER", vacancy_uuid=end.event_uuid)
        journey, _, topic = self.topic(governed, title="Fill the recorded vacancy", markdown=spec["text"])
        elections.call(**journey, **rule, version_uuid=topic["version"], request_uuid=uuid4(),
                       provision="Treasurer", place="TREASURER", vacancy_uuid=end.event_uuid)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=chair)
        proposed = roles.propose_assignment(helper._proposal_command(definition, member, actor=chair))
        nomination = fx.nominate(journey, chair, assignment=proposed.assignment_uuid)
        ballot = fx.open_election(journey)
        started, = discussion._rows(
            "SELECT facts FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'", [journey["thread_uuid"]])
        self.assertEqual(started["facts"]["board_clarity_rule"], "SEATED_QUESTIONS",
                         "A named-person Board decision uses the Board Clarity rule, unlike a true election.")
        self.assertEqual(self.facts(ballot)["event_kind"], "DECISION")
        self.assertEqual(self.facts(ballot)["rules"]["total"], "SEATED_AT_CLOSE")
        return general, journey, ballot, people, chair, end.event_uuid, nomination

    def test_three_cannot_confirm_a_named_person_of_nine(self):
        """A named trustee's authority is not conferred by three For of nine."""
        from src.intevia.services import elections

        general, journey, ballot, people, _, ending, _ = self.named_person_vote()
        page = signed_in(people[0]).get(reverse("discussion_topic", args=(
            journey["organism_uuid"], journey["circle_uuid"], journey["thread_uuid"])))
        self.assertContains(page, "5 of the 9 trustees must vote for the proposal.")
        self.answer(journey, ballot, people[:3], ["QUALIFIED"] * 3)
        facts = self.close(journey, ballot)
        self.check_count(facts, total=9, eligible=9, yes=3, kind="NOT_QUALIFIED_VOTE")
        self.assertIsNone(facts["count"]["winner"])
        vacancy, = elections.vacancies(**general, ending_uuid=ending)
        self.assertIsNone(vacancy["filled_by"])

    def test_five_can_confirm_a_named_person_of_nine(self):
        """Five For of nine confirm the one nominee and fill only the cited vacancy."""
        from src.intevia.services import elections

        general, journey, ballot, people, chair, ending, _ = self.named_person_vote()
        self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 5)
        facts = self.close(journey, ballot)
        self.check_count(facts, total=9, eligible=9, yes=5, kind="QUALIFIED")
        self.assertEqual(facts["count"]["winner"], str(chair.identity_id))
        vacancy, = elections.vacancies(**general, ending_uuid=ending)
        self.assertIsNotNone(vacancy["filled_by"])
        basis = elections.authorising_result(**general, event_uuid=vacancy["filled_by"])
        self.assertEqual(basis["person"], str(chair.identity_id))

    def joint_vote(self, yes):
        """Cast a single ballot over the immutable Policy and payment pair and inspect its actual effects."""
        from tests.test_c500_pair_clarity import initiated
        from tests.test_c500_joint_settlement import approvals, settlement_trial

        prepared = boards.ordinary(9, board=True)
        _, _, people, _ = prepared
        signed, journey = initiated(self, clarity=False, prepared_board=prepared)
        cq.mark_prepared(**journey, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        with settlement_trial():
            self.answer(journey, ballot, people[:yes], ["QUALIFIED"] * yes)
            facts = self.close(journey, ballot)
        self.check_count(facts, total=9, eligible=9, yes=yes,
                         kind="QUALIFIED" if yes == 5 else "NOT_QUALIFIED_VOTE")
        self.assertEqual(len(self.results(journey)), 1)
        children = approvals(journey)
        if yes == 5:
            self.assertEqual(facts["disposition"], "APPLIED")
            child, = children
            self.assertTrue(child["same_tx"] and child["same_cut"])
            self.assertEqual(child["position"], 2)
            self.assertEqual(child["result"], child["successor_id"])
        else:
            self.assertEqual(facts["disposition"], "NO_AUTHORITY")
            self.assertEqual(children, [])
            first = models.LibraryResourceVersion.objects.get(pk=signed["head"])
            self.assertEqual(first.resource.current_version_id, signed["head"])

    def test_three_do_not_carry_the_joint_vote(self):
        """A minority cannot put either half of the joint instrument into force."""
        self.joint_vote(3)

    def test_five_carry_one_joint_vote_with_ordered_effects(self):
        """A majority carries once; Policy adoption and the linked payment share the settlement."""
        self.joint_vote(5)

    def test_totals_only_keeps_the_count_without_releasing_names(self):
        """The subscription's totals are the same as named reporting, with the opening privacy rule preserved."""
        import json

        _, scope, people, board = self.board(clarity_on=False, beta=True, changes={"reporting": "TOTALS_ONLY"})
        journey, ballot = self.begin(scope, people, board, conflicts=(8,))
        self.assertEqual(self.facts(ballot)["reporting_rule"]["value"], "TOTALS_ONLY")
        self.change_by_vote(scope, people, board, {"reporting": "NAMED"})
        self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 5)
        hidden = self.close(journey, ballot)
        self.check_count(hidden, total=9, eligible=8, yes=5, kind="QUALIFIED")
        result, = self.results(journey)
        reader = cq_reads.result_post(**journey, result_uuid=result["act_uuid"], tally=True)
        self.assertNotIn("participants", reader)
        self.assertIsNone(reader["tally"]["names"])
        self.assertEqual(reader["reporting_rule"]["value"], "TOTALS_ONLY")
        self.assertEqual(reader["count"]["board_total"], 9)
        for person in people:
            self.assertNotIn(str(person.identity_id), json.dumps(reader, default=str))
        named, new = self.begin(scope, people, board, conflicts=(8,))
        self.answer(named, new, people[:5], ["QUALIFIED"] * 5)
        visible = self.close(named, new)
        self.assertEqual(visible["count"], hidden["count"])

    def test_a_tie_and_abstention_do_not_reduce_the_board_total(self):
        """Four for and four against tie on eight, and a silent seat or abstention is not a vote For."""
        _, scope, people, board = self.board(clarity_on=False, size=8, changes={"abstention": True})
        journey, ballot = self.begin(scope, people, board)
        self.answer(journey, ballot, people, ["QUALIFIED"] * 4 + ["NOT_QUALIFIED"] * 4)
        self.check_count(self.close(journey, ballot), total=8, eligible=8, yes=4, no=4,
                         kind="NOT_QUALIFIED_TIE")
        other, ballot = self.begin(scope, people, board)
        self.answer(other, ballot, people[:6], ["QUALIFIED"] * 4 + ["ABSTAIN"] * 2)
        self.check_count(self.close(other, ballot), total=8, eligible=8, yes=4, abstain=2,
                         kind="NOT_QUALIFIED_VOTE")

    def board_and_coordinator(self):
        """Use the same actual coordinator-loss and restoration fixture as the recovery witnesses."""
        from tests.test_c500_recovery import RecoveryBallotTests
        return RecoveryBallotTests.board_and_coordinator(self)

    def test_recovery_counts_the_saved_answers_at_its_own_cut_once(self):
        """Two saved For on four trustees cannot carry after restoration; later catch-up adds no result."""
        from tests.test_c500_recovery import RecoveryBallotTests, restore
        from tests.test_c500_policy_settlement import policy_trial

        _, journey, last, _, lo, role = RecoveryBallotTests.paused_vote(self)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity__credential=last["credential"])
        restore(lo, role, member)
        with self.assertRaises(cq.CQRefused):
            cq.answer(**last)
        with policy_trial():
            cq.catch_up(credential=last["credential"])
            cq.catch_up(credential=last["credential"])
        result, = self.results(journey)
        self.check_count(result["facts"], total=4, eligible=4, yes=2, kind="NOT_QUALIFIED_VOTE")
        self.assertEqual(cq_reads.vote_status(**journey, ballot_uuid=last["ballot_uuid"])["phase"], "RESULT")

    def test_a_constitutional_votes_cast_clause_keeps_that_base(self):
        """A cited two-thirds rule for those present and voting is not replaced by an all-trustees rule."""
        words = "Decisions are made by a two-thirds majority of the trustees present and voting"
        _, scope, people, board = board_with_clause([("majority", words)])
        journey, ballot = self.begin(scope, people, board, clear=range(1, 5))
        rules = self.facts(ballot)["rules"]
        self.assertEqual((rules["threshold_base"], rules["threshold"], rules["numerator"], rules["denominator"]),
                         ("VOTES_CAST", "FRACTION", 2, 3))
        self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 4 + ["NOT_QUALIFIED"])
        self.check_count(self.close(journey, ballot), total=9, eligible=5, yes=4, no=1,
                         required=5, denominator=5, kind="QUALIFIED")

    def test_withdrawal_of_a_named_nominee_still_ends_without_a_decision(self):
        """Withdrawal ends the named confirmation without installing the nominee or replacing the cited seat."""
        from src.intevia.services import elections

        general, journey, ballot, people, chair, ending, nomination = self.named_person_vote()
        self.answer(journey, ballot, people[:3], ["QUALIFIED"] * 3)
        elections.withdraw(**(journey | {"credential": chair.credential}), nomination_uuid=nomination,
                           request_uuid=uuid4())
        result = self.close(journey, ballot)
        self.assertEqual((result["count"]["kind"], result["count"]["winner"]),
                         ("NO_DECISION_SLATE_CHANGED", None))
        vacancy, = elections.vacancies(**general, ending_uuid=ending)
        self.assertIsNone(vacancy["filled_by"])
