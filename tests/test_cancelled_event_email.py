from datetime import timedelta
from socketserver import StreamRequestHandler, TCPServer
from threading import Barrier, Event, Thread
from uuid import uuid4
from unittest.mock import patch

from django.core import mail as outbox
from django.db import connections
from src.intevia.services import circle_commands as commands
from tests.test_uc1_office_page import signed_in
from tests import discussion_support, test_law_acts as fixtures
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import cancelled_event_email as sending, models as m
from email_foundation import mail
from email_foundation.models import AddressRecord
from src.intevia.services.clock import database_now
from tests.test_circle_events import Events


@override_settings(INTEVIA_WAITING_EMAIL=False, INTEVIA_EMAIL_BASE_URL="https://example.invalid",
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class CancellationTests(TransactionTestCase):
    setUp = Events.setUp
    create = Events.create
    answer = Events.answer
    edit = Events.edit
    told = Events.told
    def confirm(self, person):
        AddressRecord.objects.create(identity=person, verified_address=f"reader-{person.pk}@example.invalid",
                                     verified_at=database_now())

    def test_cancellation_queues_once_and_sends_independently_of_waiting_work(self):
        """A confirmed yes receives one letter after commit, with their own clock and without the reason."""
        self.confirm(self.member)
        self.confirm(self.planner)
        self.answer("yes")
        m.PersonHours.objects.create(identity=self.member, zone="America/New_York")
        self.lead.post(self.link, dict(key=self.lead.get(self.link).context["key"], answer="yes"))
        self.assertEqual(self.edit("cancel", reason="Private reason").status_code, 302)
        self.assertEqual(list(sending.Job.objects.values_list("person_id", flat=True)), [self.member.pk])
        self.assertEqual(len(outbox.outbox), 0)
        # A fresh database connection sees committed pending work after a worker restart.
        connections.close_all()
        with patch.object(sending, "allowed", return_value=True), patch.object(sending, "PACE", 0):
            self.assertEqual(sending.send_round(Event()), 1)
            self.assertEqual(sending.send_round(Event()), 0)
        letter, = outbox.outbox
        self.assertIn("America/New York", letter.body)
        self.assertNotIn("Private reason", letter.body)
        self.assertIn(self.link, letter.body)

    def test_no_confirmed_address_is_not_queued(self):
        """An unconfirmed yes has Home only, even with cancellation mail enabled."""
        self.answer("yes")
        self.assertEqual(self.edit("cancel", reason="Flooding").status_code, 302)
        self.assertFalse(sending.Job.objects.exists())
        self.assertEqual(self.told(), [self.member.pk])

    def test_series_queues_one_letter_for_the_same_person(self):
        """Cancelling three accepted dates makes only one email for the member."""
        self.confirm(self.member)
        self.data.update(every="week", times=3, ends="times")
        self.link = self.create()
        self.item = m.CircleEvent.objects.filter(series__isnull=False, number=1).get()
        key = self.reader.get(self.link).context["key"]
        self.assertEqual(self.reader.post(self.link, {"key": key, "answer": "yes", "span": "remaining"}).status_code, 302)
        self.assertEqual(self.edit("cancel", reason="Flooding", span="remaining").status_code, 302)
        self.assertEqual(sending.Job.objects.filter(person=self.member, remaining=True).count(), 1)
        self.assertEqual(m.CircleEventChange.objects.filter(event__series=self.item.series, kind="cancelled").count(), 3)

    def test_off_leaves_home_notice_only(self):
        """With mail off a confirmed yes receives Home without a queued email."""
        self.confirm(self.member)
        self.answer("yes")
        with override_settings(EMAIL_BACKEND=mail.DUMMY):
            self.assertEqual(self.edit("cancel", reason="Flooding").status_code, 302)
        self.assertFalse(sending.Job.objects.exists())
        self.assertEqual(self.told(), [self.member.pk])

    def test_uncertain_reservation_is_not_sent_twice(self):
        """A process stopping after reservation cannot make another process hand the letter over."""
        self.confirm(self.member)
        self.answer("yes")
        self.assertEqual(self.edit("cancel", reason="Flooding").status_code, 302)
        job = sending.Job.objects.get()
        self.assertIsNotNone(sending.reserve(job.pk, database_now()))
        connections.close_all()
        with patch.object(sending, "allowed", return_value=True):
            self.assertEqual(sending.send_round(Event()), 0)
        self.assertEqual(sending.Job.objects.get().outcome, mail.UNCERTAIN)

    def test_stop_page_does_not_stop_until_pressed(self):
        """Opening the cancellation stop link changes nothing; its press stops only cancellation mail."""
        self.confirm(self.member)
        self.answer("yes")
        self.edit("cancel", reason="Flooding")
        job = sending.Job.objects.get()
        sending.reserve(job.pk, database_now())
        row = sending.Choice.objects.get(person=self.member)
        path = reverse("cancelled_event_email_unsubscribe", args=[sending.code(row)])
        self.assertEqual(self.reader.get(path).status_code, 200)
        row.refresh_from_db()
        self.assertTrue(row.enabled)
        self.assertEqual(self.reader.post(path).status_code, 200)
        row.refresh_from_db()
        self.assertFalse(row.enabled)
        self.assertFalse(m.WaitingEmail.objects.filter(person=self.member).exists())

    def test_cancel_page_counts_and_reads_back_the_home_and_email_channels(self):
        """Before cancellation the member count is visible; afterwards the page describes Home and queued mail."""
        self.confirm(self.member)
        self.answer("yes")
        path = reverse("circle_event_cancel", args=[*self.args, self.item.event_uuid])
        self.assertContains(self.lead.get(path), "This event: 1 member.")
        self.assertEqual(self.edit("cancel", reason="Flooding").status_code, 302)
        page = self.reader.get(self.link)
        self.assertContains(page, "were told on Home")
        self.assertContains(page, "INTEVIA also emails those it can, unless they have stopped these emails.")
        with override_settings(EMAIL_BACKEND=mail.DUMMY):
            page = self.reader.get(self.link)
            self.assertContains(page, "were told on Home.")
            self.assertNotContains(page, "INTEVIA also emails")
            self.assertNotContains(page, "guests on their invitation")

    def test_cancellation_words_keep_guest_invitations_when_email_is_off(self):
        from tests.test_event_guests import Guests
        path = reverse("circle_event_cancel", args=[*self.args, self.item.event_uuid])
        page = self.lead.get(path)
        self.assertContains(page, "This event: 0 members.")
        self.assertNotContains(page, "guest invitation")
        Guests.invite(self)
        self.answer("yes")
        page = self.lead.get(path)
        self.assertContains(page, "This event: 1 member and 1 guest invitation.")
        self.assertContains(page, "Members are told on Home, and guests on their invitation.")
        Guests.invite(self)
        with override_settings(EMAIL_BACKEND=mail.DUMMY):
            page = self.lead.get(path)
            self.assertContains(page, "This event: 1 member and 2 guest invitations.")
            self.assertNotContains(page, "INTEVIA also emails")
            self.assertEqual(self.edit("cancel", reason="Flooding").status_code, 302)
            page = self.reader.get(self.link)
            self.assertContains(page, "Members who said yes were told on Home, and guests on their invitation.")
            self.assertNotContains(page, "INTEVIA also emails")

    def test_your_emails_choice_does_not_change_waiting_work(self):
        """The signed-in stop and restart affect only cancellation emails and invalidate the former stop link."""
        self.confirm(self.member)
        path = reverse("waiting_email")
        self.assertContains(self.reader.get(path), "Stop cancelled event emails")
        self.assertRedirects(self.reader.post(path, {"cancellation_choice": "no"}), path)
        stopped = sending.Choice.objects.get(person=self.member)
        self.assertFalse(stopped.enabled)
        self.assertContains(self.reader.get(path), "Start cancelled event emails")
        self.assertRedirects(self.reader.post(path, {"cancellation_choice": "yes"}), path)
        self.assertTrue(sending.Choice.objects.get(person=self.member).enabled)
        self.assertNotEqual(sending.Choice.objects.get(person=self.member).digest, stopped.digest)
        self.assertFalse(m.WaitingEmail.objects.filter(person=self.member).exists())

    def pending(self):
        self.confirm(self.member)
        self.answer("yes")
        self.assertEqual(self.edit("cancel", reason="Flooding").status_code, 302)
        return sending.Job.objects.get()

    def test_no_or_no_reply(self):
        self.confirm(self.member)
        quiet = fixtures.add_member(self.lo)
        membership = m.OrganismMembership.objects.get(identity=quiet, living_organism=self.lo)
        request = commands.request_place(**self.kw, credential=quiet.credential,
                                         membership_uuid=membership.membership_uuid, request_uuid=uuid4(),
                                         join_message=discussion_support.REASON, consent="Join the survey")
        commands.admit(**self.kw, credential=self.planner.credential, request_uuid=request.request_uuid)
        self.confirm(quiet)
        self.answer("no")
        self.assertEqual(self.edit("cancel", reason="Flooding").status_code, 302)
        self.assertFalse(sending.Job.objects.exists())
        self.assertEqual(self.told(), [])

    def test_member_leaves_before_send(self):
        job = self.pending()
        commands.leave(**self.kw, credential=self.member.credential, participation_uuid=self.place.participation_uuid,
                       request_uuid=uuid4(), confirmed=True)
        self.assertIsNone(sending.reserve(job.pk, database_now()))
        job.refresh_from_db()
        self.assertEqual(job.outcome, "skipped")

    def test_two_cancellations_at_once(self):
        self.confirm(self.member)
        self.answer("yes")
        path = reverse("circle_event_cancel", args=[*self.args, self.item.event_uuid])
        clients = [self.lead, signed_in(self.planner)]
        keys = [c.get(path).context["form"]["key"].value() for c in clients]
        barrier, results = Barrier(2), []

        def press(client, key):
            try:
                barrier.wait(timeout=10)
                results.append(client.post(path, dict(key=key, reason="Flooding")).status_code)
            finally:
                connections.close_all()

        threads = [Thread(target=press, args=pair) for pair in zip(clients, keys)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(len(results), 2)
        self.assertEqual(results.count(302), 1)
        self.assertIn(next(code for code in results if code != 302), (404, 409))
        self.assertEqual(sending.Job.objects.count(), 1)
        self.assertEqual(self.told(), [self.member.pk])

    def test_stop_after_preparation(self):
        job = self.pending()
        ready = sending.reserve(job.pk, database_now())
        self.assertIsNotNone(ready)
        row = sending.Choice.objects.get(person=self.member)
        self.assertTrue(sending.stop(sending.code(row)))
        self.assertEqual(sending.hand_over(job.pk, *ready), "skipped")
        self.assertEqual(len(outbox.outbox), 0)

    def test_a_slow_mail_server_holds_none_of_the_persons_pages(self):
        """While the mail server takes its time with a letter, the person who gets it can still open a page."""
        job = self.pending()
        ready = sending.reserve(job.pk, database_now())
        seen = []

        def read():
            try:
                seen.append(self.reader.get(self.link).status_code)
            finally:
                connections.close_all()

        def slow(*args, **kwargs):
            reading = Thread(target=read)
            reading.start()
            reading.join(timeout=8)
            seen.append("letter taken")
            return mail.ACCEPTED

        with patch.object(mail, "hand_over", side_effect=slow):
            self.assertEqual(sending.hand_over(job.pk, *ready), mail.ACCEPTED)
        self.assertEqual(seen, [200, "letter taken"])

    @override_settings(INTEVIA_ACCOUNT_PAGES_ENABLED=True)
    def test_address_changes_after_preparation(self):
        from email_foundation.service import LINK_SUBJECT, request_verification

        job = self.pending()
        ready = sending.reserve(job.pk, database_now())
        self.assertIsNotNone(ready)
        old = sending.Choice.objects.get(person=self.member).digest
        request_verification(credential=self.member.credential, proposed_address="changed@example.invalid",
                             request_id=uuid4(), web=True)
        message = next(msg for msg in outbox.outbox if msg.subject == LINK_SUBJECT)
        link = next(line for line in message.body.splitlines() if line.startswith("https://"))
        challenge, proof = link.split("#")[1].split(".")
        self.assertEqual(self.reader.post(reverse("account-confirm"), {"challenge": challenge, "proof": proof}).status_code, 302)
        self.assertNotEqual(sending.Choice.objects.get(person=self.member).digest, old)
        self.assertEqual(AddressRecord.objects.get(identity=self.member).verified_address, "changed@example.invalid")
        self.assertEqual(sending.hand_over(job.pk, *ready), "skipped")
        self.assertFalse(any(msg.subject == "The event was cancelled" for msg in outbox.outbox))

    def test_definite_refusal_retries(self):
        job = self.pending()
        ready = sending.reserve(job.pk, database_now())
        self.assertIsNotNone(ready)
        class RefusingInbox(StreamRequestHandler):
            def handle(self):
                self.wfile.write(b"220 local test inbox\r\n")
                while line := self.rfile.readline():
                    command = line.split(maxsplit=1)[0].upper()
                    if command == b"RCPT":
                        answer = b"550 recipient refused\r\n"
                    elif command == b"QUIT":
                        self.wfile.write(b"221 closing\r\n")
                        break
                    elif command in (b"EHLO", b"HELO", b"MAIL", b"RSET"):
                        answer = b"250 OK\r\n"
                    else:
                        answer = b"503 no message accepted\r\n"
                    self.wfile.write(answer)

        with TCPServer(("127.0.0.1", 0), RefusingInbox) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with override_settings(EMAIL_BACKEND=mail.SMTP, EMAIL_HOST="127.0.0.1",
                                       EMAIL_PORT=server.server_address[1], EMAIL_HOST_USER="",
                                       EMAIL_HOST_PASSWORD="", EMAIL_USE_TLS=False, EMAIL_USE_SSL=False,
                                       EMAIL_TIMEOUT=5):
                    self.assertEqual(sending.hand_over(job.pk, *ready), "pending")
            finally:
                server.shutdown()
                thread.join(timeout=10)
        job.refresh_from_db()
        self.assertGreater(job.due, database_now())
        sending.Job.objects.filter(pk=job.pk).update(due=database_now())
        ready = sending.reserve(job.pk, database_now())
        self.assertEqual(sending.hand_over(job.pk, *ready), mail.ACCEPTED)
        self.assertEqual(len(outbox.outbox), 1)

    def test_expired_before_reservation(self):
        job = self.pending()
        now = database_now()
        with patch.object(sending.limits, "take", return_value=False):
            self.assertIsNone(sending.reserve(job.pk, now))
        job.refresh_from_db()
        self.assertEqual(job.outcome, "pending")
        self.assertGreater(job.due, now)
        late = self.item.starts_at + timedelta(seconds=1)
        self.assertIsNone(sending.reserve(job.pk, late))
        job.refresh_from_db()
        self.assertEqual(job.outcome, "skipped")
        self.assertEqual(self.told(), [self.member.pk])
        self.assertEqual(len(outbox.outbox), 0)

    def test_expired_after_reservation(self):
        job = self.pending()
        ready = sending.reserve(job.pk, database_now())
        self.assertIsNotNone(ready)
        m.CircleEvent.objects.filter(pk=self.item.pk).update(starts_at=database_now())
        self.assertEqual(sending.hand_over(job.pk, *ready), "skipped")
        self.assertEqual(len(outbox.outbox), 0)


del Events
