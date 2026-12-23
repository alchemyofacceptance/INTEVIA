"""Second-step security claims on the owned PostgreSQL lifecycle route."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from io import StringIO
import os
from secrets import token_urlsafe
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

from django.db import connections
from django.test import TransactionTestCase, override_settings

from core.accounts.second_step import codes, notices, service, vault
from core.models import Identity, IdentityTransition, SecondStep, SecondStepRecoveryCode
from django.core import mail as django_mail
from email_foundation import address_change
from email_foundation.models import AddressRecord
from intevia.test_postgresql_backend.clock import advance, advance_to
from src.intevia.services.clock import database_now
from src.intevia.services.organism_authority import identity_state_at
from tests import s015_0021_support as fixtures


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SecondStepTests(TransactionTestCase):
    password = "governed-test-password"

    def setUp(self):
        keys = patch.dict(os.environ, {vault.CURRENT: "1:" + "ab" * 32})
        keys.start()
        self.addCleanup(keys.stop)
        os.environ.pop(vault.PREVIOUS, None)
        self.person = fixtures.register_test_learner(username="willowriver")
        self.events = IdentityTransition.objects.filter(identity=self.person).order_by("pk")
        self.prior = self.events.last()
        self._align()

    def _align(self):
        now = database_now()
        advance_to(now.replace(microsecond=0) + timedelta(seconds=35 - now.second % 30))

    def _code(self, delta=0):
        return codes.code(self.secret, int(database_now().timestamp()) // 30 + delta)

    def _enable(self):
        AddressRecord.objects.create(identity=self.person, verified_address="holder@example.invalid",
                                     verified_at=database_now())
        setup = service.begin(self.person, self.password)
        self.assertTrue(setup)
        self.secret = setup.secret
        self.handle = setup.handle
        values = service.confirm(self.person, self.handle, self._code())
        self.assertTrue(values)
        self.values = values.recovery_codes
        self.assertEqual(len(set(self.values)), 10)
        self.assertFalse(SecondStepRecoveryCode.objects.exists())
        self.assertIsNone(SecondStep.objects.get(identity=self.person).sealed)
        self.assertFalse(service.confirm(self.person, self.handle, self._code()))
        self.assertFalse(service.finish(self.person, self.handle, saved=False))
        result = service.finish(self.person, self.handle, saved=True)
        self.assertTrue(result)
        self.tag = result.session_tag

    def _start(self):
        result = service.start_sign_in(self.person, self.password)
        self.assertTrue(result)
        return result.handle

    def test_clock_and_race(self):
        """Reject a consumed setup step, both two-step offsets and concurrent replay."""
        self._enable()
        handle = self._start()
        self.assertEqual(service.check(self.person, handle, self._code()).reason, "code_already_used")
        advance(timedelta(minutes=2))
        for offset in (-2, 2):
            self.assertEqual(service.check(self.person, handle, self._code(offset)).reason, "wrong_code")
        self.assertTrue(service.check(self.person, handle, self._code(-1)))
        self.assertTrue(service.check(self.person, self._start(), self._code(1)))
        advance(timedelta(minutes=2))
        handle, submitted, barrier = self._start(), self._code(), Barrier(2)

        def contender():
            try:
                barrier.wait(timeout=5)
                return service.check(self.person, handle, submitted).reason
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contender) for _ in range(2)]
            self.assertCountEqual([f.result(timeout=10) for f in futures], ["", "sign_in_expired"])
        self.assertEqual(service.check(self.person, self._start(), submitted).reason, "code_already_used")
        self.assertEqual(self.events.last().action, service.Event.ENABLE)

    def test_limits(self):
        """Five failures end the handle. Ten mixed failures close all handles for 15 minutes."""
        self._enable()
        expired = self._start()
        advance(timedelta(minutes=5))
        self.assertEqual(service.use_recovery_code(self.person, expired, self.values[0]).reason, "sign_in_expired")
        first = self._start()
        for n in range(5):
            self.assertEqual(service.check(self.person, first, "invalid").reason,
                             "wrong_code" if n < 4 else "password_required")
        self.assertFalse(service.check(self.person, first, self._code()))
        self.assertFalse(service.start_sign_in(self.person, "incorrect"))
        advance(timedelta(minutes=11))
        second = self._start()
        for n in range(5):
            self.assertEqual(service.use_recovery_code(self.person, second, "invalid").reason,
                             "invalid_recovery" if n < 4 else "lock_started")
        self.assertEqual(len(SecondStep.objects.get().misses), 10)
        advance(timedelta(minutes=14))
        self.assertEqual(service.start_sign_in(self.person, self.password).reason, "locked")
        self.assertEqual(service.use_recovery_code(self.person, second, self.values[0]).reason, "locked")
        advance(timedelta(minutes=1))
        self.assertTrue(service.check(self.person, self._start(), self._code()))
        self.assertEqual(self.events.last().action, service.Event.ENABLE)
        self.assertEqual(SecondStepRecoveryCode.objects.count(), 10)

    def test_recovery_and_history(self):
        """Recovery is atomic and keyless. Replacements and deletion leave only the five safe event kinds."""
        self.assertFalse(service.begin(self.person, self.password))
        self._enable()
        self.assertFalse(service.begin(self.person, self.password))
        self.assertFalse(service.turn_off(self.person, "wrong", session_tag=self.tag))
        initial = set(SecondStepRecoveryCode.objects.values_list("digest", flat=True))
        self.assertEqual(initial, {codes.recovery_digest(value) for value in self.values})
        with patch.dict(os.environ):
            del os.environ[vault.CURRENT]
            handle = self._start()
            self.assertEqual(service.check(self.person, handle, self._code()).reason, "authenticator_unavailable")
            with patch.object(service, "_record", side_effect=RuntimeError("record unavailable")):
                with self.assertRaises(RuntimeError):
                    service.use_recovery_code(self.person, handle, self.values[0])
            used = service.use_recovery_code(self.person, handle, self.values[0])
            self.assertEqual(used.remaining, 9)
            self.assertEqual(service.use_recovery_code(self.person, self._start(), self.values[0]).reason,
                             "invalid_recovery")
        move = service.begin(self.person, self.password, session_tag=used.session_tag)
        self.assertFalse(service.confirm(self.person, move.handle, "invalid"))
        self.secret = move.secret
        moved = service.confirm(self.person, move.handle, self._code())
        self.assertTrue(moved)
        self.assertFalse(service.turn_off(self.person, self.password, session_tag=self.tag))
        self.assertEqual(set(SecondStepRecoveryCode.objects.values_list("digest", flat=True)),
                         initial - {codes.recovery_digest(self.values[0])})
        change = service.begin(self.person, self.password, session_tag=moved.session_tag, replace_codes=True)
        self.assertEqual(len(change.recovery_codes), 10)
        self.assertTrue(service.finish(self.person, change.handle, saved=True))
        self.assertFalse(service.use_recovery_code(self.person, self._start(), self.values[1]))
        self.assertTrue(service.turn_off(self.person, self.password, session_tag=moved.session_tag))
        self.assertFalse(SecondStep.objects.exists())
        self.assertFalse(SecondStepRecoveryCode.objects.exists())
        entries = list(self.events.filter(pk__gt=self.prior.pk))
        self.assertEqual([e.action for e in entries], [service.Event.ENABLE, service.Event.RECOVERY,
                                                      service.Event.PHONE, service.Event.CODES, service.Event.DISABLE])
        previous = self.prior
        for e in entries:
            self.assertEqual(e.previous_transition_id, previous.pk)
            self.assertEqual(e.requesting_actor_id, self.person.pk)
            self.assertEqual(e.evidence_reference, "second-step:" + e.action)
            self.assertEqual(e.technical_executor, "second-step-service")
            self.assertIn(e.authority_reference, {"self-service:password-and-authenticator",
                                                  "self-service:password-and-recovery",
                                                  "self-service:verified-session-and-password"})
            self.assertIsNotNone(e.recorded_at)
            self.assertEqual(e.received_at, e.occurred_at)
            previous = e
        now = database_now()
        state = identity_state_at(self.person.identity_id, state_at=now, known_at=now)
        self.assertEqual(state.access_epoch, self.person.access_epoch)

    def test_coordinator(self):
        """A real Organisation Coordinator cannot remove the step even with password and session proof."""
        from tests.test_sr_office_actions import SROfficeActionTests
        fixture = SROfficeActionTests()
        fixture._start_organism()
        self.person = fixture.actor
        self._enable()
        outcome = service.turn_off(self.person, self.password, session_tag=self.tag)
        self.assertEqual(outcome.reason, "coordinator_requires_second_step")
        self.assertEqual(SecondStepRecoveryCode.objects.count(), 10)
        # S4. Removal of the person's data needs no password and ignores the office.
        entries = IdentityTransition.objects.filter(identity=self.person).count()
        self.assertTrue(service.erase(self.person))
        self.assertFalse(SecondStep.objects.exists())
        self.assertFalse(SecondStepRecoveryCode.objects.exists())
        self.assertEqual(IdentityTransition.objects.filter(identity=self.person).count(), entries)
        self.assertFalse(service.erase(self.person))
        self.assertEqual(service.start_sign_in(self.person, self.password).reason, "not_enabled")

    def test_record_readers_and_restricted(self):
        """The newest record keeps the person's standing. A restricted person signs in and changes nothing."""
        from src.intevia.services import organism_application_reads as reads

        self._enable()
        now = database_now()
        self.assertEqual(self.events.last().action, service.Event.ENABLE)
        self.assertEqual(reads._identity_states("default", self.person.pk, now).first(), Identity.AccessState.ACTIVE)
        change = service.begin(self.person, self.password, session_tag=self.tag, replace_codes=True)
        self.assertTrue(change)
        Identity.objects.filter(pk=self.person.pk).update(access_state=Identity.AccessState.RESTRICTED)
        self.person.refresh_from_db()
        self.assertEqual(service.finish(self.person, change.handle, saved=True).reason, "change_expired")
        for replace_codes in (False, True):
            self.assertEqual(service.begin(self.person, self.password, session_tag=self.tag,
                                           replace_codes=replace_codes).reason, "holder_or_password")
        self.assertEqual(service.turn_off(self.person, self.password, session_tag=self.tag).reason,
                         "verified_session_and_password_required")
        self.assertEqual(set(SecondStepRecoveryCode.objects.values_list("digest", flat=True)),
                         {codes.recovery_digest(value) for value in self.values})
        advance(timedelta(seconds=30))
        self.assertTrue(service.check(self.person, self._start(), self._code()))
        self.assertEqual(self.events.last().action, service.Event.ENABLE)

    def test_two_recovery_codes_at_once(self):
        """Two different recovery codes on one sign-in: one passes, one code is spent, one record is written."""
        self._enable()
        handle, barrier = self._start(), Barrier(2)

        def contender(value):
            try:
                barrier.wait(timeout=5)
                return service.use_recovery_code(self.person, handle, value).reason
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contender, value) for value in self.values[:2]]
            self.assertCountEqual([f.result(timeout=10) for f in futures], ["", "sign_in_expired"])
        self.assertEqual(SecondStepRecoveryCode.objects.count(), 9)
        self.assertEqual(self.events.filter(action=service.Event.RECOVERY).count(), 1)

    def test_password_change_voids_an_open_sign_in(self):
        """A password changed between the password and the code ends that sign-in for both kinds of proof."""
        from src.intevia.services.identity_service import CredentialService

        self._enable()
        handle = self._start()
        advance(timedelta(seconds=30))
        CredentialService.change_password(
            identity_id=self.person.identity_id, requesting_actor=self.person,
            session_access_epoch=self.person.access_epoch, new_password=token_urlsafe(24), correlation_id=uuid4(),
        )
        self.assertEqual(service.check(self.person, handle, self._code()).reason, "not_enabled_or_stale")
        self.person.refresh_from_db()
        self.assertEqual(service.check(self.person, handle, self._code()).reason, "sign_in_expired")
        self.assertEqual(service.use_recovery_code(self.person, handle, self.values[0]).reason, "sign_in_expired")
        self.assertEqual(SecondStepRecoveryCode.objects.count(), 10)

    def _lock(self):
        """Ten wrong codes across two sign-ins start a block."""
        for _ in range(2):
            handle = self._start()
            for _ in range(5):
                last = service.check(self.person, handle, "invalid")
        return last

    def test_a_good_code_starts_the_count_again(self):
        """Nine misses, then a good authenticator code or a recovery code: the next miss is the first of ten, not the tenth."""
        self._enable()
        for wrong in (4, 4, 1):
            handle = self._start()
            for _ in range(wrong):
                self.assertEqual(service.check(self.person, handle, "invalid").reason, "wrong_code")
        self.assertEqual(len(SecondStep.objects.get().misses), 9)
        # The code that turned it on was used in this half minute. The next one is new.
        advance(timedelta(seconds=30))
        self.assertTrue(service.check(self.person, handle, self._code()))
        self.assertEqual(SecondStep.objects.get().misses, [])
        handle = self._start()
        self.assertEqual(service.check(self.person, handle, "invalid").reason, "wrong_code")
        self.assertIsNone(SecondStep.objects.get().blocked_until)
        self.assertTrue(service.use_recovery_code(self.person, handle, self.values[0]))
        self.assertEqual(SecondStep.objects.get().misses, [])

    def test_block_doubles_and_clears(self):
        """M1. Each lock doubles the block, up to a day. A good code or a recovered password starts again."""
        self._enable()
        for minutes in (15, 30, 60):
            self.assertEqual(self._lock().reason, "lock_started")
            row = SecondStep.objects.get()
            self.assertEqual(row.blocked_until - datetime.fromisoformat(row.misses[-1]), timedelta(minutes=minutes))
            advance(timedelta(minutes=minutes - 1))
            self.assertEqual(service.start_sign_in(self.person, self.password).reason, "locked")
            advance(timedelta(minutes=1))
        self.assertEqual(SecondStep.objects.get().locks, 3)
        self.assertTrue(service.check(self.person, self._start(), self._code()))
        self.assertEqual(SecondStep.objects.get().locks, 0)
        self.assertEqual(self._lock().reason, "lock_started")
        row = SecondStep.objects.get()
        self.assertEqual(row.blocked_until - datetime.fromisoformat(row.misses[-1]), timedelta(minutes=15))
        self.assertEqual(service.start_sign_in(self.person, self.password).reason, "locked")
        self.assertTrue(service.clear_block(self.person.identity_id))
        row.refresh_from_db()
        self.assertEqual((row.blocked_until, row.misses, row.locks), (None, [], 0))
        self.assertFalse(service.clear_block(uuid4()))
        SecondStep.objects.update(locks=service.MOST_LOCKS)
        self.assertEqual(self._lock().reason, "lock_started")
        row.refresh_from_db()
        self.assertEqual(row.blocked_until - datetime.fromisoformat(row.misses[-1]), service.LONGEST_BLOCK)
        self.assertEqual(row.locks, service.MOST_LOCKS)
        self.assertEqual(self.events.last().action, service.Event.ENABLE)

    def test_setup_window(self):
        """S3. Set-up may take 15 minutes, and not a minute more. Sign-in keeps five (test_limits)."""
        AddressRecord.objects.create(identity=self.person, verified_address="holder@example.invalid",
                                     verified_at=database_now())
        setup = service.begin(self.person, self.password)
        self.secret = setup.secret
        advance(timedelta(minutes=14))
        self.assertTrue(service.confirm(self.person, setup.handle, self._code()))
        advance(timedelta(minutes=1))
        self.assertEqual(service.finish(self.person, setup.handle, saved=True).reason, "change_expired")
        self.assertFalse(SecondStep.objects.exclude(sealed=None).exists())
        self.assertFalse(SecondStepRecoveryCode.objects.exists())

    def test_operator_reset_waits_a_day_and_a_good_code_cancels_it(self):
        """The reset is two parts a day apart, tells the inbox at each, and removes nothing but two-factor."""
        from django.core.management import call_command
        from django.core.management.base import CommandError

        def run(part, username="willowriver"):
            # The test backend is no mail server. For this command it counts as one, so each notice goes through Django.
            with patch("email_foundation.mail.delivers", return_value=True):
                call_command("second_step_reset", part, username, operator="Test Operator", stdout=StringIO())

        def sent(name):
            return sum(1 for message in django_mail.outbox if message.to == ["holder@example.invalid"]
                       and message.subject == address_change.NOTICES[name][0])

        self._enable()
        with self.assertRaisesMessage(CommandError, "No person has that username"):
            run("request", "nobody-of-that-name")
        with self.assertRaisesMessage(CommandError, "No reset is waiting"):
            run("complete")
        run("request")
        self.assertEqual(sent(address_change.TWO_FACTOR_RESET_ASKED), 1)
        with self.assertRaisesMessage(CommandError, "already waiting"):
            run("request")
        advance(timedelta(hours=23, minutes=59))
        with self.assertRaisesMessage(CommandError, "The 24 hours are not over"):
            run("complete")
        # The owner signs in with a code. The waiting reset is cancelled.
        self.assertTrue(service.check(self.person, self._start(), self._code()))
        advance(timedelta(minutes=2))
        with self.assertRaisesMessage(CommandError, "No reset is waiting"):
            run("complete")
        self.assertEqual(SecondStepRecoveryCode.objects.count(), 10)
        run("request")
        advance(timedelta(hours=24))
        password = self.person.credential.password
        run("complete")
        self.assertFalse(SecondStep.objects.exists())
        self.assertFalse(SecondStepRecoveryCode.objects.exists())
        self.assertEqual(self.events.last().action, service.Event.RESET)
        self.assertEqual((sent(address_change.TWO_FACTOR_RESET_ASKED), sent(address_change.TWO_FACTOR_RESET_DONE)), (2, 1))
        self.person.refresh_from_db()
        self.assertEqual((self.person.credential.password, self.person.access_state),
                         (password, Identity.AccessState.ACTIVE))
        self.assertEqual(service.start_sign_in(self.person, self.password).reason, "not_enabled")
        with self.assertRaisesMessage(CommandError, "not on for this person"):
            run("request")

    def test_a_reset_reports_what_happened_and_a_changed_address_cancels_it(self):
        """The command says what the mail server did; with no notice no wait starts; a new address restarts the wait."""
        from django.core.management import call_command
        from django.core.management.base import CommandError

        def run(part):
            out = StringIO()
            call_command("second_step_reset", part, "willowriver", operator="Test Operator", stdout=out)
            return out.getvalue()

        self._enable()
        # The test backend hands mail to no mail server, so nobody was told: the request is withdrawn.
        with self.assertRaisesMessage(CommandError, "so no reset was requested. THE PERSON HAS NOT BEEN TOLD"):
            run("request")
        self.assertIsNone(SecondStep.objects.get(identity=self.person).reset_requested_at,
                          "With no notice sent, no 24-hour wait may start.")
        with patch.object(notices, "send_reset", return_value=True) as taken:
            self.assertIn("The mail server took an email to the person's confirmed address.", run("request"))
            self.assertIsNotNone(SecondStep.objects.get(identity=self.person).reset_requested_at)
            # The confirmed address changes: the waiting reset is cancelled and a fresh one starts the wait again.
            self.assertTrue(service.cancel_waiting_reset(self.person))
            self.assertFalse(service.cancel_waiting_reset(self.person))
            advance(timedelta(hours=24))
            with self.assertRaisesMessage(CommandError, "No reset is waiting"):
                run("complete")
            run("request")
            with self.assertRaisesMessage(CommandError, "The 24 hours are not over"):
                run("complete")
            advance(timedelta(hours=24))
            taken.return_value = False
            told = run("complete")
        self.assertIn("THE PERSON HAS NOT BEEN TOLD", told)
        self.assertNotIn("took an email", told)
        self.assertFalse(SecondStep.objects.exists())

    def test_a_pause_tells_the_inbox_once(self):
        """Ten wrong codes send one email. Attempts during the pause send none. A failed email leaves the pause."""
        self._enable()
        def sent():
            subject = address_change.NOTICES[address_change.TWO_FACTOR_PAUSED][0]
            return [message for message in django_mail.outbox if message.subject == subject]

        for _ in range(2):
            handle = self._start()
            for _ in range(5):
                self.assertEqual(sent(), [])
                last = service.check(self.person, handle, "invalid", notice=notices.paused)
        self.assertEqual(last.reason, "lock_started")
        self.assertEqual([message.to for message in sent()], [["holder@example.invalid"]])
        self.assertEqual(service.start_sign_in(self.person, self.password).reason, "locked")
        self.assertEqual(len(sent()), 1)
        advance(timedelta(minutes=15))
        broken = Mock(side_effect=RuntimeError("no mail"))
        for _ in range(2):
            handle = self._start()
            for _ in range(5):
                last = service.use_recovery_code(self.person, handle, "invalid", notice=broken)
        self.assertEqual(last.reason, "lock_started")
        self.assertEqual(broken.call_count, 1)
        self.assertEqual(service.start_sign_in(self.person, self.password).reason, "locked")
        self.assertEqual(len(sent()), 1)
