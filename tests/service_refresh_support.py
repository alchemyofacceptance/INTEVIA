"""Observe a real custody wait and the opposite lock order on two PostgreSQL sessions."""

import json
from collections import namedtuple
from concurrent.futures import Future
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic
from uuid import UUID, uuid4

from django.db import OperationalError, connection, connections, transaction

from core import models
from src.intevia.services import committee_refresh, service_work_entry
from tests import service_work_support as work


BUSY = (
    "We could not finish that step. Another change is in progress. "
    "Your request made no change. Wait a moment, then try again."
)
WATCH = 8
LIMITS = (0, 5000, 300)


def rows(sql, args=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchall()


def scalar(sql, args=()):
    ((value,),) = rows(sql, args)
    return value


def limits():
    return rows(
        """SELECT pg_backend_pid(), current_setting('lock_timeout'),
                  current_setting('statement_timeout')"""
    )[0]


def set_limits(lock, statement):
    rows(
        """SELECT set_config('lock_timeout', %s, false),
                  set_config('statement_timeout', %s, false)""",
        [lock, statement],
    )


@contextmanager
def caller_limit(case, ms):
    case.assertTrue(connection.get_autocommit(), "The product must own the real commit.")
    pid, lock, statement = limits()
    try:
        set_limits(f"{ms}ms", "6s")
        expected = limits()
        case.assertEqual(expected[0], pid, "The caller must keep its own connection.")
        case.assertEqual(lock_ms(), ms, "The requested starting limit was not installed.")
        yield pid
        case.assertTrue(connection.get_autocommit(), "The command left its transaction open.")
        case.assertEqual(limits(), expected, "The command changed the caller's session or limits.")
    finally:
        set_limits(lock, statement)


def lock_ms():
    return scalar("SELECT setting::int FROM pg_catalog.pg_settings WHERE name='lock_timeout'")


class Blocker:
    def __init__(self, client, activity, owner=None):
        self.client = client
        self.activity = activity
        self.owner = owner
        self.ready = Future()
        self.finished = Future()
        self.release = Event()
        self.probe = Event()
        self.proof = Future()
        self.conflicts = []

    def observe_wait(self, deadline):
        # The other backend must be waiting for this transaction. Use the
        # server's wait start to exclude the command's preparation time.
        while monotonic() < deadline and not self.release.is_set():
            age = scalar(
                """SELECT max(extract(epoch FROM clock_timestamp() - waitstart))
                     FROM pg_catalog.pg_locks
                    WHERE pid = %s AND NOT granted AND locktype = 'transactionid'
                      AND pg_backend_pid() = ANY(pg_catalog.pg_blocking_pids(%s))""",
                [self.client, self.client],
            )
            if age is not None:
                self.proof.set_result(monotonic() - float(age))
                return
            self.release.wait(0.01)

    def probe_activity(self, deadline):
        while not self.probe.is_set():
            if self.release.wait(0.01) or monotonic() >= deadline:
                return
        # Roll back only this conflicting probe. Keep the owner locked.
        try:
            with transaction.atomic():
                models.ServiceActivity.objects.select_for_update(nowait=True).get(pk=self.activity)
        except OperationalError as error:
            if getattr(error.__cause__, "sqlstate", None) != "55P03":
                raise
            self.proof.set_result(True)
        else:
            raise AssertionError("The worker did not have the exact Activity locked before the organisation.")

    def hold(self):
        # Resolve Django's connection proxy here, in the peer thread.
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '3s'")
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                    cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '12s'")
                if self.owner is None:
                    models.ServiceActivity.objects.select_for_update().get(pk=self.activity)
                else:
                    models.LivingOrganism.objects.select_for_update().get(pk=self.owner)
                deadline = monotonic() + WATCH
                self.ready.set_result(scalar("SELECT pg_backend_pid()"))
                if self.owner is None:
                    self.observe_wait(deadline)
                else:
                    self.probe_activity(deadline)
                if not self.release.wait(max(0, deadline - monotonic())) or monotonic() >= deadline:
                    raise AssertionError("The lock watchdog had to free the peer before the command finished.")
                # A lost session or an idle timeout cannot count as a live hold.
                if scalar("SELECT pg_backend_pid()") != self.ready.result():
                    raise AssertionError("The peer lost its transaction during the command.")
        finally:
            connections.close_all()

    def run(self):
        try:
            self.hold()
        except BaseException as error:
            for future in (self.ready, self.proof, self.finished):
                if not future.done():
                    future.set_exception(error)
        else:
            self.finished.set_result(True)

    def trace_owner(self, execute, sql, params, many, context):
        # Forward the original statement once, with its original parameters.
        statement = str(sql).upper()
        if "CORE_LIVINGORGANISM" in statement and "FOR UPDATE" in statement:
            self.probe.set()
            self.proof.result(timeout=WATCH)
            try:
                return execute(sql, params, many, context)
            except OperationalError as error:
                self.conflicts.append(("NOWAIT" in statement, error))
                raise
        return execute(sql, params, many, context)


@contextmanager
def holding(case, client, activity, *, owner=None):
    peer = Blocker(client, activity, owner)
    thread = Thread(target=peer.run, name="service-refresh-peer", daemon=True)
    thread.start()
    try:
        other = peer.ready.result(timeout=WATCH)
        case.assertNotEqual(other, client, "The lock must belong to a different PostgreSQL session.")
        yield peer
        case.assertFalse(peer.finished.done(), "The peer stopped holding the row before the outcome.")
        case.assertTrue(peer.proof.done(), "PostgreSQL did not confirm the expected row conflict.")
        peer.proof.result()
    finally:
        peer.release.set()
        thread.join(timeout=WATCH + 1)
        case.assertFalse(thread.is_alive(), "The peer did not release its locks and close its connection.")
        peer.finished.result()


Receipt = namedtuple(
    "Receipt", "predecessor holder office place effective cause mandate board target clause",
)


def custody(activity):
    return {
        row[0]: Receipt(*row[1:])
        for row in rows(
            """SELECT receipt, predecessor, holder, office, place, effective_at,
                      cause::text, mandate, board_circle, board_target::text, clause::text
                 FROM public.core_cmtcustody WHERE activity = %s""",
            [activity],
        )
    }


def snapshot():
    # Keep the compared records out of assertion output.
    result = work.records()
    for table in (
        "core_organismmembership", "core_circleparticipation", "core_circleparticipationend",
        "core_circlestateevent", "core_contextualroleassignment",
        "core_contextualroleassignmentstateevent", "core_cqact", "core_electvacancy",
        "core_cmtcomposition", "core_cmtcustody", "cmt_refresh_batch",
    ):
        result[table] = rows(f"SELECT to_jsonb(t)::text FROM public.{table} t ORDER BY 1")
    return result


class RefreshChecks(work.WorkChecks):
    def assigned(self, scope, officer, worker, *, basis=None, place=None):
        # The founder already published the Article. The Chair, who may
        # be someone else, still has to qualify for each work action.
        start = work.opening(officer, work.publication(self.founder), basis=basis)
        self.allowed(scope, start)
        self.allowed(scope, work.offer(officer, start.activity_id, worker, basis=place))
        return start.activity_id

    def ready_work(self, office=None):
        self.key = uuid4()
        self.pk = models.ServiceActivity.objects.get(activity_id=self.activity, state="in_progress").pk
        self.before = custody(self.pk)
        self.head = UUID(str(self.delegation))
        self.assertEqual(len(self.before), 2, "The binding must have exactly one voted successor.")
        self.assertIn(self.head, self.before, "The handover vote must identify the current receipt.")
        head = self.before[self.head]
        first = head.predecessor
        self.assertIn(first, self.before, "The handover must follow the original binding.")
        original = self.before[first]
        self.assertEqual((original.predecessor, original.holder), (None, self.chair.pk), "Work must start with this Chair.")
        self.chair_office = original.office
        self.assertIsNotNone(self.chair_office, "A later return must identify a real Chair's office.")
        self.assertEqual(
            (head.holder, head.office, head.place), (self.worker.pk, office, None if office is not None else self.seat.pk),
            "The work must be with the departing officer or trustee before the lock is taken.",
        )
        self.assertEqual(
            head.board, None if office is not None else self.seat.circle_id,
            "The receipt must belong to the refresh path under test.",
        )
        self.assertFalse(
            models.CircleParticipationEnd.objects.filter(participation=self.seat).exists(),
            "The worker must still hold the place at the start.",
        )
        self.no_batch()

    def no_batch(self):
        self.assertFalse(
            scalar("SELECT EXISTS (SELECT FROM public.cmt_refresh_batch)"),
            "A deferred custody batch was left behind.",
        )

    def unchanged_records(self, before):
        after = snapshot()
        for table, records in before.items():
            self.assertTrue(after[table] == records, f"The refused request changed {table}.")
        self.no_batch()

    def successor(self, result):
        ends = models.CircleParticipationEnd.objects.filter(participation=self.seat)
        self.assertEqual(ends.count(), 1, "The worker's place must end exactly once.")
        end = ends.get()
        self.check_source(result, end)
        chain = custody(self.pk)
        self.assertEqual(len(chain), 3, "Exactly one return must follow the two voted receipts.")
        self.assertTrue(
            all(chain.get(key) == value for key, value in self.before.items()),
            "The return must preserve both earlier receipts.",
        )
        (new,) = chain.keys() - self.before.keys()
        row = chain[new]
        self.assertEqual(
            (row.predecessor, row.holder, row.office, row.place, row.effective),
            (self.head, self.chair.pk, self.chair_office, None, end.effective_at),
            "The same Chair must regain this worker's custody at the effective end of the place.",
        )
        self.assertEqual(json.loads(row.cause), self.cause, "The return cites the wrong ending.")
        head = self.before[self.head]
        self.assertEqual(
            (row.mandate, row.board, row.target, row.clause),
            (head.mandate, head.board, head.target, head.clause),
            "The handover changed the governing mandate, Board target or return clause.",
        )
        self.no_batch()

    def pending_return(self):
        keys = rows(
            """SELECT jsonb_object_keys(touches) FROM public.cmt_refresh_batch
                WHERE action_xid=pg_current_xact_id()"""
        )
        head = self.before[self.head]
        expected = (str(head.mandate),) if head.board is None else (str(self.activity), "BOARD_WORK")
        targets = set()
        for key, in keys:
            identifier, _cut, *kind = json.loads(key)
            targets.add((identifier, *kind))
        self.assertIn(expected, targets, "The batch does not include the required mandate or Board Activity.")
        self.assertEqual(custody(self.pk), self.before, "The return ran before its deferred drain.")

    def check_blocked_departure(self):
        before = snapshot()
        for ms in LIMITS:
            with caller_limit(self, ms) as pid:
                with holding(self, pid, self.pk) as peer:
                    with self.assertRaises(
                        self.refusal, msg="The departure reported success while its handover was blocked.",
                    ) as caught:
                        self.depart()
                    returned = monotonic()
                    self.assertEqual(str(caught.exception), BUSY, "The member needs the exact busy advice.")
                    self.assertTrue(connection.get_autocommit(), "The refusal preceded transaction cleanup.")
                    self.assertTrue(
                        caught.exception.__suppress_context__, "The member could receive a driver diagnostic.",
                    )
                    if self.before[self.head].board is not None:
                        self.assertEqual(
                            caught.exception.code, "CMT_REFRESH_BUSY", "The vote handler lost the busy code.",
                        )
                    error = caught.exception.__context__
                    self.assertIsInstance(error, OperationalError, "The refusal did not follow a database wait.")
                    driver = error.__cause__
                    self.assertEqual(driver.sqlstate, "55P03", "Only a real lock timeout proves this bound.")
                    self.assertEqual(
                        (driver.diag.message_primary, driver.diag.constraint_name),
                        ("CMT_REFRESH_BUSY", "cmt_flush"),
                        "The conflict must be in the deferred drain, not an earlier command lock.",
                    )
                    self.assertTrue(peer.proof.done(), "The peer never saw this caller waiting on its lock.")
                    elapsed = returned - peer.proof.result()
                    # A band around one observed row wait, not a budget for
                    # creating the fixture or preparing the whole command.
                    low, high = (0.18, 0.85) if ms == 300 else (0.8, 1.85)
                    self.assertTrue(
                        low <= elapsed < high,
                        f"With {ms} ms on entry the observed wait was {elapsed:.3f} s. "
                        "Check the tighter caller limit and the one-second ceiling.",
                    )
                    self.unchanged_records(before)
            self.unchanged_records(before)
        # Only the person initiates the retry. Same command, same key.
        with caller_limit(self, 5000):
            result = self.depart()
        self.successor(result)
        for table, records in work.records().items():
            self.assertTrue(records == before[table], f"The return rewrote {table}.")

    def check_live_limits(self):
        before = snapshot()
        for ms in LIMITS:
            old = limits()
            with transaction.atomic():
                rows("SELECT set_config('lock_timeout', %s, true)", [f"{ms}ms"])
                self.assertEqual(lock_ms(), ms, "The local starting limit is wrong.")
                result = self.depart()
                with connection.cursor() as cursor:
                    cursor.execute("SET CONSTRAINTS zz_cmt_change IMMEDIATE")
                    self.pending_return()
                    cursor.execute("SET CONSTRAINTS cmt_flush IMMEDIATE")
                self.assertEqual(lock_ms(), ms, "The drain left a different limit for the next statement.")
                self.successor(result)
                transaction.set_rollback(True)
            self.assertEqual(limits(), old, "The rehearsal changed the original connection's limits.")
            self.unchanged_records(before)

    def check_opposite_order(self):
        request = work.submission(self.worker, self.activity)
        before = snapshot()
        with caller_limit(self, 5000) as pid:
            with holding(self, pid, self.pk, owner=self.owner.pk) as peer:
                with connection.execute_wrapper(peer.trace_owner):
                    with self.assertRaises(
                        service_work_entry.ServiceWorkRefused,
                        msg="Submission must give way to an organisation change already in progress.",
                    ) as caught:
                        service_work_entry.perform_service_work(scope=self.scope, command=request)
                self.assertEqual(str(caught.exception), BUSY, "The worker needs the same safe busy advice.")
                self.assertIsNone(caught.exception.__context__, "The service response exposed a driver failure.")
                self.assertEqual(len(peer.conflicts), 1, "Exactly one organisation lock must refuse submission.")
                nowait, error = peer.conflicts[0]
                self.assertTrue(nowait, "The worker waited for the organisation while holding its Activity.")
                self.assertEqual(error.__cause__.sqlstate, "55P03", "The owner lock did not refuse the writer.")
                self.assertTrue(connection.get_autocommit(), "The refused submission left a transaction open.")
                self.assertFalse(
                    committee_refresh.rolled_back(error),
                    "An ordinary organisation lock was misidentified as a failed custody drain.",
                )
                self.unchanged_records(before)
        with caller_limit(self, 5000):
            done = self.allowed(self.scope, request)
        self.assertEqual(
            list(models.ServiceWorkSubmission.objects.filter(activity_id=self.pk).values_list(
                "pk", "submitted_by_id", "transition_id",
            )),
            [(done.work_submission_id, self.worker.pk, done.transition_id)],
            "The same request must record just this worker's submission on retry.",
        )
        self.assertEqual(
            models.ServiceActivityTransition.objects.count(), len(before["ServiceActivityTransition"]) + 1,
            "The retry must add just one transition.",
        )
        self.assertEqual(custody(self.pk), self.before, "A submission moved the work to another person.")
        self.no_batch()
