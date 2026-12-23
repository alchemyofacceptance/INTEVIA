"""Sign-in with two-factor authentication: no session until the password and a code are both right."""
from datetime import timedelta

from django.contrib.auth import SESSION_KEY
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from core.accounts.common import TOO_MANY_WRONG_PASSWORDS
from core.accounts.second_step import sign_in
from core.models import SecondStep, SecondStepRecoveryCode
from core.session import SESSION_SECOND_STEP_KEY
from core.views import SIGNIN_UNAVAILABLE
from intevia.test_postgresql_backend.clock import advance
from tests import s015_0021_support as fixtures
from tests import second_step_support as second

PASSWORD = "governed-test-password"


@override_settings(ALLOWED_HOSTS=["testserver"],
                   PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SecondStepSignInTests(TransactionTestCase):
    def setUp(self):
        self.person = fixtures.register_test_learner(username="rowanbrook", password=PASSWORD)
        self.plain = fixtures.register_test_learner(username="hazelmere", password=PASSWORD)
        self.secret, self.values, self.tag = second.turn_on(self, self.person, PASSWORD)
        # The set-up used the current code. The next sign-in needs a later one.
        advance(timedelta(seconds=30))
        self.login, self.code_url = reverse("login"), reverse("second-step-code")
        self.recovery_url, self.you = reverse("second-step-recovery"), reverse("f0-you")

    def _password(self, client, username="rowanbrook", password=PASSWORD):
        return client.post(self.login, {"username": username, "password": password})

    def _signed_out(self, client):
        self.assertNotIn(SESSION_KEY, client.session)
        reply = client.get(self.you)
        self.assertEqual(reply.status_code, 302)
        self.assertTrue(reply["Location"].startswith(self.login))

    def test_no_session_until_both_are_right(self):
        """The right password alone signs nobody in. A wrong code changes nothing. The right code does."""
        reply = self._password(self.client)
        self.assertEqual((reply.status_code, reply["Location"]), (302, self.code_url))
        self._signed_out(self.client)
        shown = self.client.get(self.code_url)
        self.assertContains(shown, "Enter your code")
        self.assertNotContains(shown, "rowanbrook")
        wrong = self.client.post(self.code_url, {"code": "000000" if second.code(self.secret) != "000000" else "111111"})
        self.assertContains(wrong, sign_in.WORDS["wrong_code"], status_code=400)
        self.assertContains(wrong, sign_in.CLOCK_HINT, status_code=400)
        self._signed_out(self.client)
        empty = self.client.post(self.code_url, {"code": ""})
        self.assertEqual(empty.status_code, 400)
        spaced = " ".join(second.code(self.secret))
        done = self.client.post(self.code_url, {"code": spaced})
        self.assertEqual((done.status_code, done["Location"]), (302, reverse("shell")))
        self.assertIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.client.session[SESSION_SECOND_STEP_KEY], str(self.tag))
        self.assertNotIn(sign_in.PENDING, self.client.session)
        self.assertEqual(self.client.get(self.you).status_code, 200)
        again = self.client.get(self.code_url)
        self.assertEqual((again.status_code, again["Location"]), (302, reverse("shell")))

    def test_a_refused_code_is_never_sent_back_in_the_page(self):
        """After a refusal on the code page or the recovery page, what was typed is nowhere in the reply."""
        self._password(self.client)
        wrong = "918273" if second.code(self.secret) != "918273" else "918274"
        for address, typed, words in ((self.code_url, wrong, sign_in.WORDS["wrong_code"]),
                                      (self.code_url, "typed-marker-too-long", "Enter the 6-digit code."),
                                      (self.recovery_url, "ZZZZMARKERZZZZQQ", sign_in.WORDS["invalid_recovery"]),
                                      (self.recovery_url, "typed-marker-" * 4, "Enter your recovery code.")):
            with self.subTest(address=address, typed=typed):
                reply = self.client.post(address, {"code": typed})
                self.assertContains(reply, words, status_code=400)
                self.assertNotContains(reply, typed.strip("-"), status_code=400)
                self.assertContains(reply, 'name="code"', status_code=400)
                self.assertContains(reply, "autofocus", status_code=400)
        self.assertContains(self.client.post(self.code_url, {"code": wrong}), sign_in.CLOCK_HINT, status_code=400)

    def test_a_stranger_learns_nothing(self):
        """A wrong password reads the same with it on or off. The code pages open to nobody without a password."""
        on, off = self._password(Client(), password="not-the-password"), self._password(
            Client(), username="hazelmere", password="not-the-password")
        self.assertEqual((on.status_code, off.status_code), (200, 200))
        for reply in (on, off):
            self.assertContains(reply, SIGNIN_UNAVAILABLE)
            self.assertNotContains(reply, "Enter your code")
            self.assertNotContains(reply, "authenticator")
        stranger = Client()
        for name in ("second-step-code", "second-step-recovery", "second-step-no-code"):
            for reply in (stranger.get(reverse(name)), stranger.post(reverse(name), {"code": second.code(self.secret)})):
                self.assertEqual((reply.status_code, reply["Location"]), (302, self.login))
        self.assertNotIn(SESSION_KEY, stranger.session)
        plain = self._password(Client(), username="hazelmere")
        self.assertEqual((plain.status_code, plain["Location"]), (302, reverse("shell")))

    def test_recovery_code_and_no_code_page(self):
        """A recovery code signs in once, says how many are left, and is refused the second time."""
        self._password(self.client)
        help_page = self.client.get(reverse("second-step-no-code"))
        self.assertContains(help_page, "I cannot get a code")
        self.assertContains(help_page, "support@openintevia.org")
        refused = self.client.post(self.recovery_url, {"code": "AAAA-BBBB-CCCC-DDDD"})
        self.assertContains(refused, sign_in.WORDS["invalid_recovery"], status_code=400)
        self._signed_out(self.client)
        done = self.client.post(self.recovery_url, {"code": self.values[0]})
        self.assertEqual((done.status_code, done["Location"]), (302, reverse("shell")))
        self.assertContains(self.client.get(reverse("shell")), "You signed in with a recovery code. 9 codes are left.")
        self.assertEqual(SecondStepRecoveryCode.objects.count(), 9)
        other = Client()
        self._password(other)
        spent = other.post(self.recovery_url, {"code": self.values[0]})
        self.assertContains(spent, sign_in.WORDS["invalid_recovery"], status_code=400)
        self._signed_out(other)

    def test_a_session_that_did_not_pass_is_ended(self):
        """Turning it on ends the sessions that were open. So does a session whose tag is not the current one."""
        client = Client()
        self._password(client, username="hazelmere")
        self.assertEqual(client.get(self.you).status_code, 200)
        _, _, tag = second.turn_on(self, self.plain, PASSWORD)
        reply = client.get(self.you)
        self.assertEqual((reply.status_code, reply["Location"]), (302, self.login))
        self.assertNotIn(SESSION_KEY, client.session)
        self._password(self.client)
        self.client.post(self.code_url, {"code": second.code(self.secret)})
        self.assertEqual(self.client.get(self.you).status_code, 200)
        second.pass_session(self.client, tag)
        reply = self.client.get(self.you)
        self.assertEqual((reply.status_code, reply["Location"]), (302, self.login))

    def test_five_wrong_codes_ask_for_the_password_and_ten_pause(self):
        """Five misses end that sign-in. Ten pause the account, for the right password too, and say so."""
        for expected in (sign_in.AGAIN, sign_in.PAUSED):
            self._password(self.client)
            for attempt in range(5):
                reply = self.client.post(self.code_url, {"code": "12345"})
                self.assertEqual(reply.status_code, 400 if attempt < 4 else 302)
            self.assertEqual(reply["Location"], self.login)
            self.assertContains(self.client.get(self.login), expected)
            self._signed_out(self.client)
        paused = self._password(self.client)
        self.assertContains(paused, sign_in.PAUSED)
        self.assertNotIn(sign_in.PENDING, self.client.session)
        self.assertIsNotNone(SecondStep.objects.get(identity=self.person).blocked_until)

    def test_too_many_tries_at_the_code_step_answer_429(self):
        """Eight right passwords in 15 minutes for one two-factor account reach the code page; the ninth is refused with 429."""
        for _ in range(8):
            reply = self._password(Client())
            self.assertEqual((reply.status_code, reply["Location"]), (302, self.code_url))
        refused = self._password(self.client)
        self.assertContains(refused, sign_in.SLOW_DOWN, status_code=429)
        self.assertNotIn(sign_in.PENDING, self.client.session)
        self._signed_out(self.client)

    def test_wrong_passwords_are_limited_and_right_ones_never_count(self):
        """Eight failed sign-ins for one username from one place hold that pair off; thirty from one place hold everyone there."""
        for _ in range(3):
            reply = self._password(Client(), username="hazelmere")
            self.assertEqual((reply.status_code, reply["Location"]), (302, reverse("shell")))
        for _ in range(8):
            reply = self._password(self.client, username="hazelmere", password="not-the-password")
            self.assertContains(reply, SIGNIN_UNAVAILABLE)
        for password in ("not-the-password", PASSWORD):
            held = self._password(self.client, username=" HazelMere ", password=password)
            self.assertContains(held, TOO_MANY_WRONG_PASSWORDS, status_code=429)
        self._signed_out(self.client)
        other = self._password(Client())
        self.assertEqual((other.status_code, other["Location"]), (302, self.code_url))
        elsewhere = self._password(Client(REMOTE_ADDR="198.51.100.7"), username="hazelmere")
        self.assertEqual((elsewhere.status_code, elsewhere["Location"]), (302, reverse("shell")))
        advance(timedelta(minutes=15))
        again = self._password(Client(), username="hazelmere")
        self.assertEqual((again.status_code, again["Location"]), (302, reverse("shell")))
        # A shared address: thirty failed sign-ins there, for many usernames, hold everyone at that address,
        # the owner with the right password included. From another address the owner signs in.
        shared = "203.0.113.9"
        for number in range(30):
            reply = self._password(Client(REMOTE_ADDR=shared), username=f"nobody-{number}", password="not-the-password")
            self.assertContains(reply, SIGNIN_UNAVAILABLE)
        owner = self._password(Client(REMOTE_ADDR=shared), username="hazelmere")
        self.assertContains(owner, TOO_MANY_WRONG_PASSWORDS, status_code=429)
        self.assertContains(owner, "Too many failed sign-ins from here.", status_code=429)
        free = self._password(Client(REMOTE_ADDR="198.51.100.7"), username="hazelmere")
        self.assertEqual((free.status_code, free["Location"]), (302, reverse("shell")))
