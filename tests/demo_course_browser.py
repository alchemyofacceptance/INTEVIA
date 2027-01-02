"""The test substitutes 845 at one boundary. There is no copied Course."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse

from core import demo_learning as learn
from tests import test_law_acts as law
from tests.demo_browser import capture, launch, sync_playwright
from tests.demo_topic_browser import founding, signed_in


@override_settings(ALLOWED_HOSTS=["localhost", "testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class Learning(StaticLiveServerTestCase):
    def test_course(self):
        with founding():
            owner, person = law.ordinary_birth(offering_choice="FREE", board_seats=4)
        self.url = self.live_server_url + reverse("organisation_home", args=[owner.organism_id])
        self.cookie = signed_in(person).cookies[settings.SESSION_COOKIE_NAME].value
        self.assertIsNone(learn.course_for(person))
        with ThreadPoolExecutor(1) as pool:
            pool.submit(self.walk, person.pk).result()
        print("Invitation absent by default. Stub start, hide, reload, restore, 4 of 9 and finish verified.")

    def walk(self, person):
        with sync_playwright() as pw:
            browser, page = launch(pw, self)
            assert page.goto(self.url).status == 200
            assert not page.get_by_text("Start the Course", exact=True).count()
            capture(page, "17_unnamed")
            path = "/test-only/course/"
            page.route("**/test-only/course/**", lambda route: route.fulfill(status=200, body="Test destination"))
            def lookup(actor):
                assert actor.pk == person
                return current
            with patch.object(learn, "course_for", lookup):
                current = learn.Course(path, False, 9, 0)
                page.reload()
                capture(page, "18_invitation")
                page.get_by_text("Start the Course", exact=True).click()
                assert page.url.endswith(path)
                page.goto(self.url)
                page.get_by_text("Hide this", exact=True).click()
                page.reload()
                assert not page.get_by_text("Start the Course", exact=True).count()
                capture(page, "19_hidden")
                current = learn.Course(path + "5/", True, 9, 4, 5)
                page.get_by_text("Show the Course invitation again", exact=True).click()
                assert page.get_by_text("4 of 9 done", exact=True).count()
                capture(page, "19b_progress")
                page.get_by_text("Go on with lesson 5", exact=True).click()
                assert page.url.endswith(path+"5/")
                current = learn.Course(path, True, 9, 9)
                page.goto(self.url)
                assert page.get_by_text("9 of 9 done", exact=True).count()
                capture(page, "19c_complete")
                page.get_by_text("Review the Course", exact=True).click()
                assert page.url.endswith(path)
            browser.close()
