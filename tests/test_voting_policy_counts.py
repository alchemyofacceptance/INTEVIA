"""Direction 817, box 1: once the Board has adopted its voting Policy, each later vote of the Board is counted by it."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models
from intevia.test_postgresql_backend.clock import advance
from src.intevia.services import cq, cq_reads, discussion, first_laws
from src.intevia.services import voting_policy as policy
from src.intevia.services.clock import database_now
from tests import cq_authority_support as boards
from tests import test_law_acts as laws
from tests import test_board_discussion_count as counting
from tests import test_meeting_open as meeting
from tests.test_uc1_office_page import signed_in

FILM = dict(clarity="on", clear="answers", days=5, abstain=True, total="all", carried="half")
CAST, PART = FILM | dict(total="cast"), FILM | dict(total="part")
JOINS = "A trustee who joins while a vote is open cannot vote on it."
JOINS_TOTAL = "A trustee who joins while a vote is open counts in the total, but cannot vote on it."


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TheVotingPolicyCountsTests(TransactionTestCase):
    for _name in ("topic", "board", "facts", "results", "begin", "answer", "close", "check_count"):
        locals()[_name] = vars(counting.BoardDiscussionCountTests)[_name]

    def ask(self, lo, scope, people, board, values):
        # As P4 will: the kept text is published as the Policy's own words, and the Board is asked to adopt it.
        discussion.ensure_board(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        row, key = policy.write(lo, values), uuid4()
        version = first_laws.draft(**scope, key=key, law_class="POLICY", content=row.text, family="GOVERNANCE")
        first_laws.publish(**scope, key=key, version=version)
        reference = version.resource.resource_id
        made = first_laws.question(lo.organism_id, reference)
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope, circle_uuid=board.circle_uuid)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        thread = first_laws.put(**scope, circle_uuid=board.circle_uuid, category_uuid=category, key=key, reference=reference,
                                law_class="POLICY", content=row.text, heading=made["title"], markdown=made["words"])
        return row, scope | {"circle_uuid": board.circle_uuid, "thread_uuid": thread}

    def open(self, journey, people):
        cq.mark_prepared(**journey, request_uuid=uuid4())
        if cq.phase(**journey)["phase"] == "CLARITY":
            for person in people[1:]:
                cq.confirm_clarity(**(journey | {"credential": person.credential}), request_uuid=uuid4(), version_uuid=cq.phase(**journey)["version"])
        return cq_reads.vote_status(**journey)["ballot"]

    def adopt(self, lo, scope, people, board, values):
        row, journey = self.ask(lo, scope, people, board, values)
        ballot = self.open(journey, people)
        self.answer(journey, ballot, people, ["QUALIFIED"] * len(people))
        self.assertEqual(self.close(journey, ballot)["disposition"], "APPLIED")
        return row, self.facts(ballot)["rules"]

    def vote(self, scope, people, board, yes, no=0, abstain=0, clear=None):
        journey, ballot = self.begin(scope, people, board, clear=clear)
        self.answer(journey, ballot, people[:yes + no + abstain], ["QUALIFIED"] * yes + ["NOT_QUALIFIED"] * no + ["ABSTAIN"] * abstain)
        return journey, ballot, self.close(journey, ballot)

    def join(self, lo, founder):
        # A new trustee takes a seat on the Board by INTEVIA's own offer, while a vote is open.
        person = laws.add_member(lo)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=person)
        offer, held = board_seats.offer_seat(founder, lo, member.pk, no_term=True, members_chose_on=database_now().date()), board_seats._board(lo)
        board_seats.accept(person.credential, lo, held, offer)
        request = next(request for made, request in board_seats._open_offers(lo, held) if made.pk == offer.pk)
        board_seats.seat(founder.credential, lo, offer, request)
        return person

    def days(self, ballot):
        row, = discussion._rows("SELECT effective_at, (facts->>'deadline')::timestamptz AS ends FROM public.core_cqact WHERE act_uuid=%s", [ballot])
        return (row["ends"] - row["effective_at"]) / timedelta(days=1)

    def says(self, lo, board, journey, ballot, person):
        act = next(r["act_uuid"] for r in self.results(journey) if r["facts"]["ballot"] == str(ballot))
        return signed_in(person).get(reverse("discussion_result", args=(lo.organism_id, board.circle_uuid, journey["thread_uuid"], act)), follow=True)

    def test_nine_trustees_adopt_the_films_policy_and_a_second_takes_its_place(self):
        """The adopting vote and a vote already begun keep the rules from before; each later vote is counted by the Policy then in force, and its page names it."""
        lo, scope, people, board = self.board()
        begun, _, topic = self.topic(scope | {"circle_uuid": board.circle_uuid})
        cq.put_forward(**begun, request_uuid=uuid4(), version_uuid=topic["version"])
        first, before = self.adopt(lo, scope, people, board, FILM)
        self.assertNotIn("voting_policy", before)
        self.assertEqual((before["vote_days"], before["abstention"]), (7, False))
        old = self.open(begun, people)
        self.assertEqual((self.days(old), "voting_policy" in self.facts(old)["rules"]), (7, False), "It started before the Policy.")
        for yes, abstain, kind in ((5, 4, "QUALIFIED"), (4, 1, "NOT_QUALIFIED_VOTE")):
            journey, ballot, result = self.vote(scope, people, board, yes, abstain=abstain)
            self.check_count(result, total=9, eligible=9, yes=yes, abstain=abstain, kind=kind)
        self.assertEqual(self.days(ballot), 5)
        held = self.facts(ballot)["rules"]["voting_policy"]
        self.assertEqual((held["text"], held["version"]), (str(first.text_uuid), 1))
        page = self.says(lo, board, journey, ballot, people[2])
        self.assertContains(page, "Counted by the Board’s voting Policy, version 1, adopted on ")
        rules = signed_in(people[2]).get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertContains(rules, "Board Policy · Version 1</a>")
        kept, kept_ballot = self.begin(scope, people, board)
        second, under = self.adopt(lo, scope, people, board, CAST | dict(days=3, carried="two_thirds"))
        self.assertEqual((under["voting_policy"]["version"], under["vote_days"]), (1, 5))
        journey, ballot, result = self.vote(scope, people, board, 4, no=2)
        self.check_count(result, total=9, eligible=9, yes=4, no=2, required=5, denominator=6, kind="QUALIFIED")
        self.assertEqual((self.days(ballot), self.facts(ballot)["rules"]["voting_policy"]["text"]), (3, str(second.text_uuid)))
        self.assertContains(self.says(lo, board, journey, ballot, people[2]), "voting Policy, version 1, adopted on ")  # A law of its own here: the number is that law's own (0651).
        self.assertEqual(self.facts(kept_ballot)["rules"]["voting_policy"]["version"], 1)

    def test_a_trustee_who_joins_an_open_vote_is_counted_as_the_policys_own_sentence_says(self):
        """Capture ARI: five for, four against and one new trustee do not carry among all trustees, and carry among the votes cast and among those taking part; the new trustee cannot vote in any of the three."""
        for values, sentence, denominator, kind in ((FILM, JOINS_TOTAL, 10, "NOT_QUALIFIED_VOTE"), (CAST, JOINS, 9, "QUALIFIED"), (PART, JOINS, 9, "QUALIFIED")):
            with self.subTest(total=values["total"]):
                lo, scope, people, board = self.board(size=9, capacity=10)
                row, _ = self.adopt(lo, scope, people, board, values)
                self.assertEqual([line for line in row.text.splitlines() if "joins while" in line], [sentence])
                journey, ballot = self.begin(scope, people, board)
                self.answer(journey, ballot, people[:8], ["QUALIFIED"] * 5 + ["NOT_QUALIFIED"] * 3)
                late = self.join(lo, people[0])
                with self.assertRaises(cq.CQRefused):
                    self.answer(journey, ballot, [late], ["QUALIFIED"])
                self.answer(journey, ballot, people[8:], ["NOT_QUALIFIED"])
                self.check_count(self.close(journey, ballot), total=10, eligible=9, yes=5, no=4, denominator=denominator, kind=kind,
                                 required=0 if values is FILM else 6)

    def test_a_board_of_three_counts_by_a_policy_without_clarity(self):
        """Three trustees without Clarity: two votes carry, one does not, and the vote opens as soon as the Suggestion is prepared."""
        lo, scope, people, board = self.board(size=3)
        self.adopt(lo, scope, people, board, {k: v for k, v in FILM.items() if k != "clear"} | dict(clarity="off", abstain=False))
        for yes, no, kind in ((2, 1, "QUALIFIED"), (1, 0, "NOT_QUALIFIED_VOTE")):
            journey, ballot, result = self.vote(scope, people, board, yes, no=no)
            self.check_count(result, total=3, eligible=3, yes=yes, no=no, kind=kind)
            self.assertIs(self.facts(ballot)["rules"]["clarity_stage"], False)

    def test_a_clause_of_the_constitution_is_never_overridden(self):
        """A clause that counts all the trustees, and one that lets nobody abstain, stay where the Policy says otherwise, and the page names both."""
        lo, scope, people, board = counting.board_with_clause([("majority", counting.MAJORITY), ("other", "A trustee may not abstain")])
        self.adopt(lo, scope, people, board, CAST | dict(carried="two_thirds", abstain=True))
        journey, ballot, result = self.vote(scope, people, board, 4, no=1)
        self.check_count(result, total=9, eligible=9, yes=4, no=1, kind="NOT_QUALIFIED_VOTE")
        rules = self.facts(ballot)["rules"]
        self.assertEqual((rules["threshold_base"], rules["threshold"], rules["quorum_form"], rules["vote_days"]), ("ELIGIBLE", "MAJORITY", "NO_FLOOR", 5))
        self.assertIs(rules["abstention"], False, "The answer about abstaining was read from a clause.")
        self.assertContains(self.says(lo, board, journey, ballot, people[2]), "Counted by the constitution where it sets a rule, and otherwise by the Board’s voting Policy, version 1")

    def test_the_board_is_asked_to_confirm_the_rules_that_its_policy_gives(self):
        """With a Policy in force, the motion that confirms the constitution with its rules, and Support's look, name the Policy's rules and not the ones before it."""
        from core import board_confirmation, rules_in_force, support_look_pages
        lo, scope, people, board = counting.board_with_clause([("majority", counting.MAJORITY)], seats=3)
        self.adopt(lo, scope, people, board, CAST | dict(days=3, carried="two_thirds"))
        lines = {row["line"]: row for row in rules_in_force.read(lo) if row["body"] == "BOARD"}
        self.assertEqual({line: lines[line]["source"] for line in ("lasts", "abstain", "participates", "carried", "base")},
                         dict(lasts="policy", abstain="policy", participates="policy", carried="check", base="check"), "A clause stays above the Policy.")
        place = {"circle_uuid": board.circle_uuid}
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope, **place)["categories"] if c["functional_code"] == "DISCUSSION")
        thread = board_confirmation.open_vote(scope["credential"], lo.organism_id, (board.circle_uuid, category))
        page = signed_in(people[1]).get(reverse("discussion_topic", args=[lo.organism_id, board.circle_uuid, thread]))
        self.assertContains(page, "How long a vote lasts — 3 days.")
        self.assertContains(page, "From the Board’s voting Policy, adopted on ")
        self.assertIn(("The Board: days a vote is open", 3), support_look_pages.voting(lo, database_now())["facts"])

    def test_a_policy_that_the_board_gave_other_words_is_not_said_to_have_ended(self):
        """Where the Board revises its voting Policy in words of its own, no vote follows it, and the page says why."""
        from src.intevia.services import policy_proposals
        from tests.test_c500_mandates import read_mandate
        lo, scope, people, board = self.board(size=3, clarity_on=False)
        row, _ = self.adopt(lo, scope, people, board, {k: v for k, v in FILM.items() if k != "clear"} | dict(clarity="off"))
        law, writer = policy.adopted(lo), people[1]
        place = {"credential": writer.credential, "organism_uuid": lo.organism_id, "circle_uuid": board.circle_uuid}
        journey = place | {"thread_uuid": policy_proposals.start_revision(
            title="Ten days", **place, binding=law["binding"], head=law["law_version"], text_basis=law["law_version"], origin_kind="POLICY",
            request_uuid=uuid4(), wording=row.text.replace("up to 5 days", "up to 10 days"), author_ids=sorted([people[0].pk, writer.pk]), affirm=True)}
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [journey["thread_uuid"]])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(journey))
        ballot = self.open(journey, people)
        self.answer(journey, ballot, people, ["QUALIFIED"] * 3)
        self.assertEqual(self.close(journey, ballot)["disposition"], "APPLIED")
        page = signed_in(people[2]).get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertContains(page, "The Board has changed the words of the Board’s voting Policy, version 1")
        self.assertNotContains(page, "has ended")

    def test_only_a_board_vote_in_discussion_asks_for_it_and_other_words_are_not_in_force(self):
        """The members' vote keeps its own rules, and a Policy whose words INTEVIA no longer writes counts for nothing and the page says so."""
        lo, scope, people, board = self.board()
        self.adopt(lo, scope, people, board, CAST | dict(days=3))
        _, ballot = self.begin(scope, people)
        self.assertEqual((self.days(ballot), "voting_policy" in self.facts(ballot)["rules"]), (7, False))
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_get_functiondef('public.board_voting_policy_text(jsonb)'::regprocedure)")
            original, = cursor.fetchone()
            try:
                cursor.execute(original.replace("A tied Suggestion does not pass.", "A tied Suggestion never passes."))
                self.assertEqual(policy.adopted(lo)["state"], "OTHER_WORDS")
                page = signed_in(people[2]).get(reverse("voting_rules", args=[lo.organism_id]))
                self.assertContains(page, "The Board’s voting Policy is not in force")
                _, other = self.begin(scope, people, board)
                self.assertEqual((self.days(other), "voting_policy" in self.facts(other)["rules"]), (7, False))
            finally:
                cursor.execute(original)
        self.assertEqual(policy.adopted(lo)["state"], "IN_FORCE")

    def test_clarity_under_the_policy_holds_a_question_extends_once_and_needs_what_it_says(self):
        """An open question holds the vote, Clarity is extended once and not twice, and the Chair then goes on; under "every trustee" one silent trustee means no vote."""
        lo, scope, people, board = self.board(size=5)
        self.adopt(lo, scope, people, board, FILM)
        chair = {"credential": people[0].credential}  # No Chair is seated, and the founder stands in.

        def begun(clear, asks=None):
            journey, _, topic = self.topic(scope | {"circle_uuid": board.circle_uuid})
            cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
            cq.mark_prepared(**journey, request_uuid=uuid4())
            for person in clear:
                cq.confirm_clarity(**(journey | {"credential": person.credential}), request_uuid=uuid4(), version_uuid=topic["version"])
            if asks:
                cq.raise_clarity_question(**(journey | {"credential": asks.credential}), request_uuid=uuid4(), version_uuid=topic["version"])
            return journey

        def refused(act, journey):
            with self.assertRaises(cq.CQRefused) as told:
                act(**(journey | chair), request_uuid=uuid4())
            return told.exception.code
        held = begun(people[1:4], people[4])
        self.assertEqual(refused(cq.finish_clarity, held), "CQ_OPEN_QUESTION")
        advance(timedelta(days=7, seconds=1))
        self.assertEqual(refused(cq.finish_clarity, held), "CQ_OPEN_QUESTION")
        cq.extend_clarity(**(held | chair), request_uuid=uuid4())
        advance(timedelta(days=7, seconds=1))
        self.assertEqual(refused(cq.extend_clarity, held), "CQ_EXTENDED_ONCE")
        cq.finish_clarity(**(held | chair), request_uuid=uuid4())
        opened = self.facts(cq_reads.vote_status(**held)["ballot"])
        self.assertEqual((len(opened["roster"]), opened["rules"]["voting_policy"]["version"]), (4, 1))
        few = begun(people[1:2])
        advance(timedelta(days=11))
        cq.catch_up(credential=people[0].credential)
        self.assertEqual(cq_reads.vote_status(**few)["result"]["count"]["kind"], "NO_DECISION_CLARITY_THRESHOLD")
        self.adopt(lo, scope, people, board, FILM | dict(clear="all"))
        silent = begun(people[1:4])
        advance(timedelta(days=7, seconds=1))
        self.assertEqual(refused(cq.finish_clarity, silent), "CQ_CDPT")
        advance(timedelta(days=4))
        cq.catch_up(credential=people[0].credential)
        self.assertEqual(cq_reads.vote_status(**silent)["result"]["count"]["kind"], "NO_DECISION_CLARITY_THRESHOLD")


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class AMeetingKeepsItsOwnRulesTests(meeting.Ballot, TransactionTestCase):
    def test_a_vote_at_a_board_meeting_counts_by_its_eight_rules_with_a_policy_in_force(self):
        """A vote at a Board meeting opens by the same rules after the Board has adopted a Policy for Discussion."""
        self.opened()
        rules = self.facts(self.ballot)["facts"]["rules"]
        plain, asked = type(self).topic, TheVotingPolicyCountsTests()

        def adopted_first(*args, **more):
            asked.adopt(self.lo, {key: self.scope[key] for key in ("credential", "organism_uuid")}, self.people, self.m.board, CAST | dict(days=3, carried="everyone"))
            self.assertEqual(policy.adopted(self.lo)["state"], "IN_FORCE")
            return plain(self, *args, **more)
        with patch.object(self, "topic", adopted_first):
            self.opened()
        self.assertEqual(self.facts(self.ballot)["facts"]["rules"], rules)
