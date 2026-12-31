from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from tests.test_uc1_office_page import signed_in

from core import board_meetings as meet, meeting_vote as vote, models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import cq, discussion as disc, timed_events_cq
from tests import test_meeting_open as opening
from tests.test_board_meeting import together


class Journey(opening.Ballot):
    def end(self):
        meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"])

    def later(self):
        from tests.test_board_meeting_called import legacy_call
        self.m = legacy_call(self.lo, self.b, uuid4(), "Next meeting", meet.database_now()+timedelta(minutes=10))
        together(self.m, self.people)
        self.k = uuid4()

    def start(self):
        return cq.put_forward(**self.j, version_uuid=self.v, request_uuid=uuid4())

    def returns(self):
        return disc._rows("SELECT * FROM public.meeting_returns WHERE thread_uuid=%s ORDER BY ordinal", [self.t])


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Return(Journey, TransactionTestCase):
    def test_discussion(self):
        """A fresh Discussion round needs fresh Clarity on the original Topic."""
        self.room()
        self.prepare()
        self.clear(self.b)
        self.say(self.c, "QUESTION", round_id=self.round)
        original = self.facts(self.k)
        self.end()
        receipt, = self.returns()
        self.assertEqual(self.facts(self.k), original)
        self.assertEqual(self.facts(self.start())["facts"]["returned_by"], str(receipt["receipt"]))
        self.assertEqual(cq.phase(**self.j)["phase"], "PREPARATION")
        cq.mark_prepared(**self.j, request_uuid=uuid4())
        for p in [self.c, self.b]:
            self.assertEqual(cq.phase(**self.j)["phase"], "CLARITY")
            cq.confirm_clarity(**(self.j | dict(credential=p.credential)), version_uuid=self.v, request_uuid=uuid4())
        self.assertEqual(cq.phase(**self.j)["phase"], "VOTING")

    def test_discussion_settles(self):
        """A returned Topic can reach exactly one ordinary ballot and one ordinary result."""
        self.room()
        self.end()
        self.start()
        cq.mark_prepared(**self.j, request_uuid=uuid4())
        for p in [self.b, self.c]:
            cq.confirm_clarity(**(self.j | dict(credential=p.credential)), version_uuid=self.v, request_uuid=uuid4())
        ballot, = disc._rows("SELECT act_uuid FROM public.cq_phases WHERE thread_uuid=%s AND phase='VOTING'", [self.t])
        for p in self.people:
            cq.answer(**(self.j | dict(credential=p.credential)), ballot_uuid=ballot["act_uuid"],
                      choice="QUALIFIED", request_uuid=uuid4())
        cq.catch_up(credential=self.a.credential)
        self.assertEqual(cq.phase(**self.j)["phase"], "RESULT")
        self.later()
        with self.assertRaises(meet.Refused):
            self.take()

    def test_referral(self):
        """The members can receive a Suggestion that came back, went to a Discussion vote and had too few voters."""
        from core import board_seats
        self.room()
        self.end()
        self.start()
        cq.mark_prepared(**self.j, request_uuid=uuid4())
        for p in [self.b, self.c]:
            cq.confirm_clarity(**(self.j | dict(credential=p.credential)), version_uuid=self.v, request_uuid=uuid4())
        place = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.c)
        board_seats.end_seat(self.c.credential, self.lo, board_seats._board(self.lo), place.pk, "notice",
                             meet.database_now().date())
        advance_to(meet.database_now() + timedelta(days=40))
        cq.catch_up(credential=self.a.credential)
        result, = disc._rows("""SELECT act_uuid,facts#>>'{count,kind}' AS kind,facts#>>'{referral,destination}' AS goes_to
            FROM public.core_cqact WHERE thread_uuid=%s AND operation='SETTLE'""", [self.t])
        self.assertEqual((result["kind"], result["goes_to"]), ("NO_DECISION_FEWER_THAN_THREE", "MEMBERSHIP"))
        words, = disc._rows("SELECT markdown FROM public.core_discbody WHERE version_uuid=%s", [self.v])
        members, _, topic = self.topic(dict(credential=self.a.credential, organism_uuid=self.lo.organism_id),
                                       markdown=words["markdown"])
        cq.put_forward(**members, version_uuid=topic["version"], request_uuid=uuid4(), referral_result=result["act_uuid"])
        self.assertEqual(cq.phase(**members)["referred_from"]["result_uuid"], str(result["act_uuid"]))

    def test_later(self):
        """Successive meetings take the same words with a new owner and no inherited clearance."""
        self.room()
        self.prepare()
        self.clear(self.a)
        for n in (1, 2):
            self.end()
            self.assertEqual(len(self.returns()), n)
            self.later()
            prior = self.x
            self.x = self.take()
            self.prepare()
            self.assertEqual(self.view()["confirmed"], [])
            with self.assertRaises(meet.Refused):
                vote.respond(prior, self.b, self.v, uuid4(), "WITHDRAW")
        for p in self.people:
            self.clear(p)
        self.assertEqual(self.view()["phase"], "VOTING")

    def test_deadline(self):
        """Late catch-up returns unvoted business once at the twelve-hour cut."""
        self.room()
        advance_to(self.m.starts_at + timedelta(hours=19))
        timed_events_cq.wake_meetings()
        timed_events_cq.wake_meetings()
        returned, = self.returns()
        self.assertEqual(returned["ended_at"], self.m.starts_at + timedelta(hours=12))
        self.start()

    def test_meeting_only(self):
        """A meeting-only Board can take the returned Suggestion again but cannot initiate it outside."""
        self.room()
        self.end()
        models.VotingRuleCheck.objects.create(living_organism=self.lo, body="BOARD", line="outside",
                                              checked_by=self.a, rule={"answer": "NO", "clause": "18(b)"})
        with self.assertRaises(cq.CQRefused) as refusal:
            self.start()
        self.assertEqual(refusal.exception.code, "CQ_MEETING_ONLY")
        self.later()
        self.take()

    def test_discussion_first(self):
        """A waiting meeting cannot take the returned Topic after Discussion claims it."""
        self.room()
        self.end()
        self.later()
        _, waiting = self.race(self.start, self.take)
        with self.assertRaises(meet.Refused):
            waiting.result()
        self.assertEqual(models.MeetingMotion.objects.filter(thread_uuid=self.t).count(), 1)

    def test_meeting_first(self):
        """A waiting Discussion initiation cannot displace a new meeting owner."""
        self.room()
        self.end()
        self.later()
        _, waiting = self.race(self.take, self.start)
        with self.assertRaises(disc.DiscussionRefused):
            waiting.result()
        self.assertEqual(models.MeetingMotion.objects.filter(thread_uuid=self.t).count(), 2)

    def test_withdrawn(self):
        """A leader's withdrawal never releases the Topic."""
        self.room()
        self.say(self.b, "WITHDRAW")
        self.end()
        self.assertFalse(self.returns())
        with self.assertRaises(disc.DiscussionRefused):
            self.start()
        self.later()
        with self.assertRaises(meet.Refused):
            self.take()

    def test_result(self):
        """A motion with a result remains final after the meeting closes."""
        self.opened()
        for p in self.people:
            self.cast(p)
        self.end()
        self.assertFalse(self.returns())
        self.assertEqual(self.view()["phase"], "RESULT")
        self.later()
        with self.assertRaises(meet.Refused):
            self.take()


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class Pages(Journey, TransactionTestCase):
    def begin(self):
        self.room()
        self.client_a, self.client_b = signed_in(self.a), signed_in(self.b)
        self.args = [self.lo.organism_id, self.m.board.circle_uuid, self.t]
        self.topic_url = reverse("discussion_topic", args=self.args)
        self.original = self.url()

    def url(self):
        return reverse("board_meeting", args=[self.lo.organism_id, self.m.meeting_uuid])

    def test_topic(self):
        """The author can use the ordinary Discussion form on the same Topic with its replies intact."""
        from src.intevia.services import discussion_posts
        self.begin()
        discussion_posts.reply(**self.j, category_uuid=self.category, post_uuid=uuid4(), request_uuid=uuid4(),
                               markdown="Please keep the reading room open too.")
        self.end()
        page = self.client_a.get(self.topic_url)
        for words in ("Open on Saturdays", "Please keep the reading room open too.", "The path here",
                      "Budget ended before a vote opened.", "The Suggestion came back to the Board.",
                      "Put to a Board vote"):
            self.assertContains(page, words)
        self.assertNotContains(signed_in(self.c).get(self.topic_url), "Put to a Board vote")
        command = page.context["vote"]["command"]
        sent = self.client_a.post(reverse("discussion_put_forward", args=self.args), dict(vote_command=command))
        self.assertEqual(sent.status_code, 303)
        self.assertEqual(self.client_a.get(self.topic_url).context["vote"]["phase"], "PREPARATION")
        cq.mark_prepared(**self.j, request_uuid=uuid4())
        current = self.client_b.get(self.topic_url)
        self.assertEqual(current.context["vote"]["phase"], "CLARITY")
        self.assertContains(current, "The Suggestion came back to the Board.", count=1)
        self.assertNotContains(self.client_a.get(self.original), "Motion withdrawn.")

    def test_retake(self):
        """Two returns stay on the Topic while an old meeting never borrows the next meeting's live controls."""
        self.begin()
        self.end()
        self.later()
        url = self.url()
        preview = self.client_b.get(url, {"motion": str(self.t)})
        self.assertContains(preview, "Take to this meeting")
        page = self.client_b.post(url, dict(action="take_motion", shown=preview.context["motion_preview"]["token"]))
        self.assertContains(page, "The Board is discussing this motion.")
        self.assertNotContains(self.client_a.get(self.topic_url), "Put to a Board vote")
        first = self.client_b.get(self.original)
        self.assertFalse(first.context["current_motions"])
        self.assertContains(first, "The Suggestion went back to the Board.")
        self.end()
        topic = self.client_a.get(self.topic_url)
        self.assertContains(topic, "The Suggestion came back to the Board.", count=2)
        self.assertContains(topic, "Budget ended before a vote opened.")
        self.assertContains(topic, "Next meeting ended before a vote opened.")

    def test_only(self):
        """The meetings-only notice leaves discussion open without offering a vote there."""
        self.begin()
        self.end()
        models.VotingRuleCheck.objects.create(living_organism=self.lo, body="BOARD", line="outside",
                                              checked_by=self.a, rule={"answer": "NO", "clause": "18(b)"})
        page = self.client_a.get(self.topic_url)
        self.assertContains(page, "The trustees can decide only at a meeting.")
        self.assertNotContains(page, "Put to a Board vote")
        self.assertNotContains(page, "cannot hold a vote at a meeting yet")
        self.later()
        self.assertContains(self.client_b.get(self.url(), {"motion": str(self.t)}), "Take to this meeting")

    def test_expired(self):
        """An unattended expiry restores the Topic without revealing the meeting when the switch is off."""
        self.begin()
        advance_to(self.m.starts_at + timedelta(hours=14))
        timed_events_cq.wake_meetings()
        self.client_a = signed_in(self.a)
        self.assertContains(self.client_a.get(self.topic_url), "Put to a Board vote")
        with override_settings(INTEVIA_BOARD_MEETINGS=False):
            self.assertEqual(self.client_a.get(self.original).status_code, 404)
            self.assertNotContains(self.client_a.get(self.topic_url), "Budget ended before a vote opened.")
