"""The email when work waits (direction 738): the choice, the stop, what is counted and when it is sent."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from smtplib import SMTPServerDisconnected
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.core import mail as outbox
from django.db import connection, transaction
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from core import service_projects, waiting_email, waiting_email_sending as sending
from core.models import WaitingEmail, WaitingEmailSent, WaitingEmailTold
from email_foundation import mail
from intevia.test_postgresql_backend.clock import advance
from src.intevia.services import cq
from src.intevia.services.clock import database_now
from email_foundation.models import AddressRecord
from tests import test_account_address_change as accounts
from tests.test_organisation_people import PeopleFixture
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_ballot_reads import open_board_vote

ON = override_settings(INTEVIA_WAITING_EMAIL=True, INTEVIA_PRIVACY_NOTICE_URL="https://www.example.invalid/privacy")


@override_settings(INTEVIA_ACCOUNT_PAGES_ENABLED=True, INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid",
                   PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ChoiceTests(TransactionTestCase):
    old, new = accounts.AddressChangeTests.old, accounts.AddressChangeTests.new
    setUp = accounts.AddressChangeTests.setUp
    ask = accounts.AddressChangeTests.ask
    waiting = accounts.AddressChangeTests.waiting
    mails = accounts.AddressChangeTests.mails
    page = "/you/emails/"

    def choose(self, often):
        self.assertRedirects(self.client.post(self.page, {"often": often}), reverse("f0-you"))
        return WaitingEmail.objects.get(person=self.person)

    def test_the_choice_is_theirs_and_stands_on_their_records(self):
        """Never stands until a person chooses, their choice is kept and shown, and nothing is offered while the switch is off."""
        with override_settings(INTEVIA_WAITING_EMAIL=False):
            page = self.client.get(self.page)
            self.assertContains(page, "When an event is cancelled")
            self.assertNotContains(page, "How often shall we write?")
        with override_settings(INTEVIA_WAITING_EMAIL=True, EMAIL_BACKEND=mail.DUMMY):
            self.assertEqual(self.client.get(self.page).status_code, 404)
            self.assertNotContains(self.client.get(reverse("f0-you")), self.page)
        with ON:
            self.assertContains(self.client.get(reverse("f0-you")), self.page)
            self.assertContains(self.client.get(self.page), 'value="never" aria-describedby="often-never-help" checked')
            self.assertEqual(self.client.post(self.page, {"often": "hourly"}).status_code, 400)
            self.assertFalse(WaitingEmail.objects.exists())
            self.assertEqual(self.choose("day").often, "day")
            self.assertContains(self.client.get(reverse("f0-history")), "INTEVIA writes: Once a day.")

    def test_one_press_stops_without_signing_in(self):
        """Opening either address changes nothing, one press stops, and only the signed-in person starts again with a new code."""
        with ON:
            first = self.choose("week")
            code, stranger = waiting_email.code(first), Client(enforce_csrf_checks=True)
            page, one_click = reverse("waiting_email_stop"), reverse("waiting_email_unsubscribe", args=[waiting_email.code(first)])
            for address in (page, one_click):
                self.assertContains(stranger.get(address), "Stop these emails?")
            self.assertEqual(self.choose("day").digest, first.digest)
            self.assertContains(stranger.post(page, {"code": "0" * 64}), "Nothing was changed.")
            self.assertEqual(WaitingEmail.objects.get().often, "day")
            for _ in range(2):
                stopped = stranger.post(one_click, {"List-Unsubscribe": "One-Click"})
                self.assertContains(stopped, "These emails have stopped")
                self.assertNotContains(stopped, "rowan")
            self.assertEqual(WaitingEmail.objects.get().often, "never")
            again = self.choose("soon")
            self.assertContains(stranger.post(page, {"code": code}), "This link no longer works")
            # The switch can be off, and a stop still works.
            with override_settings(INTEVIA_WAITING_EMAIL=False):
                pasted = "https://www.example.invalid" + page + "#" + waiting_email.code(again)
                self.assertContains(stranger.post(page, {"code": pasted}), "These emails have stopped")

    def test_the_old_inbox_loses_its_stop(self):
        """A confirmed change of address keeps the choice and ends the code that the old inbox holds."""
        with ON:
            code = waiting_email.code(self.choose("day"))
            self.assertRedirects(self.client.post(reverse("account-confirm"), self.waiting()), reverse("f0-you"))
            self.assertFalse(waiting_email.stop(code))
            self.assertEqual(WaitingEmail.objects.get().often, "day")



@ON
@override_settings(INTEVIA_EMAIL_BASE_URL="https://www.example.invalid")
@patch.dict("os.environ", INTEVIA_MODE="live")
@patch.object(sending, "PACE", 0)
class SendingTests(PeopleFixture, TransactionTestCase):
    def setUp(self):
        self.enterContext(patch("intevia.fly_health.cleared", return_value=True))

    def choose(self, person, often):
        AddressRecord.objects.get_or_create(identity=person, defaults={
            "verified_address": f"reader-{person.pk}@example.invalid", "verified_at": database_now()})
        with transaction.atomic():
            waiting_email.choose(person, often, database_now())

    def round(self, sent, after=None):
        """One round after this much time hands over this many emails."""
        if after:
            advance(after)
        outbox.outbox.clear()
        self.assertEqual(sending.send_round(Event()), sent)
        self.assertEqual(len(outbox.outbox), sent)

    def give(self, name):
        return service_projects.start_plain(self.place, self.founder, key=uuid4(), name=name, description="", leader=self.me,
                                            due_at=None, activities=["Visit"])

    def work(self):
        self.begin()
        self.me = self.newcomer("Priya Nair")
        self.join(self.me)
        self.place = self.circle(self.me, "Meadow")
        self.give("Mend the footbridge")

    def test_a_vote_is_counted_as_home_counts_it(self):
        """The email holds numbers and no name, title or person, and a vote answered in the gathering time sends nothing."""
        case = open_board_vote()
        first, second, _ = case.people
        for person in (first, second):
            self.choose(person, "soon")
        self.round(0)
        name = sending.home_discussions.cards(first.credential)["waiting"][0]["items"][0]["organisation"]
        ballot = cq.board_topic_vote(**case.scope | {"credential": second.credential})["ballot"]["ballot_uuid"]
        cq.answer(**case.scope | {"credential": second.credential}, ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())
        self.round(1, sending.GATHER)
        letter, = outbox.outbox
        self.assertEqual(letter.to, [f"reader-{first.pk}@example.invalid"])
        html = letter.alternatives[0][0]
        for part in (letter.body, html):
            self.assertIn("One vote or piece of work waits for you on Home.", part)
            self.assertIn("1 vote is open to you.", part)
            for private in ("payment", str(case.thread), str(case.scope["organism_uuid"]), name):
                self.assertNotIn(private, part)
        self.assertEqual(html.count('class="button"'), 1)
        one_click = re.search(r"<https://www\.example\.invalid(.+)>", letter.extra_headers["List-Unsubscribe"])[1]
        self.assertEqual(letter.extra_headers["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
        self.assertContains(Client(enforce_csrf_checks=True).post(one_click, {"List-Unsubscribe": "One-Click"}), "These emails have stopped")

    def test_a_new_weekly_choice_while_queued_waits_until_monday(self):
        """An old batch cannot bring a newly chosen weekly message forward."""
        self.work()
        self.choose(self.me, "soon")
        original = sending._claim

        def changed(now):
            ids = original(now)
            if ids:
                self.choose(self.me, "week")
            return ids

        with patch.object(sending, "_claim", side_effect=changed):
            self.round(0)
        row = WaitingEmail.objects.get()
        self.assertEqual(row.look, waiting_email.next_look("week", row.chosen, row.zone))
        self.assertFalse(WaitingEmailTold.objects.exists())

    def test_stop_after_reservation_before_handover(self):
        """A stop before handover cancels the reserved email without counting its work as told."""
        self.work()
        self.choose(self.me, "soon")
        self.round(0)
        original = sending._hand_over

        def stopped(sent, address, words):
            waiting_email.stop(waiting_email.code(sent.choice))
            return original(sent, address, words)

        with patch.object(sending, "_hand_over", side_effect=stopped) as attempt:
            self.round(0, sending.GATHER)
        self.assertEqual(attempt.call_count, 1)
        self.assertFalse(WaitingEmailSent.objects.exists() or WaitingEmailTold.objects.exists())
        self.assertIsNone(WaitingEmail.objects.get().look)

    def test_never_the_same_twice_and_two_a_day_at_most(self):
        """Told work sends no second email, new work waits six hours, and a third waits until 24 hours after the first."""
        self.work()
        self.choose(self.me, "soon")
        self.round(0)
        self.round(1, sending.GATHER)
        self.assertIn("1 piece of work needs your answer.", outbox.outbox[0].body)
        self.round(0, timedelta(hours=1))
        # A stop and a new start tell no old thing again.
        self.choose(self.me, "never")
        self.choose(self.me, "soon")
        self.round(0)
        self.give("Paint the gate")
        self.round(0, timedelta(hours=1))
        self.round(0, timedelta(hours=4))
        self.round(1, sending.GATHER)
        self.assertIn("Two votes or pieces of work wait for you on Home.", outbox.outbox[0].body)
        self.assertIn("2 pieces of work need your answer.", outbox.outbox[0].body)
        self.give("Cut the hedge")
        self.choose(self.me, "soon")  # A new choice does not begin the day again.
        self.round(0, timedelta(hours=8))
        self.round(0, timedelta(hours=9, minutes=30))
        self.round(1, sending.GATHER)

    def test_two_machines_never_send_twice(self):
        """Of two machines at one moment one sends, a lost connection is never tried again, and a refusal is."""
        self.work()
        self.choose(self.me, "soon")
        self.round(0)
        advance(sending.GATHER)
        outbox.outbox.clear()

        def machine(_):
            try:
                return sending.send_round(Event())
            finally:
                connection.close()

        with ThreadPoolExecutor(2) as machines:
            self.assertEqual(sorted(machines.map(machine, range(2))), [0, 1])
        self.assertEqual(len(outbox.outbox), 1)
        for error, again in ((SMTPServerDisconnected("lost"), 0), (ConnectionRefusedError(), 1)):
            advance(timedelta(days=2))
            self.give("More " + str(again))
            self.round(0)
            with patch("django.core.mail.EmailMessage.send", side_effect=error), self.assertLogs(mail.log, "ERROR"):
                self.round(0, sending.GATHER)
            self.round(again, timedelta(hours=7))

    def test_a_restored_copy_and_a_stop_send_nothing(self):
        """Nothing leaves a site that is not cleared, not live or off, and after a stop nothing is due."""
        self.work()
        self.choose(self.me, "soon")
        self.round(0)
        advance(sending.GATHER)
        with patch("intevia.fly_health.cleared", return_value=False):
            self.round(0)
        with patch.dict("os.environ", INTEVIA_MODE="check"):
            self.round(0)
            self.assertIsNone(sending.start())
        with override_settings(INTEVIA_WAITING_EMAIL=False):
            self.round(0)
            self.assertIsNone(sending.start())
        # The stop arrives between the look and the sending.
        look = sending.what_waits

        def stopped_meanwhile(person):
            found = look(person)
            self.assertTrue(waiting_email.stop(waiting_email.code(WaitingEmail.objects.get())))
            return found

        with patch.object(sending, "what_waits", side_effect=stopped_meanwhile):
            self.round(0)
        self.assertFalse(WaitingEmailSent.objects.exists() or WaitingEmailTold.objects.exists())
        self.assertIsNone(WaitingEmail.objects.get().look)

    def test_the_timer_lives_on_after_a_fault(self):
        """The website's own quiet thread looks again after a round that failed, writes no private words, and ends when told."""
        rounds, second = [], Event()

        def fails(stopping):
            rounds.append(stopping)
            if len(rounds) > 1:
                second.set()
            raise RuntimeError("private words")

        with patch.object(sending, "WAKE", 0.01), patch.object(sending, "send_round", side_effect=fails), self.assertLogs(sending.log, "ERROR") as logs:
            stopping, thread = sending.start()
            self.assertTrue(thread.daemon and second.wait(10))
            stopping.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("private words", "".join(logs.output))

    def test_the_website_opens_though_the_timer_cannot_start(self):
        """A timer that cannot start never keeps the website from opening."""
        from intevia import fly_process
        served = []
        with patch.object(sending, "start", side_effect=RuntimeError("private words")), patch.dict("os.environ"), \
                patch("waitress.serve", side_effect=lambda *args, **kwargs: served.append(kwargs)), \
                patch("sys.stderr") as said:
            fly_process.web()
        self.assertEqual(len(served), 1, "The website must be served all the same.")
        self.assertNotIn("private words", "".join(str(call) for call in said.mock_calls))

    def test_nine_by_their_own_clock(self):
        """Nine o'clock follows the person's own clock over both changes of the hour, and the week begins on Monday."""
        def utc(*parts):
            return datetime(*parts, tzinfo=timezone.utc)

        for often, now, zone, due in (
                ("day", utc(2027, 3, 27, 9), "Europe/London", utc(2027, 3, 28, 8)),
                ("day", utc(2027, 10, 30, 8), "Europe/London", utc(2027, 10, 31, 9)),
                ("day", utc(2027, 1, 1, 8, 59), "UTC", utc(2027, 1, 1, 9)),
                ("week", utc(2027, 1, 4, 9), "UTC", utc(2027, 1, 11, 9)),
                ("week", utc(2027, 1, 3, 23, 30), "Pacific/Auckland", utc(2027, 1, 10, 20))):
            self.assertEqual(waiting_email.next_look(often, now, zone), due)
