"""Sign-in comes back to the page a person asked for, through the two-factor step, and to a page of this site alone (direction 222)."""

from datetime import timedelta

from django.test import RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse

from core import application_entry
from intevia.test_postgresql_backend.clock import advance
from tests import second_step_support as second
from tests.test_founding_conceive import PASSWORD, founder_with_terms


@override_settings(ALLOWED_HOSTS=["testserver"])
class SignInReturns(TransactionTestCase):
    def test_a_person_with_two_factor_lands_on_the_page_asked_for(self):
        """The address is carried from the page to sign-in, to the code, and back to the page."""
        person, _ = founder_with_terms()
        secret, _, _ = second.turn_on(self, person, PASSWORD)
        advance(timedelta(seconds=30))  # The set-up used the current code.
        page = reverse("event-list")
        asked = self.client.get(page)
        self.assertRedirects(asked, reverse("login") + "?next=" + page, fetch_redirect_response=False)
        code = self.client.post(asked["Location"], {"username": person.credential.username, "password": PASSWORD})
        self.assertIn("next=", code["Location"])
        done = self.client.post(code["Location"], {"code": second.code(secret)})
        self.assertEqual((done.status_code, done["Location"]), (302, page))

    def test_a_person_without_it_does_too(self):
        """With two-factor off, the password alone leads back to the page."""
        person, _ = founder_with_terms()
        page = reverse("event-list")
        done = self.client.post(reverse("login") + "?next=" + page, {"username": person.credential.username, "password": PASSWORD})
        self.assertEqual((done.status_code, done["Location"]), (302, page))

    def test_only_a_page_of_this_site_is_followed(self):
        """Another host, another scheme, tricks with slashes, an address that is no page, and sign-out all lead Home."""
        ours = reverse("event-list")
        for asked in ("https://elsewhere.example/", "//elsewhere.example/", "/\\elsewhere.example/", "\\\\elsewhere.example", "///elsewhere.example",
                      "javascript:alert(1)", "http:events/", " //elsewhere.example", "/%0d%0aSet-Cookie:a=b", "/no/such/page/",
                      "https://testserver" + ours, reverse("logout"), reverse("login"), "events"):
            with self.subTest(asked), self.assertLogs("core.application_entry", "WARNING"):
                self.assertEqual(application_entry.login_destination(RequestFactory().get("/login/", {"next": asked}))["Location"], reverse("shell"))
        kept = ours + "?page=2"
        self.assertEqual(application_entry.login_destination(RequestFactory().get("/login/", {"next": kept}))["Location"], kept)

    def test_an_address_that_only_takes_a_press_leads_home(self):
        """A press made signed out is not made again by signing in, and its address opens no page."""
        press = reverse("event-register-self", args=["any"])
        self.assertEqual(self.client.post(press)["Location"], reverse("login") + "?next=" + press)
        with self.assertLogs("core.application_entry", "WARNING"):
            self.assertEqual(application_entry.login_destination(RequestFactory().get("/login/", {"next": press}))["Location"], reverse("shell"))
