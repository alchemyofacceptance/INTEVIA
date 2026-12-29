"""A trustee gets a verifiable answer when the connection fails during the save."""
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core import mail as django_mail
from django.db import IntegrityError, OperationalError, connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core.models import VoteResultIncident
from src.intevia.services import cq, discussion, vote_result_recovery as recovery
from tests.test_c500_decision_pages import address
from tests.test_c500_joint_settlement import joint_ready, settlement_trial
from tests.test_c500_policy_settlement import ready, settle
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


PRIVATE_ERROR = "unreleased wording in the simulated database diagnostic"


@contextmanager
def mail_server(accepted):
    """Django's backend is set as a mail server. Each message handed to it is kept, and is taken or refused."""
    messages = []

    def send(message, fail_silently=False):
        messages.append(message)
        return int(accepted)
    with override_settings(EMAIL_BACKEND=recovery.mail.SMTP), patch.object(recovery.mail.EmailMessage, "send", send):
        yield messages


@contextmanager
def doubtful_commit(*, saved):
    """Fail once at the outer commit after the genuine last answer and its effects are staged."""
    real_answer, real_commit = cq.answer, connection.commit
    attempted = []
    def answer(**kwargs):
        result = real_answer(**kwargs)
        attempted.append(result)
        return result
    def commit():
        if attempted:
            attempted.clear()
            if saved:
                real_commit()
                raise OperationalError(PRIVATE_ERROR)
            raise IntegrityError(PRIVATE_ERROR)
        return real_commit()
    with patch.object(cq, "answer", answer), patch.object(connection, "commit", commit):
        yield


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS,
                   INTEVIA_SUPPORT_ADDRESS="board-support@example.invalid")
class LostResponseTests(TransactionTestCase):
    def open_form(self, *, joint=False, leave_founder_out=False):
        if joint:
            _, scope, last, _, _ = joint_ready(self, edited=True)
        else:
            _, scope, last = ready(self, leave_founder_out=leave_founder_out)
        args = address(scope)
        client = signed_in(last["credential"].intevia_identity)
        page = client.get(reverse("discussion_topic", args=args) + "?ballot=answer")
        form = page.context["vote"]["ballot_form"]
        def submit():
            return client.post(form["url"], {"vote_command": form["token"], "choice": last["choice"]})
        return scope, client, submit

    def contact(self, response, *, unknown):
        page = problem_card(self, response, unknown)
        ref = str(response.context["reference"])
        links = [a for a in page.select("a") if urlsplit(a["attrs"].get("href", "")).path == reverse("support_ask")]
        self.assertEqual(len(links), 1, f"Opening a doubtful-save refusal should offer the form to Support once; got {len(links)}.")
        self.assertEqual(parse_qs(urlsplit(links[0]["attrs"]["href"]).query),
                         {"from": ["vote_confirm" if unknown else "vote"], "about": [ref]})
        # The form needs the same database that has just failed, so an email address stands beside it.
        email, = [a["attrs"]["href"] for a in page.select("a") if a["attrs"].get("href", "").startswith("mailto:")]
        target = urlsplit(email)
        self.assertEqual(target.path, "board-support@example.invalid",
                         f"Writing to Support should use the configured address; got {target.path}.")
        self.assertEqual(parse_qs(target.query), {"subject": [("Vote result could not be confirmed" if unknown else
                                                               "Vote result could not be recorded") + f" ({ref})"]},
                         "The email should carry the outcome and the reference in its subject, and nothing else.")
        self.assertContains(response, "If the form does not open, write to", count=1, status_code=503)
        self.assertContains(response, f"Support reference: {ref}", count=1, status_code=503,
                            msg_prefix="The page should show the reference that Support asks for.")
        for words in (PRIVATE_ERROR, "Two quotations", "Keep both quotations", "[#approval]"):
            self.assertNotContains(response, words, status_code=503, msg_prefix="The support notice must omit private diagnostics and wording.")
        return ref

    def test_committed_joint_result_is_recovered_on_a_fresh_connection(self):
        scope, client, submit = self.open_form(joint=True)
        before = discussion._rows("SELECT pg_backend_pid() AS pid")[0]["pid"]
        with settlement_trial(), doubtful_commit(saved=True):
            response = submit()
        after = discussion._rows("SELECT pg_backend_pid() AS pid")[0]["pid"]
        self.assertNotEqual(before, after, f"Checking a lost response should reconnect; both reads used backend {before}.")
        result, = settle(scope)
        expected = reverse("discussion_result", args=(*address(scope), result["act_uuid"]))
        self.assertEqual((response.status_code, response.get("Location")), (303, expected),
                         f"Recovering the saved joint vote should return its exact receipt; got {response.status_code} {response.get('Location')}.")
        self.assertContains(client.get(expected), "Keep both quotations", msg_prefix="The recovered receipt must show the actual approved words.")
        self.assertFalse(VoteResultIncident.objects.exists(), "Recovering a committed result should leave zero rollback incidents; found an incident.")

    def test_rollback_repeat_records_one_separate_acknowledged_incident(self):
        scope, _, submit = self.open_form()
        with settlement_trial(), mail_server(True) as messages:
            for attempt in (1, 2):
                with doubtful_commit(saved=False):
                    response = submit()
                ref = self.contact(response, unknown=False)
                self.assertContains(response, "Support has been told.", status_code=503,
                                    msg_prefix=f"After acknowledged delivery, rollback attempt {attempt} should say support was told.")
        incident, = VoteResultIncident.objects.all()
        self.assertEqual((str(incident.reference), incident.acknowledged, incident.guard_class), (ref, True, "integrity"),
                         f"Recording the rollback should keep one acknowledged safe diagnostic; got {incident.reference}, {incident.acknowledged}, {incident.guard_class}.")
        self.assertEqual(len(messages), 1, f"Retrying the same failed vote should alert once; sent {len(messages)}.")
        message, = messages
        self.assertEqual(message.to, ["board-support@example.invalid"], "The alert should go to the support address alone.")
        self.assertNotIn(PRIVATE_ERROR, message.body + message.subject, "Alerting support should omit the failed request diagnostic; found private words.")
        self.assertEqual(settle(scope), [], "Refusing a rolled-back vote should leave no result; found a settlement.")

    def test_failed_operator_delivery_keeps_the_contact_link_without_claiming_notice(self):
        _, _, submit = self.open_form()
        with settlement_trial(), mail_server(False) as messages, doubtful_commit(saved=False):
            response = submit()
        self.assertEqual(len(messages), 1, f"The alert should be tried once and refused; the mail server was handed {len(messages)}.")
        self.contact(response, unknown=False)
        self.assertNotContains(response, "Support has been told.", status_code=503,
                               msg_prefix="After a refused operator alert the rollback page must omit the acknowledgement.")
        self.assertFalse(VoteResultIncident.objects.get().acknowledged,
                         "A failed alert should leave a durable unacknowledged incident; the stored state claims delivery.")

    def test_unavailable_receipt_read_keeps_the_outcome_uncertain(self):
        _, _, submit = self.open_form()
        original = connection.close
        reconnect = connection.connect
        def cannot_connect():
            raise OperationalError(PRIVATE_ERROR)
        def disconnect():
            original()
            connection.connect = cannot_connect
        with settlement_trial(), doubtful_commit(saved=True):
            try:
                with patch.object(connection, "close", disconnect):
                    response = submit()
            finally:
                connection.connect = reconnect
        self.contact(response, unknown=True)
        self.assertContains(response, UNCERTAIN_WORDS, status_code=503,
                            msg_prefix="When the fresh lookup fails, the page must preserve uncertainty.")
        self.assertFalse(VoteResultIncident.objects.exists(), "An unreadable receipt should create no confirmed-rollback incident; found one.")


    def test_local_capture_cannot_acknowledge_an_operator_alert(self):
        # Django's test backend keeps every message and is no mail server: nobody is told, so nothing may be claimed.
        self.assertFalse(recovery.mail.delivers(), "The control: the test backend must not count as a mail server.")
        self.assertFalse(recovery.deliver(None),
                         "A local email capture should leave the operator unacknowledged; it claimed delivery.")
        self.assertEqual(django_mail.outbox, [],
                         f"Local capture must not send an operator message; got {len(django_mail.outbox)}.")


    def test_saved_answer_without_a_settlement_returns_to_the_open_vote(self):
        from tests import cq_authority_support as boards

        four = boards.ordinary(4, board=True)
        with patch.object(boards, "ordinary", return_value=four):
            scope, _, submit = self.open_form(leave_founder_out=True)
        with settlement_trial(), doubtful_commit(saved=True):
            response = submit()
        expected = reverse("discussion_topic", args=address(scope)) + "#vote"
        self.assertEqual((response.status_code, response.get("Location")), (303, expected),
                         f"Recovering a saved third answer of four should lead to the open vote; got {response.status_code} {response.get('Location')}.")
        self.assertEqual(settle(scope), [],
                         "Recovering an answer while one trustee has yet to vote should leave no settlement; found a result.")
        self.assertFalse(VoteResultIncident.objects.exists(),
                         "A saved third answer should leave no rollback incident; found an incident.")


    def test_already_closed_connection_returns_the_reader_to_the_recovery_page(self):
        _, client, submit = self.open_form()
        client.raise_request_exception = False

        def closed_connection(**kwargs):
            # Exercise Django's own translation of the adapter's closed-connection error.
            with connection.wrap_database_errors:
                raise connection.Database.InterfaceError(PRIVATE_ERROR)

        with patch.object(cq, "answer", side_effect=closed_connection), mail_server(False):
            response = submit()
        self.assertEqual(response.status_code, 503,
                         f"After a closed connection the trustee should get the recovery page; got HTTP {response.status_code}.")
        self.contact(response, unknown=False)
        incidents = VoteResultIncident.objects.count()
        self.assertEqual(incidents, 1, f"A confirmed rollback should record one incident; found {incidents}.")



UNCERTAIN_WORDS = (
    "INTEVIA lost contact with its database while saving your answer and could not check afterwards. "
    "Check the Topic before voting again."
)


def problem_card(case, response, unknown):
    page = Markup(response.content.decode())
    notice, = page.select("div", role="alert")
    expected = "warning" if unknown else "refusal"
    classes = set(notice["attrs"]["class"].split())
    case.assertEqual(classes, {"notice", expected},
                     f"Opening the problem page with unknown={unknown} should show {expected}, got {classes}.")
    return page
