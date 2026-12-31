"""Changing an existing inbox. Mail is read from Django's own in-memory backend."""

import time
from datetime import timedelta
from secrets import token_urlsafe

from django.core import mail as django_mail
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from core.accounts.address import confirmed_record
from email_foundation import address_change, recovery
from email_foundation.contracts import MailRefused
from email_foundation.models import AddressRecord
from email_foundation.service import LINK_SUBJECT, database_now
from tests import second_step_support as second
from tests.s015_0021_support import register_test_learner


@override_settings(
    INTEVIA_ACCOUNT_PAGES_ENABLED=True, INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class AddressChangeTests(TransactionTestCase):
    old = "rowan@example.invalid"
    new = "meadow@example.invalid"

    def setUp(self):
        self.password = token_urlsafe(24)
        self.person = register_test_learner(username="rowan", display_name="Rowan Hill", password=self.password)
        self.record = AddressRecord.objects.create(identity=self.person, verified_address=self.old,
                                                   verified_at=database_now())
        self.assertEqual(self.client.post(reverse("login"), {
            "username": "rowan", "password": self.password,
        }).status_code, 302)

    def ask(self, **changes):
        data = {"email": self.new, "password": self.password, "challenge": ""} | changes
        return self.client.post(reverse("account-correct"), data)

    def waiting(self):
        self.assertRedirects(self.ask(), reverse("f0-you"), fetch_redirect_response=False)
        self.record.refresh_from_db()
        row = self.mails(LINK_SUBJECT)[-1]
        self.assertEqual(row.to, [self.new])
        self.assertIn(str(self.record.challenge_id), row.body)
        link = next(line for line in row.body.splitlines() if line.startswith("https://"))
        challenge, proof = link.split("#")[1].split(".")
        return {"challenge": challenge, "proof": proof}

    def mails(self, subject):
        return [message for message in django_mail.outbox if message.subject == subject]

    def reset(self):
        Client().post(reverse("account-forgotten"), {"username": "rowan"})
        # The recovery email is sent off the page's thread.
        deadline = time.monotonic() + 20
        while not self.mails(recovery.SUBJECT):
            self.assertLess(time.monotonic(), deadline, "The recovery email was not sent.")
            time.sleep(0.05)
        mail, = self.mails(recovery.SUBJECT)
        self.assertEqual(mail.to, [self.old])
        holder, token = next(line for line in mail.body.splitlines() if line.startswith("https://")).split("#")[1].split(".")
        return {"holder": holder, "proof": token}

    def test_a_confirmed_change_cancels_a_waiting_two_factor_reset(self):
        """A reset waits on a warning to the old inbox; the new inbox gets its own warning and its own 24 hours."""
        from core.accounts.second_step import notices, service
        from core.models import SecondStep

        def asked(address):
            return sum(1 for message in self.mails(address_change.NOTICES[address_change.TWO_FACTOR_RESET_ASKED][0])
                       if message.to == [address])

        def waiting_since():
            return SecondStep.objects.get(identity=self.person).reset_requested_at

        _, _, tag = second.turn_on(self, self.person, self.password)
        second.pass_session(self.client, tag)
        self.assertTrue(service.request_reset(self.person, notice=notices.reset_asked))
        link = self.waiting()
        # Asking for the change cancels nothing: the old inbox is still the confirmed one.
        self.assertIsNotNone(waiting_since())
        self.assertRedirects(self.client.post(reverse("account-confirm"), link), reverse("f0-you"),
                             fetch_redirect_response=False)
        self.assertIsNone(waiting_since())
        self.assertEqual(service.complete_reset(self.person, notice=notices.reset_done).reason, "reset_not_requested")
        self.assertTrue(service.request_reset(self.person, notice=notices.reset_asked))
        self.assertEqual((asked(self.old), asked(self.new)), (1, 1))
        self.assertEqual(service.complete_reset(self.person, notice=notices.reset_done).reason, "reset_waiting")

    def test_only_confirmation_moves_the_inbox(self):
        """The old inbox remains authoritative through a pending change. Confirmation moves it once."""
        self.assertContains(self.client.get(reverse("f0-you")), self.old)
        self.assertContains(self.client.get(reverse("account-correct")), "Current password")
        self.assertEqual(self.ask(password=token_urlsafe(16)).status_code, 400)
        self.assertEqual(self.ask(email=self.old).status_code, 400)
        self.assertEqual(django_mail.outbox, [])
        link = self.waiting()
        self.assertEqual(confirmed_record(self.person).verified_address, self.old)
        self.assertNotContains(self.client.get(reverse("shell")), 'href="/join/check/"')
        self.assertContains(self.client.get(reverse("f0-you")), self.new)
        self.reset()
        self.client.get(reverse("account-confirm"))
        self.assertEqual(confirmed_record(self.person).verified_address, self.old)
        self.assertRedirects(self.client.post(reverse("account-confirm"), link), reverse("f0-you"))
        self.assertEqual(self.client.post(reverse("account-confirm"), link).status_code, 400)
        self.assertEqual(confirmed_record(self.person).verified_address, self.new)
        for name in (address_change.ASKED, address_change.DONE):
            notice, = self.mails(address_change.NOTICES[name][0])
            self.assertEqual(notice.to, [self.old])
            self.assertNotIn(self.new, notice.subject + notice.body)

    def test_expiry_and_cleanup_preserve_the_old_inbox(self):
        """An expired change cannot be confirmed, and You explains the expiry."""
        link = self.waiting()
        AddressRecord.objects.filter(pk=self.record.pk).update(expires_at=database_now() - timedelta(seconds=1))
        self.assertEqual(self.client.post(reverse("account-confirm"), link).status_code, 400)
        page = self.client.get(reverse("f0-you"))
        self.assertContains(page, "Your email address has not changed.")
        self.assertContains(page, self.old)
        self.assertNotContains(page, self.new)
        self.assertEqual(confirmed_record(self.person).verified_address, self.old)
        self.assertEqual(self.mails(address_change.NOTICES[address_change.DONE][0]), [])

    def cancelled(self, link):
        self.record.refresh_from_db()
        self.assertEqual(self.record.verified_address, self.old)
        self.assertFalse(self.record.challenge_id or self.record.pending_address or self.record.challenge_digest)
        with self.assertRaises(MailRefused):
            from email_foundation.service import verify_address
            verify_address(credential=self.person.credential, challenge_id=link["challenge"], token=link["proof"])
        self.assertEqual(self.mails(address_change.NOTICES[address_change.DONE][0]), [])

    def test_password_change_cancels(self):
        """The ordinary password writer invalidates the waiting change: its link no longer confirms."""
        link = self.waiting()
        value = token_urlsafe(24)
        result = self.client.post(reverse("account-change"), {
            "current": self.password, "new_password": value, "repeat": value,
        }, follow=True)
        self.assertEqual(result.redirect_chain, [(reverse("f0-you"), 302)])
        self.assertContains(result, "Password changed.")
        self.cancelled(link)

    def test_recovery_cancels(self):
        """Recovery through the old address stops a change even when the confirmation was delivered."""
        link = self.waiting()
        reset = self.reset()
        value = token_urlsafe(24)
        result = Client().post(reverse("account-reset"), reset | {"new_password": value, "repeat": value})
        self.assertContains(result, "Password changed.")
        self.cancelled(link)
