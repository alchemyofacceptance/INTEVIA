"""Personal destinations must survive a fresh, script-free request."""
from types import SimpleNamespace

from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve, reverse

from tests.test_f0_ui import Markup


@override_settings(INTEVIA_ACCOUNT_PAGES_ENABLED=False)
class YouTabTests(SimpleTestCase):
    def test_bookmarks_open_only_the_chosen_domain(self):
        """Each tab has its own current link and exposes only its domain's actions without scripts."""
        you = reverse("f0-you")
        tabs_of_you = [you, you + "?tab=organisation", you + "?tab=service", you + "?tab=library", you + "?tab=education"]
        # The tab "Organisation" reads the record, so it has its own tests: tests/test_organisation_people.py.
        urls = [tabs_of_you[0], *tabs_of_you[3:]]
        destinations = [
            ("Your activity", ["event-list"]),
            ("Reading and notes", ["my_reading_list", "my_study_notes"]),
            ("My Courses", ["education_home"]),
        ]
        for index, address in enumerate(urls):
            with self.subTest(address=address):
                request = RequestFactory().get(address)
                request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Alex Morgan")
                request.resolver_match = resolve(request.path_info)
                response = request.resolver_match.func(request)
                self.assertEqual(response.status_code, 200)
                page = Markup(response.content.decode())
                main, = page.select("main")
                tabs, = page.select("nav", within=main, classes=("form-tabs",))
                links = page.select("a", within=tabs)
                self.assertEqual([link["attrs"]["href"] for link in links], tabs_of_you)
                self.assertEqual([link["text"] for link in links], ["You", "Organisation", "Service", "Library", "Education"])
                self.assertEqual(page.select("a", within=tabs, **{"aria-current": "page"}), [links[tabs_of_you.index(address)]])
                self.assertEqual(page.select("h1", within=main)[0]["text"], destinations[index][0])
                for other, (_, routes) in enumerate(destinations):
                    for route in routes:
                        self.assertEqual(bool(page.select("a", within=main, href=reverse(route))), other == index)
                self.assertEqual(bool(page.select("form", within=main, action=reverse("logout"))), index == 0)
                self.assertTrue(page.select("a", within=main, classes=("button",), href=reverse("shell")))
