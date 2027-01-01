"""The meeting reading adds no represented actions. Check the existing minutes in both media."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse

from tests import test_board_meeting_called as fx
from tests.demo_browser import capture, launch, sync_playwright
from tests.demo_topic_browser import founding, join, signed_in


@override_settings(ALLOWED_HOSTS=["localhost", "testserver"], INTEVIA_BOARD_MEETINGS=True,
                   INTEVIA_TIMED_EVENTS_WAKE=False)
class Minutes(StaticLiveServerTestCase):
    def test_print(self):
        with founding(), patch.object(fx.law, "add_member", join):
            owner, people = fx.board(size=4)
        self.cookie = signed_in(people[0]).cookies[settings.SESSION_COOKIE_NAME].value
        with ThreadPoolExecutor(1) as pool:
            pool.submit(self.walk, owner.organism_id).result()

    def walk(self, org):
        with sync_playwright() as pw:
            browser, page = launch(pw, self)
            assert page.goto(self.live_server_url+reverse("board_minutes", args=[org])).status == 200
            with page.expect_navigation(timeout=30000):
                page.get_by_text("Show these dates", exact=True).click()
            capture(page, "26_minutes")
            page.get_by_text("Print", exact=True).click()
            page.emulate_media(media="print")
            words = page.locator("body").inner_text()
            assert "[DEMO]" in words and "Nothing recorded here is a real decision." in words
            assert "Signed by the Chair" not in words and "Close this demonstration" not in words
            capture(page, "27_print")
            print("Minutes dates submitted. Print media keeps the warning and omits the signature and close action.")
            browser.close()
