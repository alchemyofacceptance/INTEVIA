"""Account boundaries on the ordinary middleware and the site URL mount."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import timedelta
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, connections
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core import application_entry, reserved_names as names
from core.accounts.address import is_address_confirmed
from core.accounts.common import PENDING_APPLICATION, limited
from core.event_hours import own_zone
from core.models import Identity, IdentityTransition, LearnerRegistration, PlatformTermsVersion, RegistrationReceipt
from core.session import SESSION_ACCESS_EPOCH_KEY, SESSION_IDENTITY_KEY, SESSION_STARTED_AT_KEY
from django.core import mail as django_mail
from email_foundation import recovery
from email_foundation.contracts import MailRefused
from email_foundation.models import AddressRecord
from email_foundation.service import account_link
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import CredentialService, CredentialServiceRefused, IdentityLifecycleService
from tests.s015_0021_support import register_test_learner


@override_settings(
    SETTINGS_MODULE="intevia.alpha_settings", INTEVIA_ACCOUNT_PAGES_ENABLED=True,
    INTEVIA_ACCOUNT_JOIN_ENABLED=True,
    INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class AccountPagesTests(TransactionTestCase):
    def setUp(self):
        self.holder = register_test_learner(username="holder")
        self.initial_identities = Identity.objects.count()
        self.fields = dict(username="meadow", name="Rowan Hill", email="rowan@example.invalid",
                           password=token_urlsafe(24), accept="on")

    def join_form(self, client=None, suffix=""):
        page = (client or self.client).get("/join/" + suffix)
        self.assertContains(page, PlatformTermsVersion.objects.get().version_label)
        return self.fields | {"request_id": page.context["request_id"]}

    def test_join_closed_and_consent_bound(self):
        """A closed route, missing consent or a displaced form cannot create a holder."""
        with self.settings(INTEVIA_ACCOUNT_PAGES_ENABLED=False):
            for url in ("/join/", "/join/check/", "/join/confirm/", "/join/correct/",
                        "/you/password/", "/forgotten-password/", "/choose-password/"):
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, self.fields).status_code, 404)
        data = self.join_form()
        with patch("core.accounts.join._terms", return_value=PlatformTermsVersion(terms_version_uuid=uuid4(), version_label="Changed")):
            changed = self.client.post("/join/", data)
            self.assertContains(changed, "Changed", status_code=409)
            self.assertFalse(changed.context["form"].is_bound)
        self.assertEqual(Client(enforce_csrf_checks=True).post("/join/", data).status_code, 403)
        self.assertEqual(Client().post("/join/", data).status_code, 409)
        self.assertContains(self.client.post("/join/", data | {"accept": ""}),
                            "You need to accept the terms", status_code=400)
        self.assertEqual(self.client.post("/join/", data | {"username": "a＠b.org"}).status_code, 400)
        self.assertEqual(Identity.objects.count(), self.initial_identities)

    def test_join_rolls_back_mail_failure(self):
        """A failure after the request rolls back receipt and account together, and no mail is sent."""
        from email_foundation.service import request_verification

        def late(**kwargs):
            request_verification(**kwargs)
            raise MailRefused("exercise rollback")

        before = RegistrationReceipt.objects.count()
        with patch("core.accounts.join.request_verification", late):
            response = self.client.post("/join/", self.join_form())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(RegistrationReceipt.objects.count(), before)
        self.assertEqual(Identity.objects.count(), self.initial_identities)
        self.assertEqual(django_mail.outbox, [])
        self.assertFalse(AddressRecord.objects.exists())
        self.assertNotIn(SESSION_IDENTITY_KEY, self.client.session)

    @patch.object(application_entry, "current_invitation", return_value=True)
    def test_join_binds_only_new_holder(self, invitation):
        """One SELF registration, a pending inbox and the original session's Apply handle survive."""
        handle = uuid4().hex
        session = self.client.session
        session[application_entry._RETURNS] = {handle: "invitation"}
        session.save()
        data = self.join_form(suffix="?application=" + handle) | {"browser_zone": "Europe/Paris"}
        replay = Client()
        replay.cookies.update(self.client.cookies)
        response = self.client.post("/join/?application=" + handle, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/join/check/")
        person = Identity.objects.get(credential__username=self.fields["username"])
        self.assertEqual(person.learner_registration.entry_mode, LearnerRegistration.EntryMode.SELF)
        self.assertEqual(own_zone(person), "Europe/Paris")
        self.assertEqual(self.client.session[SESSION_IDENTITY_KEY], str(person.identity_id))
        self.assertEqual(self.client.session[SESSION_ACCESS_EPOCH_KEY], person.access_epoch)
        self.assertEqual(self.client.session[PENDING_APPLICATION], handle)
        self.assertContains(self.client.get(response.url), self.fields["email"])
        self.assertFalse(AddressRecord.objects.get(identity=person).verified_address)
        sent, = django_mail.outbox
        self.assertFalse("invitation" in sent.body)
        replay.post("/join/", data)
        self.assertNotIn(SESSION_IDENTITY_KEY, replay.session)
        self.assertEqual(len(django_mail.outbox), 1)
        duplicate = Client()
        self.assertContains(duplicate.post("/join/", self.join_form(duplicate)),
                            "That username is taken.", status_code=400)
        self.assertNotIn(SESSION_IDENTITY_KEY, duplicate.session)

    def test_a_reserved_username_or_name_is_refused_with_its_reason(self):
        """A person who may not take a name is told why, and that nothing was registered."""
        for fields in ({"username": "intevia_help"}, {"name": "INTEVIA Support"}):
            with self.subTest(fields=fields):
                page = self.client.post("/join/", self.join_form() | fields)
                self.assertContains(page, escape(names.INTEVIA_WORDS), count=1, status_code=400)
                self.assertNotContains(page, "Choose a different name or username", status_code=400)
        self.assertEqual(Identity.objects.count(), self.initial_identities)
        self.assertEqual(django_mail.outbox, [])

    def test_a_link_opened_under_another_account_is_not_called_run_out(self):
        """Somebody signed in elsewhere learns which account is open, and what to do with the link."""
        self.client.post(reverse("login"), {"username": "holder", "password": "governed-test-password"})
        page = self.client.get("/join/confirm/")
        self.assertContains(page, "You are signed in as holder, and no email address waits to be confirmed there.", 1)
        self.assertContains(page, "sign in to that one, then open the link again.", 1)
        self.assertNotContains(page, "That link has run out")

    def test_his_username_is_his_alone_and_only_where_his_instruction_names_him(self):
        """The join page gives INTEVIA_Founder_Steward to a site whose pinned instruction names it, and refuses it, and names like it, anywhere else."""
        wanted = {"username": "INTEVIA_Founder_Steward"}
        with patch.dict(os.environ, {"FLY_APP_NAME": "a-site-with-no-pinned-instruction"}):
            self.assertEqual(self.client.post("/join/", self.join_form() | wanted).status_code, 400)
        for other in ("INTEVIA_Founder_Stewards", "1NTEVIA_Founder_Steward", "intevia.founder.steward"):
            self.assertEqual(self.client.post("/join/", self.join_form() | {"username": other}).status_code, 400, other)
        self.assertEqual(Identity.objects.count(), self.initial_identities)
        # These settings are the Alpha on one PC, whose instruction names him. Only his own address opens the name.
        # A stranger reads the words of any reserved name, whether or not an address is set.
        reserved = self.client.post("/join/", self.join_form() | {"username": "INTEVIA_Support"})
        self.assertEqual(self.client.post("/join/", self.join_form() | wanted).context["form"].errors,
                         reserved.context["form"].errors, "With no address set, nobody takes the name.")
        self.enterContext(patch.dict(os.environ, {names.FOUNDER_ADDRESS: "his@example.invalid"}))
        with self.assertLogs(level="INFO") as log:
            stranger = self.client.post("/join/", self.join_form() | wanted)
        self.assertEqual((stranger.status_code, stranger.context["form"].errors), (400, reserved.context["form"].errors))
        for told in (stranger.content.decode(), *log.output):
            self.assertNotIn("his@example.invalid", told)
        self.assertEqual(Identity.objects.count(), self.initial_identities)
        wanted["email"] = "his@example.invalid"
        self.assertRedirects(self.client.post("/join/", self.join_form() | wanted), "/join/check/",
                             fetch_redirect_response=False)
        person = Identity.objects.get(canonical_username="intevia_founder_steward")
        # Until his own address is confirmed, the account can ask to confirm no other.
        AddressRecord.objects.update(last_requested_at=database_now() - timedelta(seconds=61))
        asked = AddressRecord.objects.get(identity=person)
        moved = self.client.post("/join/correct/", {"challenge": str(asked.challenge_id), "email": "hers@example.invalid",
                                                    "password": self.fields["password"]})
        self.assertEqual(moved.status_code, 400)
        self.assertEqual(AddressRecord.objects.get(identity=person).pending_address, "his@example.invalid")
        self.assertEqual([sent.to for sent in django_mail.outbox], [["his@example.invalid"]])

    def test_a_strangers_wrong_tries_never_make_the_founder_wait(self):
        """Direction 248. A stranger who has used up the tries at the founder's username waits. The founder, with his own address, does not; and his name shown to others is still checked."""
        self.enterContext(patch.dict(os.environ, {names.FOUNDER_ADDRESS: "his@example.invalid"}))
        wanted = {"username": "INTEVIA_Founder_Steward"}
        stranger, tries = Client(REMOTE_ADDR="192.0.2.9"), []
        for number in range(9):
            data = self.join_form(stranger) | wanted | {"email": f"guess{number}@example.invalid"}
            tries.append(stranger.post("/join/", data).status_code)
        self.assertEqual(tries, [400] * 8 + [429])
        his = wanted | {"email": "his@example.invalid"}
        shown = self.client.post("/join/", self.join_form() | his | {"name": "INTEVIA Support"})
        self.assertEqual((shown.status_code, Identity.objects.count()), (400, self.initial_identities))
        self.assertRedirects(self.client.post("/join/", self.join_form() | his), "/join/check/",
                             fetch_redirect_response=False)

    def _opened(self):
        page = self.client.post("/join/", self.join_form())
        self.assertEqual(page.status_code, 302)
        return Identity.objects.get(credential__username=self.fields["username"])

    def _proof(self, person):
        inbox = AddressRecord.objects.get(identity=person)
        mail, = (message for message in django_mail.outbox if f"#{inbox.challenge_id}." in message.body)
        self.assertEqual(mail.to, [inbox.pending_address])
        line = next(s for s in mail.body.splitlines() if s.startswith("https://"))
        self.assertTrue(line.startswith("https://accounts.example.invalid/join/confirm/#"))
        challenge, token = line.split("#")[1].split(".")
        return {"challenge": challenge, "proof": token}

    @patch.object(application_entry, "current_invitation", return_value=True)
    def test_confirmation_requires_holder_and_press(self, invitation):
        """The right signed-in holder must press once. Only their original Apply handle resumes."""
        key = uuid4().hex
        session = self.client.session
        session[application_entry._RETURNS] = {key: "invitation"}
        session.save()
        sign_in = self.client.get(reverse("login") + "?application=" + key)
        self.assertContains(sign_in, 'href="/join/?application=' + key + '"')
        self.assertNotContains(sign_in, "invitation")
        data = self.join_form(suffix="?application=" + key)
        self.client.post("/join/", data)
        person = Identity.objects.get(credential__username=self.fields["username"])
        proof = self._proof(person)
        page = self.client.get("/join/confirm/")
        self.assertContains(page, "Confirm rowan@example.invalid for meadow?")
        self.assertFalse(proof["proof"] in page.content.decode())
        self.assertIn("no-store", page["Cache-Control"])
        wrong = Client()
        self.assertEqual(wrong.post("/join/confirm/", proof).status_code, 403)
        self.assertEqual(wrong.post(reverse("login"), {
            "username": "holder", "password": "governed-test-password",
        }).status_code, 302)
        denied = wrong.post("/join/confirm/", proof)
        self.assertNotContains(denied, self.fields["email"], status_code=400)
        self.assertNotContains(denied, "meadow", status_code=400)
        self.assertFalse(is_address_confirmed(person))
        ok = self.client.post("/join/confirm/", proof)
        from core.accounts.second_step.setup import WAY_BACK

        self.assertEqual(ok.url, reverse("second-step-setup"))
        self.assertEqual(self.client.session[WAY_BACK], reverse("f0-organisation") + "?resume_application=" + key)
        self.assertTrue(is_address_confirmed(person))
        self.assertEqual(self.client.get("/join/check/").status_code, 302)
        self.assertEqual(self.client.post("/join/confirm/", proof).status_code, 400)

    def test_correction_and_resend_replace_only_after_checks(self):
        """Resend and correction share limits. Wrong password keeps the original challenge live."""
        person = self._opened()
        first = self._proof(person)
        correction = {"challenge": first["challenge"], "email": "new@example.invalid",
                      "password": self.fields["password"]}
        self.assertEqual(self.client.post("/join/correct/", correction).status_code, 429)
        AddressRecord.objects.filter(identity=person).update(last_requested_at=database_now() - timedelta(seconds=61))
        wrong = self.client.post("/join/correct/", correction | {"password": token_urlsafe(10)})
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(len(django_mail.outbox), 1)
        self.assertEqual(self.client.post("/join/correct/", correction).status_code, 302)
        second = self._proof(person)
        AddressRecord.objects.filter(identity=person).update(last_requested_at=database_now() - timedelta(seconds=61))
        self.assertEqual(self.client.post("/join/check/", {"challenge": second["challenge"]}).status_code, 302)
        last = self._proof(person)
        for old in (first, second):
            self.assertEqual(self.client.post("/join/confirm/", old).status_code, 400)
        self.assertFalse(is_address_confirmed(person))
        self.assertContains(self.client.post("/join/confirm/", last), "Your address is confirmed</h1>")
        self.assertEqual(AddressRecord.objects.get(identity=person).verified_address, "new@example.invalid")

    def _new_password(self):
        value = token_urlsafe(24)
        return {"new_password": value, "repeat": value}

    def _verified(self):
        person = self._opened()
        self.assertEqual(self.client.post("/join/confirm/", self._proof(person)).status_code, 200)
        return person

    def _request_reset(self):
        return Client().post("/forgotten-password/", {"username": self.fields["username"]})

    def _recovery_mails(self, wait=False):
        """Recovery mail is sent off the page's thread, so a test that expects one waits for it."""
        deadline = time.monotonic() + 20
        while True:
            found = [message for message in django_mail.outbox if message.subject == recovery.SUBJECT]
            if found or not wait:
                return found
            self.assertLess(time.monotonic(), deadline, "The recovery email was not sent.")
            time.sleep(0.05)

    def _reset_payload(self, person):
        row, = self._recovery_mails(wait=True)
        line = next(line for line in row.body.splitlines() if line.startswith("https://"))
        self.assertTrue(line.startswith("https://accounts.example.invalid/choose-password/#"))
        holder, token = line.split("#")[1].split(".")
        self.assertEqual(holder, str(person.identity_id))
        return self._new_password() | {"holder": holder, "proof": token}

    def _assert_transition(self, person, purpose):
        before = person.access_epoch
        person.refresh_from_db()
        self.assertEqual(person.access_epoch, before + 1)
        event = IdentityTransition.objects.get(
            identity=person, action=IdentityTransition.Action.REPLACE_CREDENTIAL,
        )
        self.assertEqual(event.authority_reference, "self-service:" + purpose)
        self.assertEqual(event.evidence_reference, purpose + ":" + str(event.correlation_id))
        self.assertEqual(event.reason_category, IdentityTransition.ReasonCategory.CREDENTIAL_CHANGE)
        self.assertEqual(event.prior_state, event.resulting_state)
        self.assertEqual(event.requesting_actor_id, person.pk)

    def test_change_keeps_only_current_session(self):
        """A wrong current password does nothing. Success rotates only this session and voids pending mail."""
        person = self._opened()
        stale_proof = self._proof(person)
        other = Client()
        login = {"username": self.fields["username"], "password": self.fields["password"]}
        self.assertEqual(other.post(reverse("login"), login).status_code, 302)
        prior = self.client.session
        started = prior[SESSION_STARTED_AT_KEY]
        fields = self._new_password()
        url = "/you/password/"
        self.assertContains(self.client.get(url), "Current password")
        self.assertEqual(self.client.post(url, fields | {"current": token_urlsafe(20)}).status_code, 400)
        self.assertTrue(AddressRecord.objects.get(identity=person).challenge_digest)
        response = self.client.post(url, fields | {"current": login["password"]}, follow=True)
        self.assertEqual(response.redirect_chain, [(reverse("f0-you"), 302)])
        self.assertContains(response, "You have been signed out everywhere else.")
        self._assert_transition(person, "password-change")
        self.assertTrue(prior.session_key != self.client.session.session_key)
        self.assertEqual(self.client.session[SESSION_STARTED_AT_KEY], started)
        self.assertEqual(self.client.session[SESSION_ACCESS_EPOCH_KEY], person.access_epoch)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(other.get(url).status_code, 302)
        self.assertNotIn(SESSION_IDENTITY_KEY, other.session)
        self.assertEqual(self.client.post("/join/confirm/", stale_proof).status_code, 400)

    def test_recovery_is_neutral_and_consumed(self):
        """Unknown and pending accounts get the same answer. Reset ends all sessions and grants none."""
        unknown = self._request_reset()
        person = self._opened()
        pending = self._request_reset()
        self.assertEqual(self._recovery_mails(), [])
        self.client.post("/join/confirm/", self._proof(person))
        accepted = self._request_reset()
        self.assertTrue(unknown.content == pending.content == accepted.content)
        self.assertContains(accepted, "It works once and for one hour.")
        reset = self._reset_payload(person)
        guest = Client()
        url = "/choose-password/"
        self.assertContains(guest.get(url), "Choose a new password")
        self.assertEqual(guest.post(url, reset | {"proof": "invalid"}).status_code, 400)
        self.assertEqual(guest.post(url, reset | {"new_password": "1", "repeat": "1"}).status_code, 400)
        self.assertEqual(guest.post(url, reset).status_code, 200)
        self._assert_transition(person, "password-recovery")
        self.assertTrue(person.credential.check_password(reset["new_password"]))
        self.assertNotIn(SESSION_IDENTITY_KEY, guest.session)
        self.assertEqual(self.client.get("/you/password/").status_code, 302)
        self.assertEqual(guest.post(url, reset).status_code, 400)

    def test_recovery_expires_and_tracks_verified_address(self):
        """An hour, a changed verification time or a different inbox defeats a recovery link."""
        person = self._verified()
        self._request_reset()
        reset = self._reset_payload(person)
        guest = Client()
        url = "/choose-password/"
        with patch("email_foundation.recovery.database_now", return_value=database_now() + timedelta(hours=1)):
            self.assertEqual(guest.post(url, reset).status_code, 400)
        inbox = AddressRecord.objects.get(identity=person)
        original = inbox.verified_at
        inbox.verified_at = database_now()
        inbox.save()
        self.assertEqual(guest.post(url, reset).status_code, 400)
        inbox.verified_at = original
        inbox.verified_address = "changed@example.invalid"
        inbox.save()
        self.assertEqual(guest.post(url, reset).status_code, 400)
        self.assertEqual(Identity.objects.get(pk=person.pk).access_epoch, person.access_epoch)

    def test_simultaneous_recovery_has_one_winner(self):
        """Two fresh connections using one proof serialize to one replacement and one refusal."""
        person = self._verified()
        self._request_reset()
        data = self._reset_payload(person)
        gate = Barrier(2)

        def attempt():
            try:
                gate.wait(timeout=20)
                CredentialService.recover_password(
                    identity_id=person.identity_id, proof=data["proof"],
                    new_password=token_urlsafe(24), correlation_id=uuid4(),
                )
                return "written"
            except CredentialServiceRefused as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            work = [pool.submit(attempt) for _ in range(2)]
            self.assertCountEqual([job.result(timeout=30) for job in work],
                                  ["written", "PASSWORD_RECOVERY_INVALID"])
        self._assert_transition(person, "password-recovery")

    def test_recovery_proof_cannot_move_to_another_holder(self):
        """A valid proof for one holder cannot change another holder even at the same verified address."""
        person = self._verified()
        AddressRecord.objects.create(identity=self.holder, verified_address=self.fields["email"],
                                     verified_at=database_now())
        self._request_reset()
        reset = self._reset_payload(person)
        wrong = reset | {"holder": str(self.holder.identity_id)}
        self.assertEqual(Client().post("/choose-password/", wrong).status_code, 400)
        self.assertFalse(IdentityTransition.objects.filter(action="REPLACE_CREDENTIAL").exists())
        self.assertEqual(Client().post("/choose-password/", reset).status_code, 200)

    def test_deactivated_holder_cannot_request_or_redeem(self):
        """Deactivation stops both a fresh request and redemption of an outstanding proof."""
        person = self._verified()
        accepted = self._request_reset()
        reset = self._reset_payload(person)
        IdentityLifecycleService.change_access(
            identity_id=person.identity_id, action=IdentityTransition.Action.DEACTIVATE,
            requesting_actor=self.holder, authority_reference="test:account-review",
            technical_executor="identity-service", evidence_reference="test:review",
            reason_category=IdentityTransition.ReasonCategory.ACCESS_REVIEW,
            correlation_id=uuid4(), occurred_at=database_now(),
        )
        with self.assertLogs("intevia.accounts") as log:
            refused = self._request_reset()
        self.assertIn("recovery_unavailable", " ".join(log.output))
        self.assertTrue(accepted.content == refused.content)
        self.assertEqual(len(self._recovery_mails()), 1)
        self.assertEqual(Client().post("/choose-password/", reset).status_code, 400)

    def test_login_ends_recovery(self):
        """A later sign-in invalidates the outstanding proof at redemption."""
        person = self._verified()
        self._request_reset()
        reset = self._reset_payload(person)
        login = {key: self.fields[key] for key in ("username", "password")}
        self.assertEqual(Client().post(reverse("login"), login).status_code, 302)
        self.assertEqual(Client().post("/choose-password/", reset).status_code, 400)

    def test_limits_share_windows_and_refuse_on_store_failure(self):
        """IPv4 and mapped addresses share a limit. Each IPv6 /64 shares one window. Store failure refuses."""
        request = RequestFactory().post("/", HTTP_FLY_CLIENT_IP="192.0.2.1")
        with self.settings(INTEVIA_ACCOUNT_FLY=True):
            for _ in range(30):
                self.assertFalse(limited(request, "join"))
            request.META["HTTP_X_FORWARDED_FOR"] = "192.0.2.2"
            self.assertTrue(limited(request, "join"))
            request.META["HTTP_FLY_CLIENT_IP"] = "::ffff:192.0.2.1"
            self.assertTrue(limited(request, "join"))
            for host in range(30):
                request.META["HTTP_FLY_CLIENT_IP"] = f"2001:db8:0:1::{host:x}"
                self.assertFalse(limited(request, "join"))
            request.META["HTTP_FLY_CLIENT_IP"] = "2001:db8:0:1:ffff::1"
            self.assertTrue(limited(request, "join"))
            request.META["HTTP_FLY_CLIENT_IP"] = "2001:db8:0:2::1"
            self.assertFalse(limited(request, "join"))
            request.META["HTTP_FLY_CLIENT_IP"] = "192.0.2.2"
            self.assertFalse(limited(request, "join"))
            request.META["HTTP_FLY_CLIENT_IP"] = "192.0.2.1,192.0.2.2"
            self.assertTrue(limited(request, "join"))
        for index in range(30):
            request.META["HTTP_FLY_CLIENT_IP"] = f"192.0.2.{index}"
            self.assertFalse(limited(request, "join"))
        self.assertTrue(limited(request, "join"))
        for index in range(8):
            request.META["HTTP_FLY_CLIENT_IP"] = f"192.0.2.{index}"
            self.assertFalse(limited(request, "recover", account="MEADOW"))
        self.assertTrue(limited(request, "recover", account="meadow"))
        with patch("core.accounts.common.take", side_effect=DatabaseError):
            self.assertTrue(limited(request, "change"))

    def test_switches_and_local_walk(self):
        """Mail switched off does not stop a start: joining closes itself. Only the local walk may use HTTP links."""
        from intevia.account_settings import switches

        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(switches(), (False, False))
        with patch.dict("os.environ", INTEVIA_ACCOUNT_JOIN_ENABLED="off", INTEVIA_ACCOUNT_PAGES_ENABLED="on"):
            self.assertEqual(switches(), (True, False), "Mail switched off must not stop a start.")
            self.assertEqual(switches(sending=True), (True, False))
            self.assertEqual(switches(walk=True), (True, False))
        with patch.dict("os.environ", INTEVIA_ACCOUNT_JOIN_ENABLED="on", INTEVIA_ACCOUNT_PAGES_ENABLED="off"):
            with self.assertRaisesRegex(ImproperlyConfigured, "INTEVIA_ACCOUNT_JOIN_ENABLED"):
                switches(sending=True)
        with patch.dict("os.environ", INTEVIA_ACCOUNT_JOIN_ENABLED="on", INTEVIA_ACCOUNT_PAGES_ENABLED="on"):
            self.assertEqual(switches(), (True, True), "Mail switched off must not stop a start.")
            self.assertEqual(switches(sending=True), (True, True))
            self.assertEqual(switches(walk=True), (True, True))
        with self.settings(INTEVIA_ACCOUNT_PAGES_ENABLED=False):
            page = self.client.get(reverse("login"))
            self.assertNotContains(page, "Create an account")
            self.assertNotContains(page, "Forgotten your password?")
        with self.settings(INTEVIA_ACCOUNT_JOIN_ENABLED=False):
            page = self.client.get(reverse("login"))
            self.assertContains(page, "Forgotten your password?")
            self.assertNotContains(page, "Create an account")
            self.assertEqual(self.client.post("/join/", {}).status_code, 404)
        with self.settings(SETTINGS_MODULE="intevia.fly_settings", INTEVIA_EMAIL_BASE_URL="http://localhost:8000"):
            with self.assertRaises(MailRefused):
                account_link("account-confirm", "test")
            self.assertEqual(self.client.post("/join/", {}).status_code, 404)
        with self.settings(SETTINGS_MODULE="intevia.alpha_settings", INTEVIA_EMAIL_BASE_URL="http://localhost:8000"):
            self.assertContains(self.client.get(reverse("login")), "Create an account")
            self._opened()
            self.assertTrue("http://localhost:8000/join/confirm/#" in django_mail.outbox[-1].body)
            self.assertContains(self.client.get(reverse("f0-you")), 'href="/you/password/"')
            self.assertContains(self.client.get(reverse("shell")), 'href="/join/check/"')

    def test_change_session_failure_still_reports_the_write(self):
        """If session rotation fails the new password stands and the person sees how to return."""
        person = self._verified()
        self.assertNotContains(self.client.get(reverse("shell")), 'href="/join/check/"')
        change = self._new_password() | {"current": self.fields["password"]}
        with patch("core.accounts.passwords.update_session_auth_hash", side_effect=DatabaseError):
            result = self.client.post("/you/password/", change, follow=True)
        self.assertContains(result, "Your password was changed. Sign in again.")
        self.assertNotIn(SESSION_IDENTITY_KEY, self.client.session)
        person.refresh_from_db()
        self.assertTrue(person.credential.check_password(change["new_password"]))

    def test_a_failed_zone_question_leaves_the_page_its_transaction(self):
        """The closing banner asks for the reader's zone in its own savepoint: when that fails it says UTC and the page can still read."""
        from django.db import connection, transaction
        from django.template.loader import render_to_string
        from types import SimpleNamespace

        def broken(person):
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1/0")
        with transaction.atomic(), patch("core.event_hours.own_zone", side_effect=broken):
            banner = render_to_string("core/components/release_warning.html", {
                "request": SimpleNamespace(intevia_identity=SimpleNamespace(pk=1)), "fly_member": "m"})
            self.assertIn('data-zone="UTC"', banner)
            self.assertEqual(Identity.objects.filter(pk=0).count(), 0)
