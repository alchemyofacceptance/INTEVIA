"""Django sends accounts' mail: one function, after the commit, with Django's own in-memory backend here."""

import re
import threading
import time
from datetime import timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

from django.core import mail as django_mail
from django.core.mail import EmailMessage
from django.db import transaction
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core.accounts.second_step import notices
from email_foundation import address_change, mail, recovery
from email_foundation.models import AddressRecord
from email_foundation.service import LINK_SUBJECT, database_now, request_verification, verify_address
from intevia import fly_process
from tests.s015_0021_support import register_test_learner


class WebsiteAloneTests(SimpleTestCase):
    def test_the_website_is_started_and_no_second_program(self):
        """Over more than two hours of the supervisor's clock one program is started, the website, and nothing else."""
        now = 0
        started = []
        web = Mock()
        web.poll.return_value = None
        stopping = None

        def signal_handler(signum, handler):
            nonlocal stopping
            stopping = handler

        def start(command, **options):
            started.append(command[-1])
            return web

        def tick(_):
            nonlocal now
            now += 1800
            if now == 9000:
                stopping(None, None)

        with patch.object(fly_process.signal, "signal", side_effect=signal_handler), patch.object(
            fly_process.subprocess, "Popen", side_effect=start,
        ), patch.object(fly_process, "time") as clock:
            clock.sleep.side_effect = tick
            fly_process.supervise()
        self.assertEqual(started, ["web"])
        web.terminate.assert_called_once_with()


@override_settings(
    INTEVIA_ACCOUNT_PAGES_ENABLED=True,
    INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class PlainMailTests(TransactionTestCase):
    def sent(self, count):
        """Wait for the email. With a mail server it leaves on its own thread; the test backend answers at once."""
        deadline = time.monotonic() + 20
        while len(django_mail.outbox) < count:
            self.assertLess(time.monotonic(), deadline, "The email was not sent.")
            time.sleep(0.05)
        self.assertEqual(len(django_mail.outbox), count)
        return django_mail.outbox[-1]

    def test_recovery_answers_alike_and_sends_one_link_by_django(self):
        """A real name and an unreal one get the same page. The real one gets one email, sent off the page's thread."""
        person = register_test_learner(username="reader")
        AddressRecord.objects.create(identity=person, verified_address="reader@example.invalid",
                                     verified_at=database_now())
        unreal = Client().post(reverse("account-forgotten"), {"username": "nobody"})
        self.assertEqual(django_mail.outbox, [])
        real = Client().post(reverse("account-forgotten"), {"username": "reader"})
        self.assertEqual((real.status_code, real.content), (unreal.status_code, unreal.content))
        message = self.sent(1)
        self.assertEqual((message.to, message.subject), (["reader@example.invalid"], recovery.SUBJECT))
        link = next(line for line in message.body.splitlines() if line.startswith("https://"))
        proof = link.split(reverse("account-reset") + "#" + str(person.identity_id) + ".")[1]
        chosen = Client().post(reverse("account-reset"), {
            "holder": str(person.identity_id), "proof": proof, "new_password": "a-New-pass-phrase-71",
            "repeat": "a-New-pass-phrase-71"})
        self.assertEqual(chosen.status_code, 200)
        # The link is spent by its one use.
        again = Client().post(reverse("account-reset"), {
            "holder": str(person.identity_id), "proof": proof, "new_password": "another-Pass-phrase-72",
            "repeat": "another-Pass-phrase-72"})
        self.assertEqual(again.status_code, 400)

    def test_nothing_is_sent_before_the_commit_and_a_failure_is_one_line(self):
        """An act that is undone sends nothing. A send that fails logs its kind, never the address or the text."""
        with self.assertRaises(RuntimeError), transaction.atomic():
            mail.send("undone@example.invalid", "Subject", "Text")
            raise RuntimeError("the act is undone")
        self.assertEqual(django_mail.outbox, [])
        with transaction.atomic():
            mail.send("kept@example.invalid", "Subject", "Text")
            self.assertEqual(django_mail.outbox, [])
        self.assertEqual(self.sent(1).to, ["kept@example.invalid"])
        with patch.object(EmailMessage, "send", side_effect=OSError("secret-text to kept@example.invalid")), \
                self.assertLogs("intevia.account_mail", "ERROR") as heard:
            mail.send("kept@example.invalid", "Subject", "Text")
        self.assertEqual(heard.output, ["ERROR:intevia.account_mail:An email was not sent (OSError)."])
        self.assertFalse(mail.delivers(), "The in-memory backend is no proof that anybody was told.")

    def test_with_a_mail_server_every_email_leaves_on_its_own_thread(self):
        """Where Django hands mail to a mail server, the page's thread sends nothing, and a reset notice reports truly."""
        seen, done = [], threading.Event()

        def record(message):
            seen.append(threading.current_thread().name)
            done.set()
            return 1

        with override_settings(EMAIL_BACKEND=mail.SMTP), patch.object(EmailMessage, "send", record):
            with transaction.atomic():
                mail.send("kept@example.invalid", "Subject", "Text")
            self.assertTrue(done.wait(20), "The email was not sent.")
            self.assertEqual(seen, ["account-mail"], "The email must leave on the ordinary thread, not the page's.")
            person = register_test_learner(username="holder")
            self.assertFalse(notices.send_reset(address_change.TWO_FACTOR_RESET_ASKED, person),
                             "With no confirmed address nobody was told.")
            AddressRecord.objects.create(identity=person, verified_address="holder@example.invalid",
                                         verified_at=database_now())
            self.assertTrue(notices.send_reset(address_change.TWO_FACTOR_RESET_ASKED, person))
            with patch.object(EmailMessage, "send", side_effect=OSError), self.assertLogs("intevia.account_mail", "ERROR"):
                self.assertFalse(notices.send_reset(address_change.TWO_FACTOR_RESET_ASKED, person),
                                 "A failed send must be reported as not told.")

    def test_with_email_off_the_recovery_page_says_so_to_everyone_alike(self):
        """With email switched off, a real name and an unreal one get one sentence, and nothing is sent or promised."""
        person = register_test_learner(username="reader")
        AddressRecord.objects.create(identity=person, verified_address="reader@example.invalid",
                                     verified_at=database_now())
        with override_settings(EMAIL_BACKEND=mail.DUMMY):
            unreal = Client().post(reverse("account-forgotten"), {"username": "nobody"})
            real = Client().post(reverse("account-forgotten"), {"username": "reader"})
        token = rb'name="csrfmiddlewaretoken" value="[^"]+"'
        self.assertEqual((real.status_code, re.sub(token, b"", real.content)),
                         (unreal.status_code, re.sub(token, b"", unreal.content)))
        self.assertContains(real, "Email is switched off at the moment, so no link was sent.", status_code=503)
        self.assertNotContains(real, "we have sent a link", status_code=503)
        self.assertEqual(django_mail.outbox, [])

    def test_confirmation_change_and_two_factor_notices_go_through_django(self):
        """The confirmation link, both notices of a changed address and a two-factor notice, with their words as they were."""
        person = register_test_learner(username="holder")

        def link():
            request_verification(credential=person.credential, proposed_address=self.address,
                                 request_id=uuid4(), web=True)
            message = django_mail.outbox[-1]
            self.assertEqual((message.to, message.subject), ([self.address], LINK_SUBJECT))
            challenge, proof = re.search(r"/join/confirm/#([0-9a-f-]{36})\.(\S+)", message.body).groups()
            return challenge, proof

        self.address = "first@example.invalid"
        challenge, proof = link()
        verify_address(credential=person.credential, challenge_id=challenge, token=proof)
        self.assertEqual(len(django_mail.outbox), 1, "A first confirmation tells no earlier address.")
        with patch("email_foundation.service.database_now", return_value=database_now() + timedelta(minutes=2)):
            self.address = "second@example.invalid"
            challenge, proof = link()
        asked = django_mail.outbox[-2]
        subject, body = address_change.NOTICES[address_change.ASKED]
        self.assertEqual((asked.to, asked.subject, asked.body),
                         (["first@example.invalid"], subject, body + "\n\n" + mail.banner.COMPANY_FOOT))
        verify_address(credential=person.credential, challenge_id=challenge, token=proof)
        done = django_mail.outbox[-1]
        subject, body = address_change.NOTICES[address_change.DONE]
        self.assertEqual((done.to, done.subject, done.body),
                         (["first@example.invalid"], subject, body + "\n\n" + mail.banner.COMPANY_FOOT))
        self.assertEqual(AddressRecord.objects.get(identity=person).verified_address, "second@example.invalid")
        with transaction.atomic():
            notices.turned_on(person, database_now())
        told = django_mail.outbox[-1]
        subject, body = address_change.NOTICES[address_change.TWO_FACTOR_ON]
        self.assertEqual((told.to, told.subject, told.body),
                         (["second@example.invalid"], subject, body + "\n\n" + mail.banner.COMPANY_FOOT))
        self.assertEqual(len(django_mail.outbox), 5)
