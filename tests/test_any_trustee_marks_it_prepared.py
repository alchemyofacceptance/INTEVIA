"""Any trustee marks prepared a vote that a Coordinator without a seat asked for, and gets no other act by it
(direction 341, his ruling ABH1)."""
import re
from threading import Barrier, Thread
from uuid import uuid4

from django.db import DatabaseError, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models
from src.intevia.services import cq, cq_reads, discussion, discussion_posts as posts
from tests import cq_authority_support as boards
from tests import cq_settings_support as ballots
from tests import test_cq_clarity as clarity
from tests import test_law_acts as law
from tests.test_board_discussion_audience import fixture_membership_state
from tests.test_the_clerk_opens_the_board import Clerk, REFUSED, text
from tests.test_the_coordinator_asks_the_board import ask, newcomer, opened, place
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import switch_voting_on

BUTTON, NOTHING = "Mark as prepared", REFUSED + (DatabaseError,)


def started(**more):
    """An open Board without a Chair, and a vote for a new trustee that its Coordinator without a seat has started."""
    clerk = opened(**more)
    clerk.member = newcomer(clerk)
    clerk.thread = ask(clerk, "fill", clerk.member, no_term=True)
    clerk.topic = reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, clerk.thread])
    return clerk


def by(clerk, person):
    return clerk.scope(person) | {"thread_uuid": clerk.thread}


def prepared(clerk, thread=None):
    return discussion._rows("SELECT actor_id,authority_source AS source FROM public.core_cqact WHERE thread_uuid=%s AND operation='PREPARED'",
                            [thread or clerk.thread])


def form(client, clerk):
    """The confirmation that the button opens, and the fields that its own button sends."""
    page = client.get(clerk.topic + "?prepare=1").content.decode()
    part = page[page.index('id="prepare"'):]
    return (re.search(r'action="([^"]+)"', part)[1], {"vote_command": re.search(r'name="vote_command" value="([^"]+)"', part)[1]}, text_of(page))


def text_of(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


@override_settings(ALLOWED_HOSTS=["testserver"])
class AnyTrusteeMarksItPreparedTests(TransactionTestCase):
    def test_from_the_ask_to_the_offer_with_no_wait(self):
        """The road of box 1 again. A trustee presses by the page, all three are clear, they vote, and the seat can be offered."""
        clerk = started()
        me = clerk.trustees[1]
        client = signed_in(me)
        shown = text(client.get(clerk.topic))
        self.assertIn("asked without a seat on the Board. Any trustee can mark it prepared.", shown)
        self.assertIn(BUTTON, shown)
        action, fields, prompt = form(client, clerk)
        self.assertNotIn("can still edit the wording", prompt)
        self.assertEqual(client.post(action, fields).status_code, 303)
        theirs = by(clerk, me)
        version = cq.phase(**theirs)["version"]
        for person in clerk.trustees:
            cq.confirm_clarity(**by(clerk, person), request_uuid=uuid4(), version_uuid=version)
        ballots.settle(theirs, cq_reads.vote_status(**theirs)["ballot"], clerk.trustees)
        carried, = board_seats.decisions(clerk.lo, board_seats._board(clerk.lo), clerk.person, "fill", clerk.member)
        self.assertTrue(board_seats.offer_seat(clerk.person, clerk.lo, clerk.member, decision=str(carried["result"]), no_term=True))
        due = discussion._rows("SELECT 1 AS n FROM public.core_cqact WHERE thread_uuid=%s AND operation='PREPARATION_DUE'", [clerk.thread])
        self.assertEqual(due, [], "No deadline moved it on.")

    def test_the_record_says_a_trustee_pressed(self):
        """Their name, as a trustee, with their own place on the Board. Not the author's record and not the Chair's."""
        clerk = started()
        me = clerk.trustees[2]
        cq.mark_prepared(**by(clerk, me), request_uuid=uuid4())
        seat = models.CircleParticipation.objects.get(circle=clerk.board, membership_id=place(clerk, me))
        self.assertEqual(prepared(clerk), [{"actor_id": me.pk, "source": {
            "kind": "MEMBER", "reference": me.pk, "route": "BOARD_TRUSTEE", "place": str(seat.participation_uuid)}}])
        entered = discussion._rows("""SELECT e.enterer_identity_id AS person FROM public.core_livingorganismevent e
            JOIN public.core_cqact a ON a.act_uuid=e.event_uuid WHERE a.thread_uuid=%s AND a.operation='PREPARED'""", [clerk.thread])
        self.assertEqual(entered, [{"person": me.pk}])

    def test_two_trustees_at_the_same_moment_make_one_act(self):
        """Each has the confirmation open and presses. One act is recorded, and the other person is told that it is done."""
        clerk = started()
        pressing = [(client, *form(client, clerk)[:2]) for client in map(signed_in, clerk.trustees[:2])]
        together, answers = Barrier(2), []

        def press(client, action, fields):
            try:
                together.wait(20)
                answers.append(client.post(action, fields))
            finally:
                connections.close_all()
        both = [Thread(target=press, args=one) for one in pressing]
        [one.start() for one in both]
        [one.join(60) for one in both]
        self.assertEqual((sorted(one.status_code for one in answers), len(prepared(clerk))), ([303, 409], 1))
        told = next(text_of(one.content.decode()) for one in answers if one.status_code == 409)
        self.assertIn("This vote has already been marked as prepared.", told)

    def test_any_other_vote_is_prepared_by_whom_it_was(self):
        """A trustee's own Suggestion, and an ending that a trustee asked for: another trustee has no button and is refused."""
        clerk = started()
        author, other = clerk.trustees[:2]
        journey, _, opening = clarity.CQClarityTests.topic(self, clerk.scope(author))
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        ending = ask(clerk, "end", place(clerk, clerk.trustees[2]), author, last_day=models.BoardVoteSubject.objects.get().started_at.date())
        for thread in (journey["thread_uuid"], ending):
            with self.subTest(thread):
                page = reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, thread])
                self.assertNotIn(BUTTON, text(signed_in(other).get(page)))
                # No Chair, no Coordinator with a seat and no Board's Coordinator: nobody but the author is promised (0259).
                self.assertIn("Its author can mark it prepared", text(signed_in(other).get(page)))
                self.assertIn("The Board has no Chair.", text(signed_in(other).get(page)))
                with self.assertRaises(cq.CQRefused) as said:
                    cq.mark_prepared(**clerk.scope(other), thread_uuid=thread, request_uuid=uuid4())
                self.assertEqual((said.exception.code, prepared(clerk, thread)), ("CQ_PREPARE_SUGGESTION", []))
                cq.mark_prepared(**clerk.scope(author), thread_uuid=thread, request_uuid=uuid4())
                self.assertEqual(prepared(clerk, thread)[0]["source"], {"kind": "MEMBER", "reference": author.pk, "route": "PREPARED"})

    def test_a_trustee_gets_no_other_act_by_it(self):
        """In preparation and after it: no withdrawing, no edit, no extending, no closing, no early vote, and no second press."""
        clerk = started()
        me = by(clerk, clerk.trustees[0])
        first, = discussion._rows("SELECT p.post_uuid AS post,t.category_uuid AS category,p.version_uuid AS version FROM public.discp_posts p "
                                  "JOIN public.core_discthread t USING(thread_uuid) WHERE p.thread_uuid=%s AND p.post_number=1", [clerk.thread])
        board, = discussion._rows("SELECT board_uuid AS id FROM public.core_discboard WHERE circle_id=%s", [clerk.board.pk])

        def straight(op):
            with transaction.atomic():
                return discussion._rows("SELECT public.cq_source(%s,%s,%s,%s,%s,public.intevia_clock_statement()) AS said",
                                        [clerk.lo.pk, board["id"], clerk.thread, op, clerk.trustees[0].pk])
        acts = {
            "withdraw": lambda: cq.withdraw(**me, request_uuid=uuid4()), "extend": lambda: cq.extend_clarity(**me, request_uuid=uuid4()),
            "close": lambda: cq.close_without_vote(**me, request_uuid=uuid4()), "open early": lambda: cq.finish_clarity(**me, request_uuid=uuid4()),
            "open the vote": lambda: cq.open_vote(**me, request_uuid=uuid4()),
            "edit": lambda: posts.edit_post(**me, category_uuid=first["category"], request_uuid=uuid4(), post_uuid=first["post"],
                                            predecessor=first["version"], markdown="Other words"),
            **{"straight " + op: lambda op=op: straight(op) for op in ("WITHDRAW", "EXTEND", "CLOSE", "PROCEED", "OPEN_VOTE")},
        }
        for when in ("in preparation", "in Clarity"):
            for name, act in acts.items():
                with self.subTest(f"{name}, {when}"), self.assertRaises(NOTHING):
                    act()
            if when == "in preparation":
                self.assertEqual(straight("PREPARED")[0]["said"]["route"], "BOARD_TRUSTEE")
                cq.mark_prepared(**me, request_uuid=uuid4())
        with self.assertRaises(cq.CQRefused) as said:
            cq.mark_prepared(**me, request_uuid=uuid4())
        self.assertEqual((said.exception.code, len(prepared(clerk))), ("CQ_PREPARATION", 1))

    def test_who_still_cannot_press(self):
        """The Coordinator without a seat, a member, another organisation's trustee, a restricted trustee, and one whose place has ended."""
        clerk, elsewhere = started(), opened()
        gone, restricted = clerk.trustees[0], clerk.trustees[1]
        fixture_membership_state(clerk.lo, clerk.person, restricted, models.OrganismMembership.State.RESTRICTED)
        board_seats.give_notice(gone.credential, clerk.lo, board_seats._board(clerk.lo), place(clerk, gone))
        self.assertNotIn(place(clerk, gone), [member for _, member in board_seats._board(clerk.lo)["held"]])
        for name, person in {"the Coordinator": clerk.person, "a member": law.add_member(clerk.lo), "another Board's": elsewhere.trustees[0],
                             "restricted": restricted, "a place that has ended": gone}.items():
            with self.subTest(name):
                self.assertNotIn(BUTTON, text(signed_in(person).get(clerk.topic)))
                with self.assertRaises(NOTHING):
                    cq.mark_prepared(**by(clerk, person), request_uuid=uuid4())
        self.assertEqual(prepared(clerk), [])
        cq.mark_prepared(**by(clerk, clerk.trustees[2]), request_uuid=uuid4())
        self.assertEqual(len(prepared(clerk)), 1)

    def test_the_chair_keeps_what_they_have(self):
        """A Chair in office marks it prepared as Chair, and the record says so."""
        clerk = Clerk(voting=False)
        boards.appoint_board_chairs(clerk.lo, clerk.person, clerk.trustees[0])
        switch_voting_on(clerk.client, clerk.lo)
        clerk.press()
        clerk.org, chair = clerk.lo.organism_id, clerk.trustees[0]
        clerk.thread = ask(clerk, "fill", newcomer(clerk), no_term=True)
        cq.mark_prepared(**by(clerk, chair), request_uuid=uuid4())
        self.assertEqual(prepared(clerk)[0]["source"]["route"], "BOARD_CHAIR")
