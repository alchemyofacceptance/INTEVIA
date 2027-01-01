"""Who starts which prepared vote, by the pages: the Organisation Coordinator without a seat a Policy, an election rule and
the confirmation, and every trustee an ending (direction 334, box 2, his ruling AAZ2)."""
from datetime import timedelta
from threading import Barrier, Thread
from uuid import UUID, uuid4

from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation, board_offices, board_seats, models, policy_add
from src.intevia.services import discussion, first_laws
from src.intevia.services.clock import database_now
from tests import test_board_confirmation as confirmations
from tests import test_law_acts as law
from tests.test_board_discussion_audience import fixture_membership_state
from tests.test_the_clerk_opens_the_board import Clerk, seat, text
from tests.test_the_coordinator_asks_the_board import ask, opened, place
from tests.test_uc1_office_page import signed_in

END = board_seats.ASK["end"]
WORDS = {"title": "Reserves", "wording": "We keep three months of spending.", "family": "MANAGEMENT"}


def ending_page(clerk, person):
    return reverse("board_seat_end", args=[clerk.org, place(clerk, person)])


def press(client, clerk, person, day=None):
    day = day or database_now().date() + timedelta(days=9)
    return client.post(ending_page(clerk, person), {"start_vote": "yes", "last_day": day.isoformat()}, follow=True)


def endings(clerk):
    return models.BoardVoteSubject.objects.filter(living_organism=clerk.lo, act="end")


@override_settings(ALLOWED_HOSTS=["testserver"])
class WhoAsksTheBoardByThePagesTests(TransactionTestCase):
    def asked_by(self, clerk, thread, said=""):
        """The Topic is there for a trustee to read, and says who asked."""
        name = board_seats.asked_without_a_seat(thread)
        self.assertTrue(name)
        page = text(signed_in(clerk.trustees[0]).get(reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, thread])))
        self.assertIn(f"Asked by {name} as Organisation Coordinator.", page)
        self.assertIn(said, page)

    def test_the_coordinator_without_a_seat_writes_a_policy_and_sends_it(self):
        """The laws page offers it, the check page names it, one press starts the vote, and a second press starts no other."""
        clerk = opened()
        page, laws = reverse("policy_add", args=[clerk.org]), reverse("organisation_laws", args=[clerk.org])
        self.assertIn("Write a Policy", text(clerk.client.get(laws)))
        form = WORDS | {"key": str(uuid4())}
        self.assertContains(clerk.client.post(page, form | {"do": "check"}), 'name="road" value="TO_THE_BOARD"')
        sent = [clerk.client.post(page, form | {"do": "record", "road": "TO_THE_BOARD"}) for _ in range(2)]
        self.assertEqual([one.status_code for one in sent], [303, 303])
        self.assertEqual(sent[0]["Location"], sent[1]["Location"])
        row, = first_laws.proposed(clerk.org)
        self.assertEqual((row["title"], row["label"]), ("Reserves", first_laws.PROPOSED))
        self.asked_by(clerk, row["vote"]["thread"], "Adopt: Reserves")

    def test_the_coordinator_without_a_seat_states_an_election_rule(self):
        """It goes by the same send. The office was added before voting was switched on."""
        clerk = opened(first=lambda lo, person: board_offices.add_office(person.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1"))
        page = reverse("election_rule", args=[clerk.org])
        answers = {"office": "CHAIR", "clause": "12.3", "win": "MAJORITY", "base": "VOTES_CAST", "abstention": "yes", "quorum": "MAJORITY",
                   "term_unit": "years", "second": "no", "nomination_days": "7", "vacancy": "BY_ELECTION", "key": str(uuid4())}
        shown = clerk.client.post(page, answers | {"do": "check"})
        self.assertTrue(shown.context["can_send"])
        sent = clerk.client.post(page, answers | {"do": "vote", "shown": shown.context["shown"]})
        self.assertEqual(sent.status_code, 303)
        row, = first_laws.proposed(clerk.org)
        self.assertEqual(row["law_class"], "BYLAW")
        self.asked_by(clerk, row["vote"]["thread"], "Election of the Chair")

    def test_a_waiting_office_is_read_again_before_sending_its_rule(self):
        """Two checked pages for the same office: the second's earlier waiting list has been overtaken.
        It must not send a second Bylaw covering the office now before the Board."""
        from unittest.mock import patch
        from core import election_rules

        clerk = opened(first=lambda lo, person: board_offices.add_office(person.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1"))
        page = reverse("election_rules", args=[clerk.org])
        common = {"offices": ["CHAIR"], "term_unit": "years", "second": "no",
                  "nomination_days": "7", "vacancy": "BY_ELECTION"}
        earlier = [common | {"key": str(uuid4())} for _ in range(2)]
        checked = [clerk.client.post(page, data | {"do": "check"}) for data in earlier]
        self.assertTrue(all(one.context["can_send"] for one in checked))
        single_page = reverse("election_rule", args=[clerk.org])
        single = common | {"office": "CHAIR", "clause": "12.3", "key": str(uuid4())}
        single.pop("offices")
        single_checked = clerk.client.post(single_page, single | {"do": "check"})
        self.assertTrue(single_checked.context["can_send"])
        saved = election_rules.waiting_offices(clerk.person.credential, clerk.org)
        self.assertEqual([row["code"] for row in saved[0]], ["CHAIR"])
        first = clerk.client.post(page, earlier[0] | {"do": "vote", "shown": checked[0].context["shown"]})
        self.assertEqual(first.status_code, 303)
        get_waiting = election_rules.waiting_offices
        self.assertEqual(get_waiting(clerk.person.credential, clerk.org)[0], [])

        # Emulate the second press having read its waiting list just before the first committed.
        # Only that earlier read is held; the reading during the writer's turn must be real.
        got = []
        def waiting(*args):
            got.append(True)
            return saved if len(got) == 1 else get_waiting(*args)

        with patch.object(election_rules, "waiting_offices", side_effect=waiting):
            second = clerk.client.post(page, earlier[1] | {"do": "vote", "shown": checked[1].context["shown"]})
        self.assertEqual(second.status_code, 409)
        self.assertGreaterEqual(len(got), 2)
        self.assertContains(second, "Something on this page changed", status_code=409)
        single_late = clerk.client.post(single_page, single | {"do": "vote", "shown": single_checked.context["shown"]})
        self.assertContains(single_late, "Something on this page changed", status_code=409)
        row, = first_laws.proposed(clerk.org)
        self.assertEqual(row["law_class"], "BYLAW")
        self.assertIn(str(row["vote"]["thread"]), first["Location"])

    def test_the_same_page_pressed_twice_at_once_starts_one_vote_and_both_presses_go_to_it(self):
        """One checked page for several offices, pressed twice at the same moment. Neither press says that nothing was sent."""
        clerk = opened(first=lambda lo, person: board_offices.add_office(person.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1"))
        page = reverse("election_rules", args=[clerk.org])
        data = {"offices": ["CHAIR"], "term_unit": "years", "second": "no", "nomination_days": "7",
                "vacancy": "BY_ELECTION", "key": str(uuid4())}
        shown = clerk.client.post(page, data | {"do": "check"}).context["shown"]
        together, answers = Barrier(2), []

        def one(client):
            try:
                together.wait(20)
                answers.append(client.post(page, data | {"do": "vote", "shown": shown}))
            finally:
                connections.close_all()
        both = [Thread(target=one, args=(signed_in(clerk.person),)) for _ in range(2)]
        [thread.start() for thread in both]
        [thread.join(60) for thread in both]
        row, = first_laws.proposed(clerk.org)
        self.assertEqual([one.status_code for one in answers], [303, 303])
        self.assertTrue(all(str(row["vote"]["thread"]) in one["Location"] for one in answers))

    def test_the_coordinator_without_a_seat_asks_the_board_to_confirm(self):
        entered = []
        clerk = opened(first=lambda lo, person: entered.append(confirmations.BoardConfirmsTests.enter(
            self, lo, dict(credential=person.credential, organism_uuid=lo.organism_id), "Reserves\n\nWe keep three months of spending.")))
        page = reverse("organisation_law_version", args=[clerk.org, entered[0], 1])
        self.assertIn(board_confirmation.BUTTON, text(clerk.client.get(page)))
        self.assertNotIn(board_confirmation.BUTTON, text(signed_in(clerk.trustees[0]).get(page)))
        self.assertEqual(clerk.client.post(reverse("board_confirmation_ask", args=[clerk.org])).status_code, 303)
        asking, = board_confirmation.askings(clerk.org)
        self.asked_by(clerk, asking["thread"], board_confirmation.HEADING)
        self.assertNotIn(board_confirmation.BUTTON, text(clerk.client.get(page)), "Every document waiting is in that vote.")

    def test_nobody_else_is_let_in_by_the_wider_place(self):
        """An office that has ended, a member and a trustee get no place from it. board_place itself keeps its answer."""
        clerk = opened(second=True)
        self.assertIsNone(policy_add.board_place(clerk.person.credential, clerk.org))
        self.assertTrue(policy_add.asking_place(clerk.person.credential, clerk.org))
        self.assertTrue(policy_add.may_put_again(clerk.person.credential, clerk.org))
        clerk.end_first()
        member = law.add_member(clerk.lo)
        for person in (clerk.person, member):
            self.assertIsNone(policy_add.asking_place(person.credential, clerk.org))
            self.assertFalse(board_confirmation.may_ask(person.credential, clerk.org))
            self.assertEqual(signed_in(person).get(reverse("policy_add", args=[clerk.org])).status_code, 404)
        self.assertEqual(policy_add.asking_place(clerk.trustees[0].credential, clerk.org),
                         policy_add.board_place(clerk.trustees[0].credential, clerk.org))
        self.assertFalse(board_confirmation.may_ask(clerk.trustees[0].credential, clerk.org))

    def test_a_trustee_asks_the_board_to_end_another_trustees_seat(self):
        """Beside every other trustee and not beside their own line. One press starts the vote, with its words written."""
        clerk = opened()
        me, other = clerk.trustees[0], clerk.trustees[1]
        client = signed_in(me)
        page = text(client.get(clerk.page))
        self.assertEqual((page.count(END), page.count("Give notice to leave my seat")), (2, 1))
        for unsaid in (board_seats.ASK["fill"], board_seats.ASK["renew"], board_seats.ASK["change"]):
            self.assertNotIn(unsaid, page)
        shown = text(client.get(ending_page(clerk, other)))
        self.assertIn(END, shown)
        self.assertNotIn("At the end of the term", shown)
        said = text(press(client, clerk, other))
        self.assertIn("The Board's vote is started, with its words written.", said)
        subject = endings(clerk).get()
        self.assertEqual((subject.membership_id, subject.started_by_id), (place(clerk, other), me.pk))
        self.assertTrue(subject.words.startswith(f"The Board ends {board_seats._names({subject.membership_id})[subject.membership_id]}'s seat"))
        self.assertIsNone(board_seats.asked_without_a_seat(subject.thread_uuid))
        self.assertNotIn(END, text(client.get(ending_page(clerk, me))))
        press(client, clerk, me)
        self.assertIsNone(ask(clerk, "end", place(clerk, me), me, last_day=database_now().date()))
        for act in ("fill", "renew"):
            self.assertIsNone(ask(clerk, act, place(clerk, other), me, no_term=True), "The rest stays the Coordinator's.")
        self.assertEqual(endings(clerk).count(), 1)

    def test_who_does_not_see_it(self):
        """A Coordinator without a seat reads who can ask. A member and a restricted trustee are offered nothing, and their press does nothing."""
        clerk = opened()
        other = clerk.trustees[1]
        self.assertNotIn(END, text(clerk.client.get(clerk.page)))
        self.assertIn(board_seats.HOW_IT_ENDS, text(clerk.client.get(clerk.page)))
        shown = text(clerk.client.get(ending_page(clerk, other)))
        self.assertIn("A trustee can ask the Board to end this seat.", shown)
        self.assertNotIn(END, shown)
        member = signed_in(law.add_member(clerk.lo))
        self.assertNotIn(END, text(member.get(clerk.page)))
        self.assertEqual(member.get(ending_page(clerk, other)).status_code, 404)
        fixture_membership_state(clerk.lo, clerk.person, clerk.trustees[0], models.OrganismMembership.State.RESTRICTED)
        restricted = signed_in(clerk.trustees[0])
        self.assertNotIn(END, text(restricted.get(clerk.page)))
        for client in (clerk.client, member, restricted):
            press(client, clerk, other)
        self.assertEqual(endings(clerk).count(), 0)

    def test_a_coordinator_with_a_seat_sees_it_as_a_trustee(self):
        clerk = Clerk()
        seat(clerk.lo, clerk.client, clerk.person)
        clerk.press()
        clerk.org = clerk.lo.organism_id
        self.assertIn(board_seats.HOW_IT_ENDS, text(clerk.client.get(reverse("circle_page", args=[clerk.org, clerk.board.circle_uuid]))))
        self.assertIn(END, text(clerk.client.get(ending_page(clerk, clerk.trustees[0]))))
        press(clerk.client, clerk, clerk.trustees[0])
        self.assertEqual(endings(clerk).get().started_by_id, clerk.person.pk)

    def test_two_trustees_at_the_same_moment_start_one_vote(self):
        clerk = opened()
        other, together, said = clerk.trustees[2], Barrier(2), []

        def one(client):
            try:
                together.wait(20)
                said.append(text(press(client, clerk, other)))
            finally:
                connections.close_all()
        both = [Thread(target=one, args=(signed_in(person),)) for person in clerk.trustees[:2]]
        [thread.start() for thread in both]
        [thread.join(60) for thread in both]
        self.assertEqual(endings(clerk).count(), 1)
        self.assertEqual(sorted("No second question was started." in page for page in said), [False, True])
        votes = discussion._rows("SELECT count(*) AS n FROM public.core_cqact WHERE operation='INITIATE' AND organism_id=%s", [clerk.lo.pk])
        self.assertEqual(votes[0]["n"], 1)


@override_settings(ALLOWED_HOSTS=["testserver"])
class AskingTheBoardAgainTests(TransactionTestCase):
    def test_a_coordinator_without_a_seat_can_put_the_same_policy_again(self):
        """A lost Policy is offered again, with the same words and only one new vote."""
        from src.intevia.services import cq
        from tests import cq_settings_support as ballots

        clerk = opened()
        page = reverse("policy_add", args=[clerk.org])
        data = WORDS | {"key": str(uuid4()), "do": "record", "road": "TO_THE_BOARD"}
        self.assertEqual(clerk.client.post(page, data).status_code, 303)
        original, = first_laws.proposed(clerk.org)
        scope = clerk.scope(clerk.trustees[0]) | {"thread_uuid": UUID(str(original["vote"]["thread"]))}
        ballot = ballots.open_motion(scope, cq.phase(**scope)["version"], clerk.trustees)
        ballots.settle(scope, ballot, clerk.trustees, ["NOT_QUALIFIED"] * len(clerk.trustees))
        lost, = first_laws.proposed(clerk.org)
        law_page = reverse("law_proposed", args=[clerk.org, lost["reference"]])
        press = reverse("law_propose_again", args=[clerk.org, lost["reference"]])
        self.assertContains(clerk.client.get(law_page), "Put it to the Board's vote again")
        outsider = signed_in(law.add_member(clerk.lo))
        self.assertNotContains(outsider.get(law_page), "Put it to the Board's vote again")
        self.assertNotEqual(outsider.post(press).status_code, 303)
        sent = [clerk.client.post(press) for _ in range(2)]
        self.assertEqual([r.status_code for r in sent], [303, 303])
        self.assertEqual(sent[0]["Location"], sent[1]["Location"])
        again, = first_laws.proposed(clerk.org)
        self.assertEqual(again["content"], original["content"])
        self.assertNotEqual(again["vote"]["thread"], original["vote"]["thread"])
        questions = discussion._rows("""SELECT count(*) AS n FROM public.core_cqact
          WHERE organism_id=%s AND operation='INITIATE' AND request#>>'{attachment,spec,resource}'=%s""",
          [clerk.lo.pk, lost["reference"]])
        self.assertEqual(questions[0]["n"], 2)

    def lose(self, clerk):
        """The Board votes the one waiting law down."""
        from src.intevia.services import cq
        from tests import cq_settings_support as ballots

        row, = first_laws.proposed(clerk.org)
        scope = clerk.scope(clerk.trustees[0]) | {"thread_uuid": UUID(str(row["vote"]["thread"]))}
        ballot = ballots.open_motion(scope, cq.phase(**scope)["version"], clerk.trustees)
        ballots.settle(scope, ballot, clerk.trustees, ["NOT_QUALIFIED"] * len(clerk.trustees))
        return reverse("law_proposed", args=[clerk.org, row["reference"]]), reverse("law_propose_again", args=[clerk.org, row["reference"]])

    def test_a_coordinator_without_a_seat_can_put_an_election_rule_again_and_again(self):
        """The database takes the election rule's words a second time and a third."""
        clerk = opened(first=lambda lo, person: board_offices.add_office(person.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1"))
        page = reverse("election_rule", args=[clerk.org])
        answers = {"office": "CHAIR", "clause": "12.3", "win": "MAJORITY", "base": "VOTES_CAST", "abstention": "yes", "quorum": "MAJORITY",
                   "term_unit": "years", "second": "no", "nomination_days": "7", "vacancy": "BY_ELECTION", "key": str(uuid4())}
        shown = clerk.client.post(page, answers | {"do": "check"}).context["shown"]
        self.assertEqual(clerk.client.post(page, answers | {"do": "vote", "shown": shown}).status_code, 303)
        for _ in range(2):
            law_page, press_page = self.lose(clerk)
            self.assertContains(clerk.client.get(law_page), "Put it to the Board's vote again")
            self.assertEqual(clerk.client.post(press_page).status_code, 303)

    def test_a_coordinator_without_a_seat_is_not_offered_another_bylaw_again(self):
        """The database would refuse it, so the page has no button and a press starts nothing."""
        clerk, key, words = opened(), uuid4(), "Meetings\n\nThe Board meets monthly."
        entered = {"credential": clerk.person.credential, "organism_uuid": clerk.org, "key": key}
        version = first_laws.draft(**entered, law_class="BYLAW", content=words, family="")
        first_laws.publish(**entered, version=version)
        trustee = clerk.trustees[0].credential
        circle, category = policy_add.board_place(trustee, clerk.org)
        first_laws.put(credential=trustee, organism_uuid=clerk.org, circle_uuid=circle, category_uuid=category, key=key,
                       reference=version.resource.resource_id, law_class="BYLAW", content=words,
                       heading="Adopt: Meetings", markdown="A Bylaw on meetings.")
        law_page, press_page = self.lose(clerk)
        before, = first_laws.proposed(clerk.org)
        self.assertNotContains(clerk.client.get(law_page), "Put it to the Board's vote again")
        self.assertEqual(clerk.client.post(press_page).status_code, 404)
        after, = first_laws.proposed(clerk.org)
        self.assertEqual(after["vote"]["thread"], before["vote"]["thread"])
