"""The Board leader and Discussion compete for one permanent initiation."""
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.test import TransactionTestCase, override_settings

from core import board_meetings as meet, meeting_vote as vote, models
from src.intevia.services import cq, discussion
from tests import test_cq_clarity as clarity
from tests.test_board_meeting import together
from tests.test_board_meeting_called import called


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Entry(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands
    topic = clarity.CQClarityTests.topic
    facts = clarity.CQClarityTests.facts

    def ready(self, *, attend=True, clarity_on=True):
        self.m, people = called(clarity_on=clarity_on)
        self.a, self.b, self.c = people
        self.lo = self.m.board.parent_organism
        self.scope = dict(credential=self.a.credential, organism_uuid=self.lo.organism_id,
                          circle_uuid=self.m.board.circle_uuid)
        if attend:
            together(self.m, people)
        self.j, self.category, post = self.topic(self.scope)
        self.post = post["post"]
        self.t, self.v, self.k = self.j["thread_uuid"], post["version"], uuid4()

    def take(self):
        return vote.take(self.m, self.b, self.t, self.v, self.k)

    def start(self):
        return cq.put_forward(**self.j, version_uuid=self.v, request_uuid=uuid4())

    def test_owner(self):
        """A leader takes another trustee's exact words once and the author remains on the act."""
        self.ready()
        x = self.take()
        self.assertEqual(self.take(), x)
        row = self.facts(self.k)
        self.assertEqual(row["facts"]["author"], self.a.pk)
        self.assertEqual(row["authority_source"]["route"], "MEETING_LEADER")
        self.assertEqual(row["facts"]["meeting"], str(self.m.meeting_uuid))
        self.assertIsNone(row["facts"]["deadline"])
        self.assertEqual(row["facts"]["phase"], "PREPARATION")

    def raw(self, person, m=None):
        return vote.Motion.objects.create(meeting=m or self.m, leader=person, actor_epoch=person.access_epoch,
                                          request_uuid=self.k, thread_uuid=self.t, version_uuid=self.v)

    def test_no(self):
        """No stays in force in Discussion even when a legitimate meeting can take the same words."""
        self.ready()
        models.VotingRuleCheck.objects.create(living_organism=self.lo, body="BOARD", line="outside",
                                              checked_by=self.a, rule={"answer": "NO", "clause": "18(b)"})
        with self.assertRaises(cq.CQRefused) as denied:
            self.start()
        self.assertEqual(denied.exception.code, "CQ_MEETING_ONLY")
        board = discussion._board_id(self.lo.organism_id, self.m.board.circle_uuid)
        with self.assertRaises(DatabaseError), transaction.atomic():
            cq._execute(self.a, self.lo.organism_id, board, self.t, "INITIATE", self.k,
                        dict(version=self.v, meeting=self.m.meeting_uuid), meet.database_now())
        self.take()
        other, _, post = self.topic(self.scope, title="Another decision")
        with self.assertRaises(cq.CQRefused) as denied:
            cq.put_forward(**other, version_uuid=post["version"], request_uuid=uuid4())
        self.assertEqual(denied.exception.code, "CQ_MEETING_ONLY")

    def test_database_leader(self):
        """The database requires an open meeting and its current leader even on a direct write."""
        self.ready(attend=False)
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.raw(self.b)
        together(self.m, (self.a, self.b, self.c))
        for person in (self.a, self.c):
            with self.assertRaises(DatabaseError), transaction.atomic():
                self.raw(person)
        meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"])
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.raw(self.b)
        self.assertFalse(vote.Motion.objects.exists())

    def test_foreign(self):
        """A second Board's confirmed leader cannot take the first Board's words."""
        self.ready()
        other, people = called()
        together(other, people)
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.raw(people[1], other)
        self.assertFalse(vote.Motion.objects.exists())

    def test_ordinary_only(self):
        """Excluded attachments and non-Suggestions leave neither initiation nor binding."""
        self.ready()
        for kind in ("PUBLISH_AND_ADOPT_POLICY", "ELECTION", "OFFICE", "PAYMENT"):
            with self.assertRaisesRegex(meet.Refused, "Policies, seats, offices and payments"):
                vote.take(self.m, self.b, self.t, self.v, self.k, attachment={"kind": kind})
        other, _, post = self.topic(self.scope, topic_type="QUESTION", title="A conversation")
        self.t, self.v = other["thread_uuid"], post["version"]
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.raw(self.b)
        self.assertFalse(vote.Motion.objects.exists())
        self.assertFalse(discussion._rows("SELECT FROM public.core_cqact WHERE act_uuid=%s", [self.k]))

    def test_stale(self):
        """A wrong version rolls back the binding and a changed retry cannot replace the receipt."""
        self.ready()
        with self.assertRaises(meet.Refused):
            vote.take(self.m, self.b, self.t, uuid4(), self.k)
        self.assertFalse(vote.Motion.objects.exists())
        x = self.take()
        with self.assertRaises(meet.Refused):
            vote.take(self.m, self.b, self.t, uuid4(), self.k)
        with self.assertRaises(DatabaseError), transaction.atomic():
            vote.Motion.objects.filter(pk=x.pk).update(thread_uuid=uuid4())
        with self.assertRaises(DatabaseError), transaction.atomic():
            x.delete()
        self.assertEqual(self.take(), x)

    def test_meeting_first(self):
        """Discussion waits for the meeting initiation and cannot advance it after losing."""
        self.ready()
        x, other = self.race(self.take, self.start)
        with self.assertRaises(discussion.DiscussionRefused):
            other.result()
        for command in (cq.mark_prepared, cq.withdraw):
            with self.assertRaises(discussion.DiscussionRefused):
                command(**self.j, request_uuid=uuid4())
        self.assertEqual(cq.phase(**self.j)["phase"], "PREPARATION")
        self.assertEqual(vote.Motion.objects.get(), x)

    def test_discussion_first(self):
        """The leader waits for Discussion and cannot bind a previously initiated Suggestion."""
        self.ready()
        _, other = self.race(self.start, self.take)
        with self.assertRaises(meet.Refused):
            other.result()
        self.assertFalse(vote.Motion.objects.exists())
        self.assertEqual(cq.phase(**self.j)["phase"], "PREPARATION")

    def test_two_topics(self):
        """Two concurrent presses for different Suggestions leave one live motion."""
        self.ready()
        second, _, post = self.topic(self.scope, title="Sunday too")
        x, other = self.race(self.take, lambda: vote.take(
            self.m, self.b, second["thread_uuid"], post["version"], uuid4()))
        with self.assertRaisesRegex(meet.Refused, "Finish the current motion"):
            other.result()
        self.assertEqual(vote.Motion.objects.get(), x)

    def test_activity(self):
        """Taking a motion ends a pending report about the leader without changing who is present."""
        from core import meeting_departures as departures
        self.ready()
        view = meet.snapshot(self.m, self.b)
        departures.report(self.m, self.a, view["mine"].pk, "Quiet")
        self.take()
        now = meet.snapshot(self.m, self.a)
        self.assertFalse(now["departures"]["pending"])
        self.assertEqual(now["present"], view["present"])

    def test_hidden(self):
        """The meeting cannot initiate an opening post its author has hidden."""
        from src.intevia.services import discussion_posts as posts
        self.ready()
        posts.set_post_hidden(**self.j, category_uuid=self.category, post_uuid=self.post,
                              request_uuid=uuid4(), hidden=True)
        with self.assertRaises(meet.Refused):
            self.take()
        self.assertFalse(vote.Motion.objects.exists())

    def test_no_generic_deadline(self):
        """The author cannot preview preparation or start a ballot by waiting for Discussion's clock."""
        from datetime import timedelta
        from intevia.test_postgresql_backend.clock import advance_to
        from core import outside_meeting
        self.ready()
        self.take()
        self.assertTrue(outside_meeting.before_board(self.lo))
        panel = cq.board_topic_vote(**self.j, preview_prepared=True, include_due=True)
        self.assertNotIn("operation", panel)
        self.assertNotIn("confirmation", panel)
        advance_to(self.m.starts_at + timedelta(days=45))
        cq.catch_up(credential=self.a.credential)
        self.assertEqual(cq.phase(**self.j)["phase"], "WITHDRAWN")
        with self.assertRaises(meet.Refused):
            self.take()

    def test_floor(self):
        """A leader's press through a trigger still requires the constitutional minimum Board size."""
        from tests.test_board_discussion_count import BoardDiscussionCountTests
        self.ready()
        BoardDiscussionCountTests.leave_seat(self, self.lo, self.c)
        with self.assertRaisesRegex(meet.Refused, "fewer trustees"):
            self.take()
        self.assertFalse(vote.Motion.objects.exists())
        self.assertFalse(discussion._rows("SELECT FROM public.core_cqact WHERE act_uuid=%s", [self.k]))
