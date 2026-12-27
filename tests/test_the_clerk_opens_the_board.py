"""The Organisation Coordinator opens the Board without a seat on it, and nothing else comes with it (direction 317, his ruling AAK1)."""
from threading import Barrier, Thread
from unittest import mock
from uuid import uuid4

from django.db import connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models
from src.intevia.services import circle_commands, cq, cq_reads, discussion, discussion_posts as posts
from src.intevia.services import organism_office_consent_service as consents, organism_role_service as roles
from src.intevia.services.clock import database_now
from tests import cq_settings_support as ballots
from tests import test_are_you_yourself_on_that_board as asked
from tests import test_cq_clarity as clarity
from tests import test_founding_birth as births
from tests import test_law_acts as law
from tests import test_sr_office_actions as offices
from tests.cq_authority_support import authority
from tests.test_board_discussion_audience import fixture_membership_state
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import switch_voting_on

text = asked.text
OPEN = "The Board is open and can vote."


def seat(lo, coordinator, member):
    """The Coordinator offers, the member accepts, the Coordinator seats them, by the pages."""
    place = models.OrganismMembership.objects.get(living_organism=lo, identity=member)
    coordinator.post(reverse("board_seat_offer_make", args=[lo.organism_id]), {"member": place.pk, "no_term": "yes"})
    offer = models.BoardSeatOffer.objects.get(membership=place)
    signed_in(member).post(reverse("board_seat_offer", args=[lo.organism_id, offer.offer_uuid]), {"answer": "accept"})
    coordinator.post(reverse("board_seat_confirm", args=[lo.organism_id, offer.offer_uuid]), follow=True)


def appoint_second_coordinator(lo, founder):
    """A second Organisation Coordinator, appointed and consenting by main's own commands, before voting is on."""
    fx = offices.SROfficeActionTests()
    fx.organism, fx.actor = lo, founder
    fx.consent = consents.OfficeAppointmentConsentService(authority=authority(), clock=database_now)
    fx.roles = roles.OrganismRoleService(authority=authority(), clock=database_now)
    office = models.ContextualRoleAssignment.objects.get(
        membership__identity=founder, membership__living_organism=lo, circle__isnull=True, role_definition__code="COORDINATOR")
    member = law.add_member(lo)
    fx._appoint(office.role_definition, models.OrganismMembership.objects.get(living_organism=lo, identity=member))
    return member, lambda: fx.roles.transition_assignment(fx._transition_command(office, "END", founder))


class Clerk:
    """An organisation whose Coordinator holds no seat on its Board of five."""

    def __init__(self, seated=3, voting=True, second=False, birth_chair_choice=False, first=None):
        """``first`` is called with the organisation and its founder while the founder is the only member."""
        self.lo, self.person = law.ordinary_birth(offering_choice="FREE", board_seats=5, seat_founder=False,
                                                  birth_chair_choice=birth_chair_choice)
        self.client = signed_in(self.person)
        if first:
            first(self.lo, self.person)
        self.trustees = [law.add_member(self.lo) for _ in range(seated)]
        for member in self.trustees:
            seat(self.lo, self.client, member)
        self.board = board_seats._board(self.lo)["circle"]
        if second:
            self.second, self.end_first = appoint_second_coordinator(self.lo, self.person)
        if voting:
            switch_voting_on(self.client, self.lo)

    def scope(self, person=None):
        return dict(credential=(person or self.person).credential, organism_uuid=self.lo.organism_id, circle_uuid=self.board.circle_uuid)

    def activate(self, person=None, key=None):
        return circle_commands.activate(**self.scope(person), request_uuid=key or uuid4())

    def press(self, client=None):
        return (client or self.client).post(reverse("board_open", args=[self.lo.organism_id]), follow=True)

    def recorded(self):
        """Openings of the Board, its discussions, and the acts on them."""
        return (models.CircleStateEvent.objects.filter(circle=self.board, action="ACTIVATE").count(),
                discussion._rows("SELECT count(*) AS n FROM public.core_discboard WHERE circle_id=%s", [self.board.pk])[0]["n"],
                discussion._rows("SELECT count(*) AS n FROM public.core_discact a JOIN public.core_discboard b USING(board_uuid) "
                                 "WHERE b.circle_id=%s", [self.board.pk])[0]["n"])

    def opening(self):
        return discussion._rows("SELECT a.actor_id,a.operation,a.authority_source FROM public.core_discact a "
                                "JOIN public.core_discboard b ON b.creation_act=a.act_uuid WHERE b.circle_id=%s", [self.board.pk])[0]

    def rule(self, circle=None, person=None):
        """What the one new rule answers, asked straight."""
        return discussion._rows("SELECT public.disc_board_opening(%s,%s,%s,public.intevia_clock_statement()) AS said",
                                [self.lo.pk, (circle or self.board).pk, (person or self.person).pk])[0]["said"]


NOTHING = (0, 0, 0)
REFUSED = (circle_commands.CircleAccessRefused, discussion.DiscussionRefused, discussion.DiscussionUnavailable, cq.CQRefused)


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheClerkOpensTheBoardTests(TransactionTestCase):
    def refused(self, clerk, act, held=NOTHING):
        with self.assertRaises(REFUSED) as said:
            act()
        self.assertEqual(clerk.recorded(), held)
        return str(said.exception)

    def test_the_clerk_opens_the_board_and_the_record_says_as_what(self):
        """Opened by the ordinary press. The record names the person, the office they opened it by, and no seat."""
        clerk = Clerk()
        self.assertIn(OPEN, text(clerk.press()))
        self.assertEqual(clerk.recorded(), (1, 1, 1))
        opened, = discussion._rows("SELECT event_uuid,enterer_identity_id FROM public.core_circlestateevent "
                                   "WHERE circle_id=%s AND action='ACTIVATE'", [clerk.board.pk])
        office = models.ContextualRoleAssignment.objects.get(
            membership__identity=clerk.person, membership__living_organism=clerk.lo, circle__isnull=True, role_definition__code="COORDINATOR")
        act = clerk.opening()
        self.assertEqual((opened["enterer_identity_id"], act["actor_id"], act["operation"]), (clerk.person.pk, clerk.person.pk, "PROVISION"))
        self.assertEqual(act["authority_source"], {
            "kind": "OFFICE", "route": "BOARD_OPENING", "reference": str(office.assignment_uuid),
            "organism": str(clerk.lo.organism_id), "circle": None, "opening": str(opened["event_uuid"])})
        self.assertFalse(models.CircleParticipation.objects.filter(circle=clerk.board, membership__identity=clerk.person).exists())

    def test_a_coordinator_with_a_seat_opens_it_as_before(self):
        """Their record reads as it always did: by the rule for a person with a place."""
        clerk = Clerk()
        seat(clerk.lo, clerk.client, clerk.person)
        self.assertIn(OPEN, text(clerk.press()))
        self.assertEqual(clerk.opening()["authority_source"], {"kind": "RULE", "reference": "HG:DISC1:D1:20261106", "route": "PROVISION"})

    def test_nobody_else_opens_it(self):
        """A trustee and a member who are no Coordinator, and the Coordinator of another organisation."""
        clerk, other = Clerk(), Clerk(seated=0, voting=False)
        for name, person in (("trustee", clerk.trustees[0]), ("member", law.add_member(clerk.lo)), ("another organisation's", other.person)):
            with self.subTest(name):
                self.refused(clerk, lambda: clerk.activate(person))
                if person not in clerk.trustees:  # A trustee has a place, and main has always let them.
                    self.refused(clerk, lambda: discussion.ensure_board(**clerk.scope(person), request_uuid=uuid4()))
                clerk.press(signed_in(person))
                self.assertEqual(clerk.recorded(), NOTHING)

    def test_too_few_seated_or_voting_off_is_refused_as_before(self):
        for name, clerk in (("two seated", Clerk(seated=2)), ("voting off", Clerk(voting=False))):
            with self.subTest(name):
                self.refused(clerk, clerk.activate)
                self.assertNotIn(OPEN, text(clerk.press()))
                self.assertEqual(clerk.recorded(), NOTHING)

    def test_an_office_that_has_ended_opens_nothing(self):
        """The new Coordinator opens it. The one before, whose office has ended, does not."""
        clerk = Clerk(second=True)
        after = clerk.second
        clerk.end_first()
        self.refused(clerk, clerk.activate)
        clerk.activate(after)
        self.assertEqual((clerk.recorded(), clerk.opening()["actor_id"]), ((1, 1, 1), after.pk))

    def test_a_suspended_or_restricted_coordinator_opens_nothing(self):
        for state in (models.OrganismMembership.State.SUSPENDED, models.OrganismMembership.State.RESTRICTED):
            with self.subTest(state):
                clerk = Clerk(second=True)
                after = clerk.second
                fixture_membership_state(clerk.lo, clerk.person, after, state)
                self.refused(clerk, lambda: clerk.activate(after))

    def test_the_discussion_alone_is_never_opened(self):
        """Not before the Board is opened. Not afterwards either, where a Board stands open without one: that is another act."""
        clerk = Clerk()
        alone = lambda: discussion.ensure_board(**clerk.scope(), request_uuid=uuid4())
        self.refused(clerk, alone)
        with mock.patch.object(circle_commands, "_open_circle_discussion"):
            clerk.activate()
        self.refused(clerk, alone, (1, 0, 0))
        self.assertIsNone(clerk.rule())

    def test_the_rule_answers_for_a_board_and_in_that_act_alone(self):
        """Asked straight, inside the act: yes for the person who opens the Board, no for anybody else. After it: no. For an ordinary Circle, born in this very act by this very person: no."""
        clerk = Clerk(second=True)
        after = clerk.second
        with transaction.atomic():
            circle = circle_commands.form(credential=clerk.person.credential, organism_uuid=clerk.lo.organism_id, circle_uuid=uuid4(),
                                          kind="GENERIC", purpose="An ordinary Circle", request_uuid=uuid4())
            self.assertIsNone(clerk.rule(circle))
        with transaction.atomic():
            clerk.activate()
            self.assertEqual(clerk.rule()["route"], "BOARD_OPENING")
            self.assertIsNone(clerk.rule(person=after))
            self.assertIsNone(clerk.rule(person=clerk.trustees[0]))
            # The same act gives them no other act on that discussion.
            with self.assertRaises(discussion.DiscussionRefused):
                discussion.create_category(**clerk.scope(), category_uuid=uuid4(), name="Ours", description="", order=5,
                                           access="MEMBERS", request_uuid=uuid4())
        self.assertIsNone(clerk.rule())

    def test_pressed_twice_and_by_two_at_the_same_moment(self):
        """One opening, one discussion, one act, and the first person's name on it."""
        clerk = Clerk()
        self.assertIn(OPEN, text(clerk.press()))
        self.assertIn(OPEN, text(clerk.press()))
        self.assertEqual(clerk.recorded(), (1, 1, 1))
        clerk = Clerk(second=True)
        after = clerk.second
        together, said = Barrier(2), {}

        def press(person):
            try:
                together.wait(20)
                clerk.activate(person)
                said[person.pk] = "opened"
            except circle_commands.CircleAccessRefused:
                said[person.pk] = "refused"
            finally:
                connections.close_all()
        both = [Thread(target=press, args=(person,)) for person in (clerk.person, after)]
        [one.start() for one in both]
        [one.join(60) for one in both]
        self.assertEqual((sorted(said.values()), clerk.recorded()), (["opened", "refused"], (1, 1, 1)))
        self.assertEqual(said[clerk.opening()["actor_id"]], "opened")

    def test_after_the_opening_the_clerk_reads_and_does_nothing_else(self):
        """They read what every member reads. They start, answer, prepare, mark, moderate and vote on nothing."""
        clerk = Clerk()
        self.assertIn(OPEN, text(clerk.press()))
        journey, category, topic = clarity.CQClarityTests.topic(self, clerk.scope(clerk.trustees[0]))
        mine = journey | clerk.scope()
        self.assertTrue(posts.read_thread(**mine)["posts"])
        self.assertEqual(self.client_status(clerk, journey), 200)
        new = dict(category_uuid=category, post_uuid=uuid4(), request_uuid=uuid4())
        tried = {
            "start": lambda: posts.start_topic(**(mine | {"thread_uuid": uuid4()}), **new, title="Mine", markdown="Mine", topic_type="SUGGESTION"),
            "answer a topic": lambda: posts.reply(**mine, **new, markdown="Mine"),
            "put forward": lambda: cq.put_forward(**mine, request_uuid=uuid4(), version_uuid=topic["version"]),
            "prepare": lambda: cq.mark_prepared(**mine, request_uuid=uuid4()),
            "close the topic": lambda: posts.moderate_thread(**mine, category_uuid=category, request_uuid=uuid4(), operation="CLOSE"),
            "a category": lambda: discussion.create_category(**clerk.scope(), category_uuid=uuid4(), name="Ours", description="",
                                                             order=5, access="MEMBERS", request_uuid=uuid4()),
        }
        for name, act in tried.items():
            with self.subTest(name), self.assertRaises(REFUSED):
                act()
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        cq.mark_prepared(**journey, request_uuid=uuid4())
        with self.assertRaises(REFUSED):
            cq.confirm_clarity(**mine, request_uuid=uuid4(), version_uuid=topic["version"])
        for person in clerk.trustees[1:]:
            cq.confirm_clarity(**(journey | clerk.scope(person)), request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = cq_reads.vote_status(**journey)["ballot"]
        self.assertIsNotNone(ballot)
        with self.assertRaises(REFUSED):
            cq.answer(**mine, ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())

    def client_status(self, clerk, journey):
        return clerk.client.get(reverse("discussion_topic", args=[clerk.lo.organism_id, clerk.board.circle_uuid, journey["thread_uuid"]])).status_code

    def test_a_refusal_never_asks_for_a_seat(self):
        """If the discussion cannot be opened, the Board is not opened, and the words are true for a person with no seat."""
        clerk = Clerk()
        with mock.patch.object(discussion, "ensure_board", side_effect=discussion.DiscussionRefused()):
            said = text(clerk.press())
        self.assertIn("You do not need a seat on the Board to open it.", said)
        self.assertNotIn("hold a current seat", said)
        self.assertEqual(clerk.recorded(), NOTHING)


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheWholeRoadTests(TransactionTestCase):
    setUp = asked.OnThatBoardTests.setUp
    press = asked.OnThatBoardTests.press

    def test_from_the_question_to_the_first_carried_vote(self):
        """Germinate, Birth, members, seats, voting on, the Board opened, a trustee's suggestion, three votes, carried. The clerk is counted nowhere; a founder who said yes is counted once.

        One step is not the page's: main asks whether a committee's chair must be a trustee before a Board opens, and
        no page asks it of an organisation founded on the web. The answer is given here to main's own command."""
        terms = births.plan_terms()
        for said, seats in (("no", 3), ("not_yet", 3), ("yes", 2)):
            with self.subTest(said):
                self.setUp()
                self.press(on_board=said)
                check = self.client.get(self.birth)
                self.assertIn(" is born.", text(self.client.post(self.birth, {
                    "command": check.context["command"], "plan": "free", "accept": "on", "care": "on",
                    "terms_version": str(terms.policy_version)}, follow=True)))
                members = [law.add_member(self.lo) for _ in range(seats)]
                for member in members:
                    seat(self.lo, self.client, member)
                voters = members if said != "yes" else [self.person, *members]
                self.assertIn("Voting is on.", text(switch_voting_on(self.client, self.lo)))
                board = board_seats._board(self.lo)["circle"]
                circle_commands.activate(credential=self.person.credential, organism_uuid=self.lo.organism_id,
                                         circle_uuid=board.circle_uuid, request_uuid=uuid4(), committee_chair_board_member=False)
                self.assertIn(OPEN, text(self.client.get(reverse("circle_page", args=[self.lo.organism_id, board.circle_uuid]))))
                scope = dict(credential=voters[0].credential, organism_uuid=self.lo.organism_id, circle_uuid=board.circle_uuid)
                journey, _, topic = clarity.CQClarityTests.topic(self, scope)
                cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
                ballot = ballots.open_motion(journey, topic["version"], voters)
                result = ballots.settle(journey, ballot, voters)
                self.assertEqual([result["count"][key] for key in ("kind", "eligible", "participated", "qualified")], ["QUALIFIED", 3, 3, 3])
                counted = {person["identity"] for person in result["participants"]}
                self.assertEqual(counted, {str(person.identity_id) for person in voters})
                self.assertEqual(str(self.person.identity_id) in counted, said == "yes")
