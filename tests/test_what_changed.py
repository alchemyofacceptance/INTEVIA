"""The release page: what a person reads, and the version that comes from the same file. No database."""
import re
from datetime import datetime, timezone
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from core import release_days, what_changed

ENTRY = "### Mended\n\n- **Thing {0}.** Words {0}.\n\n"


def made_up(count, first="## v1.0.0 · The Beta opens\n\n"):
    text = "".join(f"## v1.0.{n}\n\n" + ENTRY.format(n) for n in range(count - 1, 0, -1))
    return what_changed.read(text + first + ENTRY.format(0) + "## Before the Beta\n\n" + ENTRY.format("early"))


@override_settings(ALLOWED_HOSTS=["testserver"])
class WhatChanged(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch("django.contrib.auth.middleware.get_user", return_value=AnonymousUser()))
        self.days = {}
        self.enterContext(patch.object(release_days, "days", side_effect=lambda: self.days))

    def read(self, address, found=None):
        with patch.object(what_changed, "releases", return_value=found or what_changed.releases()):
            return self.client.get(address)

    def test_the_file_gives_the_version_and_a_visitor_reads_it(self):
        """The running version is the first heading of the file, and every line of it is shown to a visitor."""
        found = what_changed.releases()
        self.assertEqual(settings.INTEVIA_RELEASE, what_changed.version(found))
        page = self.read(reverse("what_has_changed"))
        for release in found:
            self.assertContains(page, release.name)
            for _, items in release.parts:
                for name, words in items:
                    self.assertContains(page, f"<p><strong>{name}</strong> {words}</p>", html=True)
        self.assertNotRegex(page.content.decode().split("<main")[1].split("</main>")[0], r"\b(CQ|LO)\b")

    def test_each_release_keeps_its_own_address(self):
        """One release stands alone at its address, with the way to the one before, the one after and the whole list."""
        found = made_up(3)
        page = self.read("/what-has-changed/v1.0.1/", found)
        self.assertContains(page, "Words 1.")
        self.assertNotContains(page, "Words 0.")
        self.assertNotContains(page, "Words 2.")
        self.assertContains(page, "/tree/v1.0.1")
        for address in ("/what-has-changed/v1.0.0/", "/what-has-changed/v1.0.2/", "/what-has-changed/"):
            self.assertContains(page, f'href="{address}"')
        self.assertNotContains(self.read("/what-has-changed/before-the-beta/", found), "/tree/")
        self.assertEqual(self.read("/what-has-changed/v1.0.9/", found).status_code, 404)

    def test_more_than_ten_releases_end_in_links(self):
        """The newest is open, nine are folded, and older ones are links alone, newest first."""
        page = self.read(reverse("what_has_changed"), made_up(12)).content.decode()
        main = page[page.index("<main"):page.index("</main>")]
        self.assertEqual(main.count("<details"), 9)
        self.assertEqual(re.findall(r"Words (\w+)\.", main), [str(n) for n in range(11, 1, -1)])
        self.assertEqual(re.findall(r'<li><a href="/what-has-changed/([^/]+)/"', main), ["v1.0.1", "v1.0.0", "before-the-beta"])

    def test_the_test_site_says_what_it_is(self):
        """INTEVIA shows each release's number and day. The test site shows no number of its own, no code link, and only its own day."""
        found = made_up(3)
        self.days = {f"v1.0.{n}": datetime(2027, 5, 10 + n, 20, 5, tzinfo=timezone.utc) for n in range(3)}
        page = self.read(reverse("what_has_changed"), found)
        self.assertContains(page, "On INTEVIA since")
        self.assertContains(page, "12 May 2027, 20:05 UTC")
        self.assertContains(page, "v1.0.1 · 11 May 2027")
        self.assertNotContains(page, "test site")
        with self.settings(INTEVIA_TEST_SITE=True):
            page = self.read(reverse("what_has_changed"), found)
            self.assertContains(page, "On trial</h2>")
            self.assertContains(page, "On this test site since")
            self.assertContains(page, ">INTEVIA test site</a>")
            self.assertNotContains(page, "11 May 2027")
            self.assertNotContains(page, "/tree/v1.0.2")
            self.assertContains(self.read("/what-has-changed/v1.0.2/", found), "tried here before it comes to INTEVIA")

    def test_a_file_that_would_mislead_is_refused(self):
        """A number twice, out of order, of another form or without words cannot be read, so the site does not start with it."""
        self.assertEqual(what_changed.version(made_up(1)), "v1.0.0")
        self.assertEqual(what_changed.version(made_up(1, "## v1.1.0\n\n")), "v1.1.0")
        one = "## v1.0.1\n\n" + ENTRY.format(1)
        for text in ("", one + one, one + one.replace("v1.0.1", "v1.0.2"), one.replace("v1.0.1", "v1.0"),
                     one.replace("v1.0.1", "Next"), "## v1.0.1\n", "## v1.0.1\n\n### New\n", one.replace("Mended", "Other"),
                     one.replace("- **Thing", "* **Thing"), "## Before the Beta\n\n" + ENTRY.format(0) + one):
            with self.subTest(text=text), self.assertRaises(what_changed.Unreadable):
                what_changed.read(text)
