"""Account forms as a browser submits them: with an Origin, under the page's own Referrer-Policy."""

import re
import time
from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.core import mail as django_mail
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core.accounts.second_step import service, setup, sign_in
from core.accounts.urls import urlpatterns
from core.models import Identity
from email_foundation.models import AddressRecord
from intevia.test_postgresql_backend.clock import advance
from src.intevia.services.clock import database_now
from tests import second_step_support as second
from tests.s015_0021_support import register_test_learner

SITE = "http://testserver"
TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
FORM = re.compile(r"<form\b([^>]*)>(.*?)</form>", re.DOTALL)


class Browser:
    """A test client that keeps Django's form check on and sends the Origin a browser would send."""

    def __init__(self, case):
        self.case, self.client = case, Client(enforce_csrf_checks=True)

    def submit(self, page, fields, to=None):
        # Read from the page the person has open: the one form that goes to this address, its own token, and the
        # policy that decides the Origin. A form with no action goes to the page's own address.
        here = page.wsgi_request.get_full_path()
        wanted = to or here
        found = []
        for attributes, body in FORM.findall(page.content.decode()):
            action = re.search(r'\baction="([^"]*)"', attributes)
            if 'method="post"' in attributes and (action[1] if action and action[1] else here) == wanted:
                found.append(body)
        self.case.assertEqual(len(found), 1, f"The page must hold one form that goes to {wanted}.")
        for name in fields:
            self.case.assertIn(f'name="{name}"', found[0], f"The form at {wanted} has no such field.")
        token = TOKEN.search(found[0])
        self.case.assertIsNotNone(token, "The form carries no token of its own.")
        policy = page.headers.get("Referrer-Policy", "")
        origin = "null" if policy == "no-referrer" else SITE
        address = wanted
        reply = self.client.post(address, dict(fields, csrfmiddlewaretoken=token.group(1)), HTTP_ORIGIN=origin)
        self.case.assertNotEqual(reply.status_code, 403, (
            f"A browser cannot submit the form at {address}: under Referrer-Policy {policy!r} it sends "
            f"Origin {origin}, and Django's form check refuses it."))
        self.case.assertEqual(policy, "same-origin", f"{address} must use Django's own policy.")
        return reply


@override_settings(
    SETTINGS_MODULE="intevia.alpha_settings", ALLOWED_HOSTS=["testserver"],
    INTEVIA_ACCOUNT_PAGES_ENABLED=True, INTEVIA_ACCOUNT_JOIN_ENABLED=True,
    INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class AccountFormsInABrowserTests(TransactionTestCase):
    def setUp(self):
        second.test_key(self)
        register_test_learner(username="holder")
        self.browser = Browser(self)
        self.client = self.browser.client

    def _link(self, page):
        # The newest link to this page, as the person reads it in their email.
        start = "https://accounts.example.invalid" + reverse(page) + "#"
        line = [line for mail in django_mail.outbox for line in mail.body.splitlines() if line.startswith(start)][-1]
        return line.removeprefix(start).split(".", 1)

    def _form(self, name, fields, expected=302):
        with self.subTest(form=name):
            page = self.client.get(reverse(name))
            self.assertEqual(page.status_code, 200)
            reply = self.browser.submit(page, fields(page) if callable(fields) else fields)
            self.assertEqual(reply.status_code, expected)
            return reply

    def _let_a_minute_pass(self):
        AddressRecord.objects.update(last_requested_at=database_now() - timedelta(seconds=61))

    def _challenge(self):
        return str(AddressRecord.objects.get().challenge_id)

    def test_every_account_form_is_accepted_from_a_browser(self):
        """Every account form passes Django's form check when it is sent as a browser sends it."""
        first, changed, chosen = (token_urlsafe(24) for _ in range(3))
        self._form("account-join", lambda page: {
            "name": "Rowan Hill", "username": "meadow", "email": "rowan@example.invalid", "password": first,
            "accept": "on", "request_id": page.context["request_id"]})
        person = Identity.objects.get(credential__username="meadow")
        self._let_a_minute_pass()
        self._form("account-check", {"challenge": self._challenge()})
        self._let_a_minute_pass()
        self._form("account-correct", {
            "challenge": self._challenge(), "email": "hill@example.invalid", "password": first})
        challenge, proof = self._link("account-confirm")
        self._form("account-confirm", {"challenge": challenge, "proof": proof}, 200)
        self.assertEqual(AddressRecord.objects.get().verified_address, "hill@example.invalid")
        self._form("account-change", {"current": first, "new_password": changed, "repeat": changed})
        # Two-factor authentication: the password, the first code, then the ten recovery codes.
        self._form("second-step-setup", {"password": changed})
        person.refresh_from_db()
        secret = service.pending_secret(person, UUID(self.client.session[setup.SETUP])).secret
        shown = self._form("second-step-scan", {"code": second.code(secret)}, 200)
        with self.subTest(form="second-step-cancel"):
            # A cancel that names another set-up ends nothing, and still has to pass the form check.
            self.assertEqual(self.browser.submit(shown, {"issue": ""}, reverse("second-step-cancel")).status_code, 302)
        codes = [code for code, _ in shown.context["codes"]]
        with self.subTest(form="second-step-finish"):
            done = self.browser.submit(shown, {"saved": "yes", "shown": codes, "issue": shown.context["issue"]},
                                       reverse("second-step-finish"))
            self.assertEqual(done.status_code, 302)
            self.assertTrue(sign_in.is_on(person))
        with self.subTest(form="logout"):
            you = self.client.get(reverse("f0-you"))
            self.assertEqual(self.browser.submit(you, {}, reverse("logout")).status_code, 302)
        advance(timedelta(seconds=30))
        self._form("login", {"username": "meadow", "password": changed})
        self._form("second-step-code", {"code": second.code(secret)})
        self.assertIn(SESSION_KEY, self.client.session)
        with self.subTest(form="second-step-recovery"):
            again = Browser(self)
            page = again.client.get(reverse("login"))
            again.submit(page, {"username": "meadow", "password": changed})
            page = again.client.get(reverse("second-step-recovery"))
            self.assertEqual(again.submit(page, {"code": codes[0]}).status_code, 302)
            self.assertIn(SESSION_KEY, again.client.session)
        self._form("account-forgotten", {"username": "meadow"}, 200)
        with self.subTest(form="account-reset"):
            holder, proof = self._reset_link()
            reply = self._form("account-reset", {
                "holder": holder, "proof": proof, "new_password": chosen, "repeat": chosen}, 200)
            self.assertContains(reply, "Password changed. Sign in again.")

    def _reset_link(self):
        deadline = time.monotonic() + 20
        while True:
            try:
                return self._link("account-reset")
            except IndexError:
                self.assertLess(time.monotonic(), deadline, "The recovery email was not sent.")
                time.sleep(0.05)


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_ACCOUNT_PAGES_ENABLED=True, DEBUG=False)
class AccountFormRefusalTests(SimpleTestCase):
    def test_a_refused_account_form_shows_our_own_card(self):
        """A person refused by the form check on any account page sees INTEVIA's refusal and a way on."""
        ways_back = {
            "logout": "shell", "account-confirm": "account-check", "account-reset": "account-forgotten",
            "second-step-finish": "second-step-setup", "second-step-cancel": "second-step-setup"}
        names = [route.name for route in urlpatterns] + ["login", "logout"]
        for name in names:
            with self.subTest(form=name):
                address = reverse(name) + ("?application=" + "a" * 32 if name in ("login", "account-join") else "")
                reply = Client(enforce_csrf_checks=True).post(address, {"password": "typed"}, HTTP_ORIGIN="null")
                self.assertContains(reply, "The form could not be submitted</h1>", status_code=403)
                self.assertContains(reply, "Its security check did not pass.", status_code=403)
                self.assertContains(reply, 'role="alert"', status_code=403)
                self.assertNotContains(reply, "typed", status_code=403)
                self.assertContains(reply, 'class="button secondary" href="%s"' % (
                    reverse(ways_back[name]) if name in ways_back else address), status_code=403)
                self.assertIn("no-store", reply["Cache-Control"])
                self.assertEqual(reply["Referrer-Policy"], "same-origin")

    def test_closed_account_pages_offer_no_way_into_themselves(self):
        """While the account pages are closed, their addresses keep Django's own answer."""
        with self.settings(INTEVIA_ACCOUNT_PAGES_ENABLED=False):
            reply = Client(enforce_csrf_checks=True).post(reverse("account-join"), {})
        self.assertNotContains(reply, "Open this page again", status_code=403)


class LinksIntoFoldedWordsTests(SimpleTestCase):
    def test_no_link_points_at_a_closed_fold(self):
        """No page links to a closed fold itself: a browser opens a fold only for a target inside it."""
        pages = {path: path.read_text(encoding="utf-8")
                 for path in Path(settings.BASE_DIR, "core/templates").rglob("*.html")}
        targets = {name for text in pages.values() for name in re.findall(r'href="[^"#]*#([\w-]+)"', text)}
        self.assertIn("terms", targets)
        for path, text in pages.items():
            for fold in re.findall(r"<details\b[^>]*>", text):
                name = re.search(r'\bid="([\w-]+)"', fold)
                if name and not re.search(r"\bopen\b", fold):
                    self.assertNotIn(name.group(1), targets, f"{path.name}: the link would do nothing.")
