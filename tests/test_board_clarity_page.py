"""Read the register through the same Topic and vote as the trustees."""

from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import cq
from tests import test_board_clarity_questions as journeys
from tests import test_cq_clarity as times
from tests import test_law_acts as laws
from tests import test_office_record_services as states
from tests import test_uc1_office_page as accounts
from tests import test_uc2_pages as pages


class BoardPageFixture:
    seated = journeys.BoardClarityQuestionsTests.seated
    topic = journeys.BoardClarityQuestionsTests.topic
    start = journeys.BoardClarityQuestionsTests.start
    confirm = journeys.BoardClarityQuestionsTests.confirm
    question = journeys.BoardClarityQuestionsTests.question
    conflict = journeys.BoardClarityQuestionsTests.conflict

    def prepare(self, size=3, **changes):
        self.lo, scope, self.people, self.board = self.seated(size=size, changes=changes, chair=True)
        self.journey, self.version, _, self.window = self.start(scope)
        self.thread = self.journey["thread_uuid"]
        self.topic_url = pages.path(self.lo, self.board, self.thread)
        self.url = self.endpoint("discussion_clarity")
        self.chair = accounts.signed_in(self.people[1])

    def endpoint(self, name):
        return reverse(name, args=(self.lo.organism_id, self.board.circle_uuid, self.thread))

    def fields(self, response, name):
        page = pages.Markup(response.content.decode())
        form, = page.select("form", action=self.endpoint(name), method="post")
        return {node["attrs"]["name"]: node["attrs"]["value"] for node in page.select("input", within=form, type="hidden")}

    def ask(self, text):
        client = accounts.signed_in(self.people[-1])
        form = client.get(self.topic_url + "?clarity=question")
        name = "discussion_clarity_question"
        response = client.post(self.endpoint(name), self.fields(form, name) | {"markdown": text})
        self.assertEqual(response.status_code, 303)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=pages.FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class BoardClarityPageTests(BoardPageFixture, TransactionTestCase):
    def test_the_trustee_reads_the_actual_question_and_the_three_seats(self):
        """The link and the return address belong to this Topic and only its question is quoted."""
        self.prepare(clarity_days=4)
        self.ask("Who will unlock the hall?")
        self.assertContains(self.chair.get(self.topic_url), self.url)
        before = pages.read_counts()
        page = self.chair.get(self.url)
        self.assertEqual(before, pages.read_counts())
        self.assertContains(page, self.topic_url + "#vote")
        self.assertContains(page, "4 days left")
        self.assertContains(page, "At least 2 of the 3 trustees must be clear.")
        self.assertContains(page, "Who will unlock the hall?", count=1)
        self.assertContains(page, "Read the question in the Topic")
        self.assertContains(page, "You are the Chair")
        for person in self.people:
            self.assertContains(page, person.display_name)
        self.assertEqual(page.context["record"]["clear"], 1)
        peer = accounts.signed_in(self.people[0]).get(self.url)
        self.assertContains(peer, "Who will unlock the hall?")
        self.assertNotContains(peer, "You are the Chair")
        self.assertNotContains(peer, "vote_command")

    def test_counts_follow_the_chosen_share_and_not_an_electorate_reduced_by_conflicts(self):
        """An open question survives a conflict without publishing its private reason."""
        self.prepare(5, cdpt_percent=75)
        self.question(self.journey, self.version, self.people[-1])
        self.conflict(self.journey, self.people[-1])
        self.conflict(self.journey, self.people[-2])
        page = self.chair.get(self.url)
        self.assertContains(page, "At least 4 of the 5 trustees must be clear.")
        self.assertNotContains(page, "I have an interest in this proposal.")
        groups = page.context["record"]["groups"]
        self.assertEqual(len(groups["excluded"]), 1)
        self.assertEqual(groups["questions"][0]["name"], self.people[-1].display_name)
        self.assertContains(page, "The question text is unavailable.")

    def test_reading_a_topic_does_not_release_the_named_register(self):
        """An unseated member gets only the Topic, a suspended reader no count and a stranger no page."""
        self.prepare()
        self.confirm(self.journey, self.version, self.people[1])
        reader = accounts.signed_in(laws.add_member(self.lo))
        self.assertNotContains(reader.get(self.topic_url), self.url)
        self.assertEqual(reader.get(self.url).status_code, 404)
        states.fixture_membership_state(self.lo, self.people[0], self.people[2], models.OrganismMembership.State.SUSPENDED)
        limited = accounts.signed_in(self.people[2]).get(self.url)
        self.assertEqual(limited.status_code, 200)
        self.assertNotContains(limited, "are clear")
        self.assertNotIn("groups", limited.context["record"])
        self.assertIsNone(limited.context["record"]["clear"])
        _, outsider = laws.ordinary_birth(offering_choice="FREE")
        self.assertEqual(accounts.signed_in(outsider).get(self.url).status_code, 404)

    def test_deadline_and_extension_come_from_the_current_window(self):
        """The real response deadline and the chosen duration must survive an extension."""
        self.prepare(clarity_days=5)
        self.question(self.journey, self.version, self.people[-1])
        with times.elapsed_clarity(self.window, response_due=False):
            page = self.chair.get(self.url)
            self.assertContains(page, "First period ended")
            self.assertContains(page, "Chair to respond by")
            self.assertEqual(page.context["record"]["days"], 5)
            self.assertContains(page, "Clarity can be extended once.")
            cq.extend_clarity(**(self.journey | {"credential": self.people[1].credential}), request_uuid=uuid4())
        page = self.chair.get(self.url)
        self.assertContains(page, "5 days left")
        self.assertContains(page, "It cannot be extended again.")

    def test_the_page_has_no_other_way_in(self):
        """An unrelated thread and a POST to the reading address must be refused."""
        self.prepare()
        self.assertEqual(self.chair.post(self.url).status_code, 405)
        wrong = reverse("discussion_clarity", args=(self.lo.organism_id, self.board.circle_uuid, uuid4()))
        self.assertEqual(self.chair.get(wrong).status_code, 404)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=pages.FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class ChairStepsTests(BoardPageFixture, TransactionTestCase):
    def test_open_after_extension_keeps_the_question_and_refuses_second_press(self):
        """An extension changes the Chair's choices without removing the open question."""
        self.prepare(clarity_days=5)
        self.ask("Who holds the key?")
        self.confirm(self.journey, self.version, self.people[1])
        peer = accounts.signed_in(self.people[0])
        extend, proceed = "discussion_clarity_extend", "discussion_clarity_proceed"
        with times.elapsed_clarity(self.window, response_due=False):
            page = self.chair.get(self.url)
            self.assertNotContains(page, self.endpoint(proceed))
            self.assertContains(page, "Extend Clarity by 5 days")
            self.assertNotContains(page, self.endpoint("discussion_clarity_close"))
            other = peer.get(self.url)
            self.assertContains(other, "the Chair can extend Clarity by 5 days")
            self.assertNotContains(other, "vote_command")
            sent = self.chair.post(self.endpoint(extend), self.fields(page, extend))
            self.assertEqual((sent.status_code, sent.get("Location")), (303, self.url))
            self.assertContains(self.chair.get(self.url), "5 days left")
        window = cq.board_topic_vote(**self.journey)["clarity_window"]
        with times.elapsed_clarity(window, response_due=False):
            page = self.chair.get(self.url)
            self.assertNotContains(page, self.endpoint(extend))
            self.assertContains(page, "Open the vote")
            self.assertNotContains(peer.get(self.url), self.endpoint(proceed))
            payload = self.fields(page, proceed)
            sent = self.chair.post(self.endpoint(proceed), payload)
            self.assertEqual((sent.status_code, sent.get("Location")), (303, self.url))
        before = pages.read_counts()
        again = self.chair.post(self.endpoint(proceed), payload)
        self.assertContains(again, "Clarity has changed, so this step was not taken.", status_code=409)
        self.assertEqual(before, pages.read_counts())
        for viewer in (self.chair, peer):
            page = viewer.get(self.url)
            self.assertContains(page, "Voting open")
            self.assertContains(page, "Who holds the key?")
            self.assertContains(page, "Go to the vote")
            self.assertNotContains(page, "vote_command")

    def test_early_opening_has_the_actual_days_left(self):
        """The last answer opens voting without a Chair command and freezes the register."""
        self.prepare(clarity_days=4)
        self.confirm(self.journey, self.version, *self.people[1:])
        page = self.chair.get(self.url)
        self.assertContains(page, "All 3 trustees are clear.")
        self.assertContains(page, "with 4 days of Clarity left.")
        self.assertNotContains(page, "vote_command")

    def test_elapsed_response_refuses_and_preserves_the_question(self):
        """The same page explains expiry and then the recorded no-vote outcome."""
        self.prepare()
        self.ask("Who has the rota?")
        route = "discussion_clarity_extend"
        with times.elapsed_clarity(self.window, response_due=False):
            old = self.fields(self.chair.get(self.url), route)
        with times.elapsed_clarity(self.window, response_due=True):
            before = pages.read_counts()
            refused = self.chair.post(self.endpoint(route), old)
            self.assertContains(refused, "The time for this step has ended, so nothing changed.", status_code=409)
            self.assertEqual(before, pages.read_counts())
            cq.catch_up(credential=self.people[1].credential)
        for viewer in (self.chair, accounts.signed_in(self.people[0])):
            page = viewer.get(self.url)
            self.assertContains(page, "No vote opened")
            self.assertContains(page, "Only 1 of the 3 trustees")
            self.assertContains(page, "At least 2 needed to be clear.")
            self.assertContains(page, "Who has the rota?")
            self.assertNotContains(page, "vote_command")

    def test_changed_seats_expire_the_preview_in_the_same_window(self):
        """An unchanged deadline and wording cannot authorise acting on a different Board."""
        from tests import test_board_discussion_count as seats

        self.prepare(4)
        route = "discussion_clarity_extend"
        with times.elapsed_clarity(self.window, response_due=False):
            old = self.fields(self.chair.get(self.url), route)
            seats.BoardDiscussionCountTests.leave_seat(self, self.lo, self.people[-1])
            before = pages.read_counts()
            refused = self.chair.post(self.endpoint(route), old)
            self.assertContains(refused, "Clarity has changed, so this step was not taken.", status_code=409)
            self.assertContains(refused, "At least 2 of the 3 trustees", status_code=409)
            self.assertEqual(before, pages.read_counts())

    def test_hidden_reply_invalidates_a_close_confirmation(self):
        """Hiding the reply must remove its words and expire a confirmation which quoted it."""
        from src.intevia.services import discussion, discussion_posts

        self.prepare()
        self.ask("Who stores the folding chairs?")
        reply, = discussion._rows("""SELECT p.post_uuid, t.category_uuid FROM public.discp_posts p
            JOIN public.discp_threads t USING(thread_uuid) WHERE p.thread_uuid=%s AND p.post_number=2""",
                                  [self.thread])
        with times.elapsed_clarity(self.window, response_due=False):
            start = self.chair.get(self.url)
            link, = [n["attrs"]["href"] for n in pages.Markup(start.content.decode()).select("a")
                     if n["text"].strip() == "Close without a vote"]
            close = "discussion_clarity_close"
            fields = self.fields(self.chair.get(link), close)
            discussion_posts.set_post_hidden(**(self.journey | {"credential": self.people[-1].credential}),
                                             **reply, request_uuid=uuid4(), hidden=True)
            before = pages.read_counts()
            for refused in (self.chair.get(link), self.chair.post(self.endpoint(close), fields)):
                self.assertContains(refused, "The question text is unavailable.", status_code=409)
                self.assertNotContains(refused, "Who stores the folding chairs?", status_code=409)
                self.assertNotContains(refused, self.endpoint(close), status_code=409)
            self.assertEqual(before, pages.read_counts())
            self.assertEqual(cq.phase(**self.journey)["phase"], "CLARITY")


class OtherClarityWords(SimpleTestCase):
    def unchanged(self, kind):
        from types import SimpleNamespace

        from django.template.loader import render_to_string
        from django.test import RequestFactory

        from core import discussion_vote
        from src.intevia.services import board_clarity

        org, circle, thread = uuid4(), uuid4(), uuid4()
        request = RequestFactory().get("/")
        request.user = SimpleNamespace(pk=1)
        request.session = SimpleNamespace(session_key=None)
        vote = {"phase": "CLARITY", "body_kind": kind, "clarity_window": uuid4(), "clarity_version": uuid4(),
                "clarity_actions": ["PROCEED", "EXTEND", "CLOSE"]}
        self.assertFalse(board_clarity.has_page(vote, thread))
        discussion_vote._clarity_forms(vote, request, org, circle, thread)
        html = render_to_string("core/components/board_vote.html", {"vote": vote})
        self.assertIn("Proceed to vote", html)
        self.assertIn("Extend Clarity", html)
        self.assertNotIn("Open the vote", html)
        self.assertNotIn("View Clarity", html)

    def test_member_words(self):
        """A vote of members keeps the existing Proceed command."""
        self.unchanged("MEMBERS")

    def test_committee_words(self):
        """The Chair's new page must not rename a committee step."""
        self.unchanged("COMMITTEE")

    def test_circle_words(self):
        """An ordinary Circle keeps its own Clarity controls."""
        self.unchanged("CIRCLE")
