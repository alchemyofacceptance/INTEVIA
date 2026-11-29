"""A trustee gets a verifiable answer when the connection fails during the save."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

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


class OperatorTransport:
    capabilities = SimpleNamespace(local_capture=False)

    def __init__(self, accepted):
        self.accepted = accepted
        self.messages = []

    def send_messages(self, messages):
        self.messages.extend(messages)
        return int(self.accepted)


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
        links = [a for a in page.select("a") if a["attrs"].get("href", "").startswith("mailto:")]
        self.assertEqual(len(links), 1, f"Opening a doubtful-save refusal should offer one support link; got {len(links)}.")
        link, = links
        self.assertNotIn("button", link["attrs"].get("class", "").split(),
                         f"Reading the support action should find a content link; got {link['attrs'].get('class')}.")
        target = urlsplit(link["attrs"]["href"])
        self.assertEqual(target.path, "board-support@example.invalid",
                         f"Contacting support should use the configured recipient; got {target.path}.")
        subject = parse_qs(target.query)
        self.assertEqual(set(subject), {"subject"}, f"The support link should carry only a safe subject; got {set(subject)}.")
        ref = str(response.context["reference"])
        self.assertEqual(subject["subject"], [("Vote result could not be confirmed" if unknown else
                                              "Vote result could not be recorded") + f" ({ref})"],
                         f"Contacting support should identify the outcome and public reference; got {subject}.")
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
        transport = OperatorTransport(True)
        with settlement_trial(), patch.object(recovery.mail, "backend", return_value=transport):
            for attempt in (1, 2):
                with doubtful_commit(saved=False):
                    response = submit()
                ref = self.contact(response, unknown=False)
                self.assertContains(response, "Support has been told.", status_code=503,
                                    msg_prefix=f"After acknowledged delivery, rollback attempt {attempt} should say support was told.")
        incident, = VoteResultIncident.objects.all()
        self.assertEqual((str(incident.reference), incident.acknowledged, incident.guard_class), (ref, True, "integrity"),
                         f"Recording the rollback should keep one acknowledged safe diagnostic; got {incident.reference}, {incident.acknowledged}, {incident.guard_class}.")
        self.assertEqual(len(transport.messages), 1, f"Retrying the same failed vote should alert once; sent {len(transport.messages)}.")
        message, = transport.messages
        self.assertNotIn(PRIVATE_ERROR, message.body + message.subject, "Alerting support should omit the failed request diagnostic; found private words.")
        self.assertEqual(settle(scope), [], "Refusing a rolled-back vote should leave no result; found a settlement.")

    def test_failed_operator_delivery_keeps_the_contact_link_without_claiming_notice(self):
        _, _, submit = self.open_form()
        with settlement_trial(), patch.object(recovery.mail, "backend", return_value=OperatorTransport(False)), doubtful_commit(saved=False):
            response = submit()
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
        transport = OperatorTransport(True)
        transport.capabilities = SimpleNamespace(local_capture=True)
        with patch.object(recovery.mail, "backend", return_value=transport):
            self.assertFalse(recovery.deliver(None),
                             "A local email capture should leave the operator unacknowledged; it claimed delivery.")
        self.assertEqual(transport.messages, [],
                         f"Local capture must not send an operator message; got {len(transport.messages)}.")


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

        with patch.object(cq, "answer", side_effect=closed_connection), patch.object(
                recovery.mail, "backend", return_value=OperatorTransport(False)):
            response = submit()
        self.assertEqual(response.status_code, 503,
                         f"After a closed connection the trustee should get the recovery page; got HTTP {response.status_code}.")
        self.contact(response, unknown=False)
        incidents = VoteResultIncident.objects.count()
        self.assertEqual(incidents, 1, f"A confirmed rollback should record one incident; found {incidents}.")



class IncidentMigrationTests(TransactionTestCase):
    def test_0141_refuses_to_discard_an_incident_and_reverses_cleanly_once_empty(self):
        from uuid import uuid4
        from django.db.migrations.executor import MigrationExecutor

        from tests.s015_0021_support import current_applied_core_head, restore_migration_targets

        prior = ("core", "0140_late_payment_restart")
        heads = current_applied_core_head(connection)
        self.addCleanup(restore_migration_targets, connection, heads)
        incident = VoteResultIncident.objects.create(reference=uuid4(), operation="ANSWER",
                                                     version=uuid4(), guard_class="database")
        with self.assertRaisesMessage(RuntimeError, "Operator incidents still exist"):
            MigrationExecutor(connection).migrate([prior])
        self.assertTrue(VoteResultIncident.objects.filter(pk=incident.pk).exists(),
                        "Reversing 0141 with an incident should preserve it; the stored incident disappeared.")
        incident.delete()
        try:
            MigrationExecutor(connection).migrate([prior])
            self.assertNotIn(VoteResultIncident._meta.db_table, connection.introspection.table_names(),
                             "Reversing an empty 0141 should remove its operational table; the table still exists.")
        finally:
            MigrationExecutor(connection).migrate(heads)
        self.assertEqual(VoteResultIncident.objects.count(), 0,
                         "Reapplying 0141 should create an empty incident register; a row was present.")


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
