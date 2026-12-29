from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import cq, discussion_posts
from tests.test_board_meeting import together
from tests.test_board_meeting_called import board, called
from tests import test_cq_clarity as clarity
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class MeetingMotionPageTests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic

    def start(self):
        self.m, self.people = called()
        self.lo = self.m.board.parent_organism
        self.org = self.lo.organism_id
        together(self.m, self.people)
        self.a, self.b, self.c = self.people
        self.client_a, self.client_b, self.client_c = [signed_in(p) for p in self.people]
        self.url = reverse("board_meeting", args=[self.org, self.m.meeting_uuid])
        self.scope = dict(credential=self.a.credential, organism_uuid=self.org,
                          circle_uuid=self.m.board.circle_uuid)
        self.j, self.category, self.post = self.topic(self.scope)
        self.preview_url = self.url + "?motion=" + str(self.j["thread_uuid"])

    def press(self):
        page = self.client_b.get(self.preview_url)
        self.assertContains(page, "Open on Saturdays")
        self.assertContains(page, "Take to this meeting")
        return dict(action="take_motion", shown=page.context["motion_preview"]["token"])

    def test_take_exact_words(self):
        """The leader alone takes the displayed version and every trustee sees its binding."""
        self.start()
        self.assertContains(self.client_b.get(self.url), "Review the opening hours")
        self.assertNotContains(self.client_a.get(self.url), "Review the opening hours")
        press = self.press()
        self.assertEqual(self.client_a.post(self.url, press).status_code, 409)
        self.assertFalse(models.MeetingMotion.objects.exists())
        page = self.client_b.post(self.url, press)
        self.assertContains(page, "The Board is discussing this motion.")
        motion = models.MeetingMotion.objects.get(meeting=self.m)
        self.assertEqual(motion.version_uuid, self.post["version"])
        self.assertEqual(motion.thread_uuid, self.j["thread_uuid"])
        self.assertContains(self.client_c.get(self.url), "The Board is discussing this motion.")
        self.assertContains(page, reverse("discussion_topic", args=[self.org, self.m.board.circle_uuid, motion.thread_uuid]))
        self.assertEqual(self.client_b.post(self.url, press).status_code, 200)
        self.assertEqual(models.MeetingMotion.objects.count(), 1)

    def test_discussion_first(self):
        """A Suggestion begun in Discussion first disappears from the choices and a stale press saves nothing."""
        self.start()
        press = self.press()
        cq.put_forward(**self.j, version_uuid=self.post["version"], request_uuid=uuid4())
        page = self.client_b.post(self.url, press)
        self.assertContains(page, "Nothing changed", status_code=409)
        self.assertFalse(models.MeetingMotion.objects.exists())
        self.assertEqual(page.context["candidates"], [])

    def test_non_suggestion(self):
        """The meeting list excludes a Question and its preview."""
        self.start()
        other, _, _ = self.topic(self.scope, topic_type="QUESTION", title="A conversation")
        self.assertNotContains(self.client_b.get(self.url), "A conversation")
        self.assertEqual(self.client_b.get(self.url + "?motion=" + str(other["thread_uuid"])).status_code, 409)

    def test_member_and_stranger(self):
        """A member without a seat and a stranger cannot read, preview or take a motion."""
        self.start()
        press = self.press()
        _, outsiders = board()
        for person in (add_member(self.lo), outsiders[0]):
            client = signed_in(person)
            self.assertEqual(client.get(self.url).status_code, 404)
            self.assertEqual(client.get(self.preview_url).status_code, 404)
            self.assertEqual(client.post(self.url, press).status_code, 404)
        self.assertFalse(models.MeetingMotion.objects.exists())

    def test_switch_off(self):
        """With the switch off the motion preview and command are both 404."""
        self.start()
        press = self.press()
        with override_settings(INTEVIA_BOARD_MEETINGS=False):
            self.assertEqual(self.client_b.get(self.preview_url).status_code, 404)
            self.assertEqual(self.client_b.post(self.url, press).status_code, 404)
        self.assertFalse(models.MeetingMotion.objects.exists())

    def test_changed_words(self):
        """An edit after preview refuses the old version and offers the new words."""
        self.start()
        press = self.press()
        updated = discussion_posts.edit_post(**self.j, category_uuid=self.category, post_uuid=self.post["post"],
                                             predecessor=self.post["version"], request_uuid=uuid4(),
                                             markdown="Open on Sundays")
        page = self.client_b.post(self.url, press)
        self.assertContains(page, "Nothing changed", status_code=409)
        self.assertFalse(models.MeetingMotion.objects.exists())
        fresh = self.client_b.get(self.preview_url)
        self.assertContains(fresh, "Open on Sundays")
        self.assertEqual(fresh.context["motion_preview"]["version"], updated["version"])
