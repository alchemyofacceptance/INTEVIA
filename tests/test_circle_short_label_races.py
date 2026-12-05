"""Two real Coordinators compete for a single short label at the organisation lock."""

from concurrent.futures import Future
from threading import Thread
from time import monotonic

from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services.circle_birth_messages import BirthRefused
from tests import test_sr_office_actions
from tests.test_circle_short_labels import request


def compete(payload, started, outcome):
    try:
        with connection.cursor() as cur:
            cur.execute("SET statement_timeout = '8s'")
            cur.execute("SET lock_timeout = '6s'")
            cur.execute("SET idle_in_transaction_session_timeout = '12s'")
            cur.execute("SELECT pg_backend_pid()")
            started.set_result(cur.fetchone()[0])
        try:
            result = circles.form(**payload)
        except BirthRefused as denial:
            outcome.set_result((denial.code, denial.suggestion))
        else:
            outcome.set_result(("born", result.circle_uuid))
    except BaseException as error:
        if not started.done():
            started.set_exception(error)
        outcome.set_exception(error)
    finally:
        connections.close_all()


class LabelRaces(TransactionTestCase):
    def contest(self, rollback):
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        office = models.ContextualRoleAssignment.objects.get(
            membership=fx.founder_member, role_definition__code="COORDINATOR", circle__isnull=True)
        member, _ = fx._appoint(office.role_definition, fx._member())
        first = request(fx.organism, fx.actor, "Finance", "Finance Committee")
        second = request(fx.organism, member.identity, "finance", "Finance Grants")
        ready, result = Future(), Future()
        thread = Thread(target=compete, args=(second, ready, result), daemon=True)
        try:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '8s'")
                cur.execute("SET LOCAL lock_timeout = '6s'")
                cur.execute("SET LOCAL idle_in_transaction_session_timeout = '12s'")
                circles.form(**first)
                thread.start()
                peer = ready.result(timeout=4)
                end = monotonic() + 4
                while monotonic() < end:
                    cur.execute("SELECT pg_backend_pid() = ANY(pg_catalog.pg_blocking_pids(%s))", [peer])
                    if cur.fetchone()[0]:
                        break
                    if result.done():
                        result.result()
                        self.fail("The competing writer finished without waiting for this organisation.")
                else:
                    self.fail("PostgreSQL did not report the two birth transactions competing.")
                # The waiting statement must be the registered owner lock, not an index wait.
                cur.execute("SELECT pg_stat_clear_snapshot()")
                cur.execute("SELECT query FROM pg_catalog.pg_stat_activity WHERE pid=%s", [peer])
                self.assertIn("s015_lock_organisms", cur.fetchone()[0],
                              "The second Coordinator must wait at the registered organisation lock.")
                if rollback:
                    transaction.set_rollback(True)
        finally:
            # Exiting the outer transaction always releases the lock before joining.
            if thread.ident is not None:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive(), "The competing birth session must finish and close.")
        outcome = result.result(timeout=1)
        winner = second if rollback else first
        expected = ("born", second["circle_uuid"]) if rollback else ("R53", "Finance-Grants")
        self.assertEqual(outcome, expected, "The waiting birth must use the committed namespace.")
        self.assertEqual(list(models.CircleBirthDescription.objects.filter(
            circle__parent_organism=fx.organism).values_list("circle__circle_uuid", "short_label")),
            [(winner["circle_uuid"], winner["short_label"])],
            "Only the winning Coordinator’s birth and exact short label may remain.")
        self.assertEqual(models.Circle.objects.filter(parent_organism=fx.organism, kind="GENERIC").count(),
                         1, "No losing Circle anchor may remain.")

    def test_commit(self):
        """L13: a competing birth sees the first Coordinator’s commit before checking its label."""
        self.contest(False)

    def test_release(self):
        """L14: a rolled-back birth releases the short label to the waiting Coordinator."""
        self.contest(True)

    test_commit.ISOLATION_FULL_CAPTURE = True
    test_release.ISOLATION_FULL_CAPTURE = True
