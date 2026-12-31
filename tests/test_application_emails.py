from unittest.mock import patch
from uuid import UUID

from django.core import mail as django_mail
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.application_office import org_name
from email_foundation import mail
from email_foundation.models import AddressRecord
from src.intevia.services import application_notices as notices
from src.intevia.services import organism_role_service as roles
from src.intevia.services.clock import database_now
from tests import test_application_notice_delivery as existing


@override_settings(INTEVIA_EMAIL_BASE_URL="https://example.invalid")
class ApplicationEmailWordsTests(SimpleTestCase):
    def test_four_messages(self):
        """Each delivered notice uses its exact plain text and private application link."""
        org, app = UUID(int=1), UUID(int=2)
        name = "Fennimere Meadow Trust"
        applicant_path = reverse("my_application", args=[app])
        office_path = reverse("office_application", args=[org, app])
        for kind, status, subject, sentence, path in (
            ("SUBMITTED", "SUBMITTED", "Your INTEVIA application was sent",
             f"Your application to join {name} was sent.", applicant_path),
            ("OUTCOME", "ACCEPTED", "Your INTEVIA application was accepted",
             f"Your application to join {name} was accepted.", applicant_path),
            ("OUTCOME", "DECLINED", "Your INTEVIA application was declined",
             f"Your application to join {name} was declined.", applicant_path),
            ("NEW_APPLICATION", "SUBMITTED", "A new application to join your organisation",
             f"Someone has applied to join {name}.", office_path),
        ):
            with self.subTest(kind=kind, status=status), patch.object(notices, "connections") as db, patch.object(mail, "send") as send:
                cursor = db["default"].cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = ("reader@example.invalid", kind, status, org, app, name)
                notices._email_delivery(42, using="default")
                send.assert_called_once_with("reader@example.invalid", subject,
                    sentence + "\n\nSign in to INTEVIA to open the application:\nhttps://example.invalid" + path)

    def test_only_winning_dispatch_schedules(self):
        """One winning delivery schedules one post-commit callback; recall and replay schedule none."""
        with patch.object(notices, "connections") as db, patch.object(notices.transaction, "on_commit") as commit:
            cursor = db["default"].cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [("DELIVERED",), None, ("RECALLED",)]
            self.assertEqual(notices._dispatch(42, using="default"), "DELIVERED")
            self.assertIsNone(notices._dispatch(42, using="default"))
            self.assertEqual(notices._dispatch(43, using="default"), "RECALLED")
            commit.assert_called_once()

    def test_backend_did_not_accept(self):
        """A backend that accepts no message logs one safe failure line."""
        with patch.object(mail.EmailMessage, "send", return_value=0), self.assertLogs(mail.log, level="ERROR") as logs:
            self.assertFalse(mail.send_now("reader@example.invalid", "Subject", "Body"))
        self.assertEqual(logs.output, ["ERROR:intevia.account_mail:An email was not sent (BackendDidNotAccept)."])

    def test_no_matching_email_recipient(self):
        """Missing confirmed address or absent email-era submission marker means no mail."""
        with patch.object(notices, "connections") as db, patch.object(mail, "send") as send:
            cursor = db["default"].cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = None
            notices._email_delivery(42, using="default")
            send.assert_not_called()


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   INTEVIA_EMAIL_BASE_URL="https://example.invalid")
class ApplicationEmailDeliveryTests(TransactionTestCase):
    _start = existing.ApplicationNoticeTests._start
    _new_person = existing.ApplicationNoticeTests._new_person
    _fields = existing.ApplicationNoticeTests._fields
    _submission = existing.ApplicationNoticeTests._submission
    _claim = existing.ApplicationNoticeTests._claim
    _decide = existing.ApplicationNoticeTests._decide
    _appoint_another = existing.ApplicationNoticeTests._appoint_another

    def confirm(self, person, address):
        AddressRecord.objects.update_or_create(identity=person, defaults={
            "verified_address": address, "verified_at": database_now()})

    def empty_inbox(self):
        django_mail.get_connection()
        django_mail.outbox.clear()

    def submitted(self):
        self._start(pause=False)
        self.confirm(self.person, "applicant@example.invalid")
        self.confirm(self.founder, "office@example.invalid")
        self.empty_inbox()
        command = self._submission(self.person)
        key = self.service.submit_application(command).application_uuid
        return command, key

    def assert_messages(self, expected, command):
        self.assertCountEqual([(m.to, m.subject) for m in django_mail.outbox], expected)
        for message in django_mail.outbox:
            self.assertNotIn(command.answer, message.body)
            self.assertNotIn(self.founder.display_name, message.body)
            self.assertIn(org_name(self.owner.organism_id), message.body)

    def test_sent_and_officers(self):
        """The applicant and each Coordinator entitled to act receive their own submission email."""
        self._start(pause=False)
        peer, _, _ = self._appoint_another()
        stranger = self._new_person()
        for person, address in ((self.person, "applicant@example.invalid"),
                                (self.founder, "office@example.invalid"),
                                (peer, "peer@example.invalid"), (stranger, "other@example.invalid")):
            self.confirm(person, address)
        self.empty_inbox()
        command = self._submission(self.person)
        key = self.service.submit_application(command).application_uuid
        self.assert_messages([
            (["applicant@example.invalid"], "Your INTEVIA application was sent"),
            (["office@example.invalid"], "A new application to join your organisation"),
            (["peer@example.invalid"], "A new application to join your organisation")], command)
        for message in django_mail.outbox:
            path = (reverse("my_application", args=[key]) if message.to == ["applicant@example.invalid"]
                    else reverse("office_application", args=[self.owner.organism_id, key]))
            self.assertTrue(message.body.endswith(mail.banner.plain_body("https://example.invalid" + path)))

    def test_acceptance(self):
        """An acceptance sends only one outcome email to the applicant, not a second welcome."""
        command, key = self.submitted()
        self.empty_inbox()
        self._claim(key)
        self._decide(key, "ACCEPT")
        self.assert_messages([(["applicant@example.invalid"], "Your INTEVIA application was accepted")], command)

    def test_decline(self):
        """A decline sends only the applicant the decision email."""
        command, key = self.submitted()
        self.empty_inbox()
        self._claim(key)
        self._decide(key, "DECLINE")
        self.assert_messages([(["applicant@example.invalid"], "Your INTEVIA application was declined")], command)

    def test_repeat(self):
        """Replayed submission and repeated notice drains send no second email."""
        command, key = self.submitted()
        self.assertEqual(len(django_mail.outbox), 2)
        self.service.submit_application(command)
        notices.deliver_pending(key)
        self.assertEqual(len(django_mail.outbox), 2)

    def test_unconfirmed_address(self):
        """A proposed inbox is not a confirmed address and receives no email."""
        self._start(pause=False)
        AddressRecord.objects.update_or_create(identity=self.person, defaults={"pending_address": "pending@example.invalid"})
        self.confirm(self.founder, "office@example.invalid")
        self.empty_inbox()
        command = self._submission(self.person)
        self.service.submit_application(command)
        self.assert_messages([(["office@example.invalid"], "A new application to join your organisation")], command)

    def test_lost_office(self):
        """An officer who loses office before delivery receives no new-application email."""
        self._start(pause=True)
        peer, offices, assignment = self._appoint_another()
        self.confirm(self.person, "applicant@example.invalid")
        self.confirm(self.founder, "office@example.invalid")
        self.confirm(peer, "peer@example.invalid")
        self.empty_inbox()
        command = self._submission(self.person)
        key = self.service.submit_application(command).application_uuid
        offices.transition_assignment(roles.TransitionAssignmentCommand(
            **self._fields(peer), assignment_uuid=assignment, action="END", resulting_state="ENDED"))
        self.resume()
        notices.deliver_pending(key)
        self.assert_messages([
            (["office@example.invalid"], "A new application to join your organisation"),
            (["applicant@example.invalid"], "Your INTEVIA application was sent")], command)

    def test_mail_failure(self):
        """A mail-server exception leaves the committed application and receipt standing, without a retry."""
        self._start(pause=False)
        self.confirm(self.person, "applicant@example.invalid")
        self.empty_inbox()
        command = self._submission(self.person)
        with self.assertLogs(mail.log, level="ERROR") as logs, patch.object(
                mail.EmailMessage, "send", side_effect=RuntimeError("applicant@example.invalid")) as send:
            key = self.service.submit_application(command).application_uuid
            notices.deliver_pending(key)
            send.assert_called_once()
        self.assertEqual(logs.output, ["ERROR:intevia.account_mail:An email was not sent (RuntimeError)."])
        self.assertTrue(models.Application.objects.filter(application_uuid=key).exists())
        self.assertTrue(models.ApplicationNoticeDispatch.objects.filter(
            recipient__event__application_lineage__application__application_uuid=key,
            recipient__kind="SUBMITTED", disposition="DELIVERED").exists())
