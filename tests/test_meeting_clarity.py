"""One living set of answers on the current wording."""
from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from core import board_meetings as meet, meeting_vote as vote
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import cq, discussion_posts as posts
from tests import test_meeting_entry as entry


class Room:
    ready = entry.Entry.ready
    take = entry.Entry.take
    topic = entry.Entry.topic
    race = entry.Entry.race
    facts = entry.Entry.facts

    def start_room(self):
        self.ready()
        self.x = self.take()
        self.say(self.b, "PREPARED")

    def say(self, person, action="CONFIRM", **kwargs):
        return vote.respond(self.x, person, self.v, uuid4(), action, **kwargs)

    def view(self):
        return vote.clarity(self.x, self.a)


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Clarity(Room, TransactionTestCase):
    def test_question(self):
        """Only the questioner's own confirmation clears it and the author has to answer too."""
        self.start_room()
        self.say(self.c, "QUESTION")
        self.say(self.b)
        self.say(self.a)
        self.assertFalse(self.view()["ready"])
        self.assertEqual(self.view()["questions"][0]["member"]["person"], self.c.pk)
        self.say(self.c)
        self.assertTrue(self.view()["ready"])

    def test_recusal(self):
        """Recusal cannot clear the person's outstanding question."""
        self.start_room()
        self.say(self.c, "QUESTION")
        self.say(self.c, "CONFLICT", basis="Interested")
        self.say(self.a)
        self.say(self.b)
        self.assertFalse(self.view()["ready"])
        self.assertEqual(self.view()["conflicts"], [self.c.pk])
        with self.assertRaises(meet.Refused):
            self.say(self.c)

    def test_words(self):
        """An edit makes every earlier answer stale."""
        self.start_room()
        self.say(self.b)
        self.say(self.a)
        result = posts.edit_post(**self.j, category_uuid=self.category, post_uuid=self.post, predecessor=self.v,
                                 request_uuid=uuid4(), markdown="Open on Sundays")
        with self.assertRaises(meet.Refused):
            self.say(self.c)
        self.v = result["version"]
        self.assertEqual(self.view()["confirmed"], [])
        self.say(self.c)
        self.assertFalse(self.view()["ready"])

    def test_withdraw(self):
        """Only the current leader withdraws and the opening post is still readable."""
        self.start_room()
        with self.assertRaises(meet.Refused):
            self.say(self.a, "WITHDRAW")
        self.say(self.b, "WITHDRAW")
        self.assertEqual(self.view()["phase"], "WITHDRAWN")
        self.assertIn("Open on Saturdays", str(posts.read_thread(**self.j)))
        with self.assertRaises(meet.Refused):
            self.say(self.c)

    def test_close(self):
        """A meeting close beats a waiting answer and leaves one expiry receipt."""
        self.start_room()
        _, other = self.race(lambda: meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"]),
                             lambda: self.say(self.c))
        with self.assertRaises(meet.Refused):
            other.result()
        self.assertEqual(self.facts(self.view()["head"])["facts"]["reason"], "MEETING_ENDED")

    def test_expiry(self):
        """The twelve-hour limit ends unfinished business even without a leader's press."""
        self.start_room()
        advance_to(self.m.starts_at + timedelta(hours=12))
        cq.catch_up(credential=self.c.credential)
        self.assertEqual(cq.phase(**self.j)["phase"], "WITHDRAWN")

    def test_off(self):
        """A waiver cannot silently bypass the meeting's Clarity stage."""
        self.ready(clarity_on=False)
        self.x = self.take()
        with self.assertRaisesRegex(meet.Refused, "Clarity rule"):
            self.say(self.b, "PREPARED")
        self.say(self.b, "WITHDRAW")
