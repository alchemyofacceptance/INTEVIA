"""Direction 136, box 3: room to finish. The approved window holds the release's own limits, and the wait for the login has one limit from start to end. Offline."""

import os
import re
import sys
import threading
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from intevia import fly_database, fly_migrate, fly_process
from tests import test_fly_windows as base

r, w = base.r, base.w


def window(t, kind, **phases):
    """A sample window that gives every limit its due, but for the phases named here."""
    held = dict.fromkeys(w.PHASES, 80) | w.LIMITS[kind] | phases
    env = base.settings(t, kind, sum(held.values()) + 40)
    base.change(env, "BACKUP_WINDOWS", **{kind: held})
    return env


def refusal(kind, gives, to, needs):
    return (f"Production release not started. The approved window is too short for {kind}. It gives {gives} seconds "
            f"{to}. The release needs {needs} seconds. Nothing was changed. Approve a longer window and start again.")


class RoomToFinishTests(SimpleTestCase):
    def refused(self, env, t):
        with self.assertRaises(SystemExit) as refused:
            w.admission(env, t-2000)
        return str(refused.exception)

    def test_a_migration_window_too_short_is_refused_before_anything_closes_with_the_seconds_needed(self):
        """TAR-1: Astra's case. A window giving a migration 80 seconds was admitted. It is now refused at admission, in plain words with the seconds needed; a window that holds every limit is admitted."""
        t = base.stamp(16, 14, 10)
        self.assertEqual(self.refused(window(t, "migration", forward=80), t), refusal(
            "a migration", 80, "to send the login, check it, migrate and see the end", 1500))
        slot = w.admission(window(t, "migration"), t-2000)
        self.assertEqual((slot["phases"]["forward"], slot["phases"]["cleanup"], slot["D"], slot["cutoff"]),
                         (1500, 450, 2390, t+300))

    def test_a_window_too_short_for_closing_down_is_refused_with_the_seconds_needed(self):
        """TAR-1: direction 147. A release could outlast its window while it removed its Machine and retired its login. A window that gives closing down less than its limit is now refused at admission."""
        t = base.stamp(16, 14, 10)
        self.assertEqual(self.refused(window(t, "migration", cleanup=80), t), refusal(
            "a migration", 80, "to remove the release Machine and retire its login", 450))
        self.assertEqual(self.refused(window(t, "code", cleanup=449), t), refusal(
            "a release without a migration", 449, "to remove the release Machine and retire its login", 450))

    def test_a_release_without_a_migration_has_its_own_limit_and_stops_if_it_finds_a_migration(self):
        """TAR-1: direction 147. A code-only window is held to its own limit, and a release that finds a migration under a code-only window stops before anything is sent."""
        t = base.stamp(16, 14, 10)
        self.assertEqual(self.refused(window(t, "code", forward=80), t), refusal(
            "a release without a migration", 80, "to send the login, check it and see the end", 335))
        slot = w.admission(window(t, "code"), t-2000)
        self.assertEqual((slot["phases"]["forward"], slot["D"]), (335, 1225))
        record = dict(slot=slot, tested_schema="core_0200")
        r.code_only_holds_no_migration(record, "core_0200")
        with self.assertRaisesRegex(SystemExit, "holds a migration.*Nothing was sent and the site remains open"):
            r.code_only_holds_no_migration(record, "core_0196")
        r.code_only_holds_no_migration(dict(record, slot=dict(slot, kind="migration")), "core_0196")

    def test_the_window_is_held_to_the_very_limit_the_release_keeps(self):
        """TAR-1: one figure. The limit the window is held to is the runner's own wait, and it holds the receiver's three limits and one look for the end."""
        self.assertEqual(r.FORWARD_SECONDS, w.FORWARD)
        look = 15 + 3  # One read of the Machine and the pause before it (ops/fly/release.py).
        self.assertGreaterEqual(w.FORWARD, fly_migrate.RECEIVE_SECONDS + fly_migrate.CHECK_SECONDS
                                + fly_migrate.MIGRATE_SECONDS + look)
        self.assertLess(fly_migrate.DELIVER_SECONDS, 40)

    def test_a_login_that_dribbles_in_is_refused_once_the_whole_wait_has_passed(self):
        """TAR-1: Astra's case. Each wait on the socket was short, so a login arriving a byte at a time could outlast the limit. The whole wait now has one limit."""
        clock = [1000.0]
        waits = []

        def recv(size):
            clock[0] += 9  # Each byte arrives inside the ten seconds allowed to a single wait.
            return b"x"

        conn = Mock(recv=recv)
        conn.settimeout.side_effect = waits.append
        conn.__enter__ = lambda self: self
        conn.__exit__ = lambda self, *a: False
        server = Mock()
        server.accept.return_value = (conn, None)
        server.__enter__ = lambda self: self
        server.__exit__ = lambda self, *a: False
        sockets = Mock(AF_UNIX=1)
        sockets.socket.return_value = server
        with patch.object(fly_migrate, "socket", sockets), patch.object(fly_migrate.os, "umask"), \
                patch.object(fly_migrate.os, "unlink"), \
                patch.object(fly_migrate.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(TimeoutError, "did not arrive within the limit"):
                fly_migrate.receive()
        self.assertEqual(server.settimeout.call_args.args, (fly_migrate.RECEIVE_SECONDS,))
        self.assertEqual(len(waits), 14)  # 13 bytes in 117 seconds, then a last wait of the 3 seconds left.
        self.assertEqual((waits[0], waits[-1]), (10, 3))
        conn.sendall.assert_not_called()

    def test_a_migration_in_another_app_stops_a_release_without_a_migration_before_anything_closes(self):
        """TAR-1: direction 165. The check before closing compared core alone, so a migration in another app passed it and ran in a window sized for none. What the website reports now holds every app."""
        t = base.stamp(16, 14, 10)
        record = dict(slot=w.admission(window(t, "code"), t-2000))
        core = ("core", "0205_intevias_own_circles_can_open")
        serving = fly_process.schema_evidence([core, ("auth", "0012_alter_user_first_name_max_length")])
        tested = fly_process.schema_evidence([("auth", "0013_a_new_one"), core])
        self.assertTrue(re.fullmatch(r.HEAD, serving))
        self.assertEqual(serving.split(",")[0], tested.split(",")[0], "Core is the same in both.")
        with self.assertRaisesRegex(SystemExit, "holds a migration.*Nothing was sent and the site remains open"):
            r.code_only_holds_no_migration(dict(record, tested_schema=tested), serving)
        r.code_only_holds_no_migration(dict(record, tested_schema=serving), serving)
        # An image from before this change reports core alone. It cannot show the other apps, so it is refused too.
        with self.assertRaisesRegex(SystemExit, "holds a migration"):
            r.code_only_holds_no_migration(dict(record, tested_schema=serving), core[1])

    def test_a_release_without_a_migration_migrates_nothing_and_reads_the_plan_within_its_own_limit(self):
        """TAR-1: direction 165. Told the release holds no migration, the release Machine runs no migration: it reads the plan across every app, with its own limit, and the runner's wait holds exactly that."""
        selected = fly_database.target("test")
        env = dict(selected.connection, FLY_APP_NAME="intevia-alpha-release-test", FLY_REGION="lhr", PATH=".",
                   INTEVIA_DATABASE_TARGET=selected.binding, INTEVIA_POSTGRES_USER="migrate_5")
        env[fly_migrate.KIND] = "code"
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["runner"]), \
                patch.object(fly_migrate, "receive", return_value="synthetic") as receive, \
                patch.object(fly_migrate.subprocess, "run") as run:
            fly_migrate.main()
            self.assertEqual([call.args[0][1] for call in run.call_args_list], ["-c", "-c"])
            self.assertEqual((run.call_args.args[0][2], run.call_args.kwargs["timeout"]),
                             (fly_migrate.PLAN, fly_migrate.PLAN_SECONDS))
            with patch.dict(os.environ, {fly_migrate.KIND: "other"}), \
                    self.assertRaisesRegex(SystemExit, "Unknown kind of release"):
                fly_migrate.main()
            self.assertEqual(receive.call_count, 1)
        compile(fly_migrate.PLAN, "plan", "exec")
        self.assertEqual(r.RELEASE_KIND, fly_migrate.KIND)
        self.assertEqual(w.CODE_FORWARD, fly_migrate.RECEIVE_SECONDS + fly_migrate.CHECK_SECONDS
                         + fly_migrate.PLAN_SECONDS + 25)

    def test_a_closing_call_that_never_finishes_is_given_up_at_its_limit(self):
        """TAR-1: Alpha-9's case, direction 165. A call to Fly whose answer kept arriving could outlast the 15 seconds that only ended a silence, and closing down could outlast its window. Each call now has an end."""
        stuck = threading.Event()
        try:
            with self.assertRaisesRegex(TimeoutError, "did not finish answering within 0.05 seconds"):
                r.ended(0.05, stuck.wait)
            with patch.object(r, "CALL_SECONDS", 0.05), patch.object(r, "machines", side_effect=stuck.wait), \
                    self.assertRaises(TimeoutError):
                r.remove(dict(machine_name="migration-1"), Mock())
        finally:
            stuck.set()
        self.assertEqual(r.ended(1, lambda: 7), 7)
        with self.assertRaisesRegex(SystemExit, "refused"):
            r.ended(1, lambda: r.need(False, "refused"))

    def test_a_start_that_is_never_answered_ends_at_its_limit_and_a_started_machine_is_not_started_twice(self):
        """TAR-1: Alpha-9's case, direction 184. A start whose answer kept arriving stretched a wait of 90 seconds to 700 with the site closed. The whole of starting now has one end; and a start that was sent and not answered is not sent again once the Machine has started."""
        import time
        stuck, record, sent = threading.Event(), {}, []

        def fly(state):
            def api(url, key, method="GET", data=None, statuses=(200,)):
                sent.append(method)
                if method == "POST" and sent.count("POST") == 1:
                    stuck.wait()
                return {"id": "abc123", "state": state}
            return api

        try:
            with patch.object(r, "CALL_SECONDS", 0.05), patch.object(r.time, "sleep"):
                with patch.object(r, "api", fly("started")):
                    r.start_receiver("u", "abc123", record, Mock(), time.monotonic() + 5)
                self.assertEqual(sent, ["POST", "GET"], "A Machine that has started must not be started twice.")
                sent.clear()
                with patch.object(r, "api", fly("created")):
                    r.start_receiver("u", "abc123", record, Mock(), time.monotonic() + 5)
                self.assertEqual(sent, ["POST", "GET", "POST"], "A Machine still waiting is started again.")
                began = time.monotonic()
                with patch.object(r, "api", side_effect=lambda *a, **k: stuck.wait()), \
                        self.assertRaisesRegex(SystemExit, "did not start in time"):
                    r.start_receiver("u", "abc123", record, Mock(), time.monotonic() + 0.2)
                self.assertLess(time.monotonic() - began, 2, "Starting must end when its time is spent.")
        finally:
            stuck.set()
        self.assertEqual(record["start_refusals"][0], "no answer in time")

    def test_a_machine_asked_for_and_never_confirmed_is_named_and_closing_down_removes_it_by_that_name(self):
        """TAR-1: direction 184. A request for the release Machine that ran out of time may still have made one. The refusal names it, and closing down finds it by its name and removes it."""
        import time
        stuck, record, calls = threading.Event(), dict(machine_name="migration-7"), []
        try:
            with patch.object(r, "api", side_effect=lambda *a, **k: stuck.wait()), \
                    self.assertRaisesRegex(SystemExit, "One may exist under the name migration-7"):
                r.create_receiver(record, "migration-7", {}, time.monotonic() + 0.05)
        finally:
            stuck.set()
        self.assertEqual(record["creation_unconfirmed"], "migration-7")
        listed = iter([[{"name": "migration-7", "id": "abc123", "state": "created"}], []])
        with patch.object(r, "machines", side_effect=lambda: next(listed)), \
                patch.object(r, "api", side_effect=lambda url, *a, **k: calls.append((url, a[1]))):
            r.remove(record, Mock())
        self.assertEqual(calls, [(r.MACHINES + "/abc123?force=true", "DELETE")])
        self.assertIn("machine_removed", record)
