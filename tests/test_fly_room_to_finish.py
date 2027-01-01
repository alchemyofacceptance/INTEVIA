"""Direction 136, box 3: room to finish. The approved window holds the release's own limits, and the wait for the login has one limit from start to end. Offline."""

import http.client
import json
import os
import re
import sys
import threading
from unittest.mock import Mock, patch
from urllib.error import URLError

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
        """TAR-1, direction 136, box 3: the reported fault was admitting a migration window too short for the work. Admission refuses the 80-second allowance with the reason and required time, and accepts the tested adequate window."""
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

    def test_a_release_without_words_of_its_own_stops_before_the_site_closes(self):
        """Direction 744. Production closes for no release whose number it runs already. The same image, an older number and the time before v1.0.0 pass."""
        from tests.test_what_changed import made_up
        record = dict(stage="production", digest="new")
        for count, running, stops in ((2, "v1.0.1", True), (2, "v1.0.0", False), (1, "v1.0.1", False), (2, "", False)):
            with self.subTest(count=count, running=running), \
                    patch.object(r.what_changed, "releases", return_value=made_up(count)), \
                    patch.object(r.warning, "exchange", return_value=(b"ready", {"X-Intevia-Release": running})) as asked:
                if stops:
                    with self.assertRaisesRegex(SystemExit, "already runs release v1.0.1.*Site remains open"):
                        r.has_words_of_its_own(record, "old")
                    self.assertEqual(asked.call_count, 2)
                    r.has_words_of_its_own(record, "new")
                    self.assertEqual(asked.call_count, 2)
                else:
                    r.has_words_of_its_own(record, "old")
        with patch.object(r.what_changed, "releases", return_value=made_up(1)[1:]), \
                patch.object(r.warning, "exchange", side_effect=AssertionError("Before the Beta the site is not asked.")):
            r.has_words_of_its_own(record, "old")

    def test_the_window_is_held_to_the_very_limit_the_release_keeps(self):
        """TAR-1: one figure. The limit the window is held to is the runner's own wait, and it holds the receiver's three limits and one look for the end."""
        self.assertEqual(r.FORWARD_SECONDS, w.FORWARD)
        look = 15 + 3  # One read of the Machine and the pause before it (ops/fly/release.py).
        self.assertGreaterEqual(w.FORWARD, fly_migrate.RECEIVE_SECONDS + fly_migrate.CHECK_SECONDS
                                + fly_migrate.MIGRATE_SECONDS + look)
        self.assertLess(fly_migrate.DELIVER_SECONDS, 40)

    def test_a_login_that_dribbles_in_is_refused_once_the_whole_wait_has_passed(self):
        """TAR-1, direction 136, box 3: the reported fault was a login arrival lasting beyond the total wait. In the simulated slow arrival the total deadline is enforced, and no acknowledgement is sent."""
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
                    patch.object(r, "REMOVE_SECONDS", 0.2), self.assertRaisesRegex(SystemExit, "removal unconfirmed"):
                r.remove(dict(machine_name="migration-1"), Mock())
        finally:
            stuck.set()
        self.assertEqual(r.ended(1, lambda: 7), 7)
        with self.assertRaisesRegex(SystemExit, "refused"):
            r.ended(1, lambda: r.need(False, "refused"))

    def test_two_start_refusals_then_stopped_can_start(self):
        """218. A skip-launch Machine can finish preparation stopped after two 412s."""
        refused = r.HTTPError("u", 412, "preparing", {}, None)
        replies = [refused, {"id": "abc", "state": "created"}, refused,
                   {"id": "abc", "state": "stopped"}, {}]
        record = {}
        with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"):
            r.start_receiver("u", "abc", record, Mock(), r.time.monotonic() + 90)
        self.assertEqual([c.args[2] if len(c.args) > 2 else "GET" for c in api.call_args_list],
                         ["POST", "GET", "POST", "GET", "POST"])
        self.assertEqual(record["start_refusals"], [412, 412])
        self.assertEqual(record["start_states"], ["created", "stopped"])

    def test_start_404_after_two_412s_requires_a_fresh_resting_machine(self):
        """658. After two 412s and a 404, only the same unused Machine at rest earns another start."""
        machine = dict(id="abc", name="trial-7", region="lhr", instance_id="v1", image_ref=dict(digest="image"))
        rested = dict(machine, state="stopped", events=[  # Newest first, as Fly lists them.
            dict(type="update", status="stopped", source="flyd"), dict(type="launch", status="created", source="user"),
            dict(type="launch", status="pending", source="flyd")])
        refused = r.HTTPError("u", 412, "preparing", {}, None)
        missing = r.HTTPError("u", 404, "missing", {}, None)
        created = dict(machine, state="created")
        started = dict(machine, state="started", events=[dict(type="start")])
        for first in ([created], [missing, rested]):
            record = dict(run="7", phase="trial", digest="image")
            replies = [created, refused, *first, refused, rested, missing, rested, {}, missing, rested, started]
            with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"), \
                    patch.object(r, "remove", side_effect=lambda trial, save: trial.update(machine_removed=True)):
                r.try_machine(record, Mock())
            methods = [c.args[2] if len(c.args) > 2 else "GET" for c in api.call_args_list]
            self.assertEqual(methods, ["POST", "POST"] + ["GET"] * len(first)
                             + ["POST", "GET", "POST", "GET", "POST", "GET", "GET", "GET"])
            trial = record["trial_machine"]
            self.assertEqual(trial["start_refusals"], [412, 412, 404])
            self.assertEqual(trial["start_states"][-3:], ["stopped", "stopped", "started"])
            self.assertEqual(trial["start_look_refusals"], [404] * len(first))

    def test_missing_or_unproved_machine_gets_no_second_start(self):
        """658. A missing or unproved receiver after a 404 ends the attempt without a second start."""
        machine = dict(id="abc", name="migration-7", region="lhr", instance_id="v1", image_ref=dict(digest="image"))
        rested = dict(machine, state="stopped", events=[])
        missing = r.HTTPError("u", 404, "missing", {}, None)
        for look in (missing, dict(rested, id="def"), dict(rested, instance_id="v2"),
                     dict(rested, events=[dict(type="exit")]), dict(rested, events=[dict(type="start")]),
                     dict(rested, events=[dict(type="start", status="starting"), dict(type="update", status="stopped"),
                                          dict(type="launch", status="created")])):
            record = {}
            with patch.object(r, "api", side_effect=[missing, look]) as api, patch.object(r.time, "sleep"), \
                    self.assertRaises(SystemExit):
                r.start_receiver("u", "abc", record, Mock(), r.time.monotonic() + 90, created=machine)
            self.assertEqual([c.args[0] for c in api.call_args_list], ["u/start", "u"])
            if look is missing:
                self.assertEqual(record["start_look_refusals"], [404])

    def receiver_after_two_refusals(self, accepted, readings):
        """Drive migrate with a simulated clock. Each start or status request takes a tenth of a second."""
        self.record = dict(stage="test", run="7", digest="image", phase="login")
        self.posts, self.observed, self.deliveries = [], [], []
        self.tick = 0
        machine = dict(id="abc", name="migration-7", region="lhr", image_ref=dict(digest="image"))
        answers = iter([dict(state="created"), dict(state="stopped"), *readings])

        def advance(seconds):
            self.tick += seconds

        def api(url, token, method="GET", data=None, statuses=()):
            if url == r.MACHINES:
                machine.update(config=data["config"])
                return dict(machine, state="created")
            advance(.1)
            if method == "POST":
                self.assertEqual(url, r.MACHINES + "/abc/start")
                self.posts.append(self.tick)
                if len(self.posts) <= 2:
                    raise r.HTTPError(url, 412, "preparing", {}, None)
                self.assertEqual(len(self.posts), 3)
                if isinstance(accepted, BaseException):
                    raise accepted
                return accepted
            self.assertEqual(url, r.MACHINES + "/abc")
            if self.deliveries:
                return dict(machine, state="stopped", events=[dict(type="exit", request=dict(exit_event=dict(exit_code=0)))])
            self.observed.append(self.tick)
            return dict(machine, **next(answers, dict(state="stopped")))

        def deliver(args, *others, **kwargs):
            if args[0] == "logs":
                return b""
            self.deliveries.append(self.tick)

        with patch.object(r, "machines", return_value=[]), patch.object(r, "bound", return_value=fly_database.target("test")), \
                patch.object(r, "issue", return_value="synthetic"), patch.object(r, "api", side_effect=api), \
                patch.object(r, "cli", side_effect=deliver), patch.object(r, "cleanup"), \
                patch.object(r.time, "monotonic", side_effect=lambda: self.tick), patch.object(r.time, "sleep", advance):
            r.migrate(self.record, Mock(), None, None)

    def test_accepted_start_can_still_read_stopped_before_started(self):
        """218 v1.1. Two 412s, created then stopped, acceptance without a state, stopped then started."""
        self.receiver_after_two_refusals({}, [dict(state="stopped"), dict(state="started")])
        self.assertAlmostEqual(self.observed[2], 8.6)  # Two seconds between the two looks before the Machine.
        self.assertEqual(self.record["start_states"], ["created", "created", "stopped", "stopped", "started"])
        self.assertEqual(self.record["start_refusals"], [412, 412])
        self.assertEqual(len(self.posts), 3)
        self.assertEqual(self.deliveries, [self.observed[3]])
        self.assertEqual(self.record["migration_exit"], 0)

    def test_accepted_start_reply_itself_can_still_say_stopped(self):
        """218 v1.1. An accepted reply can repeat the old state. Poll only until verified started."""
        self.receiver_after_two_refusals(dict(state="stopped"), [dict(state="starting"), dict(state="started")])
        self.assertEqual(self.record["start_states"][-3:], ["stopped", "starting", "started"])
        self.assertEqual(len(self.posts), 3)
        self.assertEqual(self.deliveries, [self.observed[-1]])

    def test_persistent_stopped_after_acceptance_never_restarts_or_sends(self):
        """218 v1.1. A bare stopped reading cannot prove readiness. All polls share the first deadline."""
        with self.assertRaisesRegex(r.ReportedError, "did not start in time .*last state stopped"):
            self.receiver_after_two_refusals({}, [])
        self.assertAlmostEqual(self.tick, r.START_SECONDS + 2)  # The pause before the Machine comes first.
        self.assertEqual(len(self.posts), 3)
        self.assertFalse(self.deliveries)
        self.assertNotIn("sent", self.record)

    def test_exit_before_handover_refuses_even_if_another_read_would_say_started(self):
        """218 v1.1. An exit event on the new single-use receiver settles the question immediately."""
        exited = dict(state="stopped", events=[dict(type="exit", request=dict(exit_event=dict(exit_code=0)))])
        for reply, reads in ((exited, []), ({}, [exited])):
            with self.subTest(reply=bool(reply)):
                with self.assertRaisesRegex(r.ReportedError, "exited before login .*last state stopped"):
                    self.receiver_after_two_refusals(reply, [*reads, dict(state="started")])
                self.assertEqual(len(self.observed), 2 + len(reads))
                self.assertEqual(len(self.posts), 3)
                self.assertFalse(self.deliveries)

    def test_preparation_waits_and_a_failed_machine_stops_immediately(self):
        """218. Preparation needs reads only. A failed or gone Machine is never started again."""
        for last in ("launch_failed", "failed", "destroyed", "replaced", "migrated", "unknown"):
            record = {}
            replies = [r.HTTPError("u", 412, "preparing", {}, None)]
            states = ["creating", "updating", "replacing", last]
            replies += [dict(id="abc", state=s if s != "unknown" else "unexpected text") for s in states]
            with patch.object(r, "api", side_effect=replies) as api, \
                    patch.object(r.time, "sleep"), self.assertRaisesRegex(SystemExit, "last state " + last):
                r.start_receiver("u", "abc", record, Mock(), r.time.monotonic() + 90)
            self.assertEqual(record["start_states"], states)
            self.assertEqual(sum(len(c.args) > 2 for c in api.call_args_list), 1)

    def test_unanswered_start_cannot_be_cleared_by_a_failed_read_or_stopped(self):
        """218. No second POST if a start may have worked, even after an unreadable observation."""
        replies = [TimeoutError(), r.HTTPError("u", 503, "busy", {}, None), dict(id="abc", state="stopped")]
        record = {}
        with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"), \
                self.assertRaisesRegex(SystemExit, "No second start"):
            r.start_receiver("u", "abc", record, Mock(), r.time.monotonic() + 90)
        self.assertEqual(record["start_refusals"], ["no answer in time"])
        self.assertEqual([c.args[0] for c in api.call_args_list], ["u/start"])

    def test_start_cannot_accept_a_late_success(self):
        """218. A positive reply at the deadline cannot turn a timeout into a pass."""
        with patch.object(r.time, "monotonic", return_value=0) as clock, patch.object(r.time, "sleep"):
            def late(*args):
                clock.return_value = 90
                return {}
            with patch.object(r, "api", side_effect=late) as api, self.assertRaisesRegex(SystemExit, "No second start"):
                r.start_receiver("u", "abc", {}, Mock(), 90)
            api.assert_called_once()

    def test_unseen_creation_cannot_certify_cleanup(self):
        """218. An empty list cannot prove an unanswered creation will stay absent. Still retire the login."""
        record = dict(machine_name="migration-7", creation_unconfirmed="migration-7", creation_attempt=True,
                      phase="preparing release Machine", errors=[])
        with patch.object(r, "machines", return_value=[]), patch.object(r, "retire") as retire, \
                patch.object(r.time, "sleep"), self.assertRaisesRegex(r.ReportedError, "migration-7"):
            r.cleanup(record, Mock())
        retire.assert_called_once()
        self.assertFalse({"machine_removed", "cleanup_verified"} & record.keys())

    def watched(self, *looks):
        """Drive migrate to the login, then answer each look at the running migration in turn. The last repeats."""
        self.record = dict(stage="test", run="7", digest="image", phase="login")
        self.tick, looks = 0, list(looks)
        machine = dict(id="abc", name="migration-7", region="lhr", image_ref=dict(digest="image"), state="created")

        def advance(seconds):
            self.tick += seconds

        def api(url, token, method="GET", data=None, statuses=()):
            advance(.1)
            if url == r.MACHINES:
                machine.update(config=data["config"])
                return dict(machine)
            if method == "POST":
                return {}
            if "sent" not in self.record:
                return dict(machine, state="started")
            look = looks.pop(0) if len(looks) > 1 else looks[0]
            if isinstance(look, BaseException):
                raise look
            return dict(machine, **look)

        with patch.object(r, "machines", return_value=[]), patch.object(r, "bound", return_value=fly_database.target("test")), \
                patch.object(r, "issue", return_value="synthetic"), patch.object(r, "api", side_effect=api), \
                patch.object(r, "cli"), patch.object(r, "cleanup"), \
                patch.object(r.time, "monotonic", side_effect=lambda: self.tick), patch.object(r.time, "sleep", advance):
            r.migrate(self.record, Mock(), None, None)

    @staticmethod
    def ended_with(code):
        return dict(state="stopped", events=[dict(type="exit", request=dict(exit_event=dict(exit_code=code)))])

    def a_202(self):
        """What the real api raises when Fly answers 202 to a call that did not ask for it."""
        with patch.dict(os.environ, RELEASE_TOKEN="synthetic"), patch.object(r, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__ = lambda _: Mock(status=202, headers={})
            opener.return_value.open.return_value.__exit__ = lambda *_: False
            with self.assertRaises(SystemExit) as unclear:
                r.api("https://fly.invalid", "RELEASE_TOKEN")
        return unclear.exception

    def test_one_bad_look_does_not_end_a_migration_that_is_running(self):
        """326, S1. A dropped connection, a busy or failing Fly and an answer cut short are looked at again."""
        for bad in (URLError(ConnectionResetError()), ConnectionResetError(), TimeoutError(),
                    *(r.HTTPError("u", code, "x", {}, None) for code in (429, 500, 502, 503, 504)),
                    http.client.HTTPException(), ValueError(), self.a_202(), dict(image_ref={}), dict(state=None)):
            with self.subTest(bad=repr(bad)):
                self.watched(dict(state="started"), bad, dict(state="started"), self.ended_with(0))
                self.assertEqual(self.record["migration_exit"], 0)

    def test_bad_looks_are_forgiven_only_until_the_deadline_that_stands(self):
        """326, S1. Fly failing to the end is a time-out at the old limit, and never a pass."""
        with self.assertRaisesRegex(r.ReportedError, "Forward migration timed out"):
            self.watched(dict(state="started"), r.HTTPError("u", 502, "x", {}, None))
        self.assertAlmostEqual(self.tick, r.FORWARD_SECONDS + 2, delta=1)  # And the pause before the Machine.
        self.assertNotIn("migration_exit", self.record)

    def test_another_machine_or_image_stops_the_release_even_after_a_bad_look(self):
        """326, S1. Forgiving a look does not forgive what the next one says: identity still stops it at once."""
        for other in (dict(id="other"), dict(image_ref=dict(digest="other"))):
            with self.subTest(other=other), self.assertRaisesRegex(r.ReportedError, "Release Machine changed"):
                self.watched(r.HTTPError("u", 502, "x", {}, None), dict(other, state="started"), self.ended_with(0))
            self.assertNotIn("migration_exit", self.record)
            self.assertLess(self.tick, 10)

    def test_stopped_before_its_exit_is_listed_is_looked_at_again(self):
        """326, S1. Fly can say stopped one look before it lists the exit. The listed exit then decides."""
        self.watched(dict(state="started"), dict(state="stopped"), dict(state="stopped", events=[]), self.ended_with(0))
        self.assertEqual(self.record["migration_exit"], 0)
        with self.assertRaisesRegex(r.ReportedError, "Forward migration failed"):
            self.watched(dict(state="stopped"), self.ended_with(1))
        self.assertNotIn("migration_exit", self.record)

    def test_an_exit_that_is_never_listed_is_a_failure_after_a_short_while(self):
        """326, S1. The second look has an end. Without an exit there is no pass. An exit listed late still counts (378)."""
        for looks in ([dict(state="stopped")] * 15, [TimeoutError()] * 12 + [dict(state="stopped", events=None)]):
            self.watched(dict(state="stopped"), *looks, self.ended_with(0))
            self.assertGreater(self.tick, 38)
            self.assertEqual(self.record["migration_exit"], 0)
        with self.assertRaisesRegex(r.ReportedError, "did not say how it ended: no exit event"):
            self.watched(dict(state="stopped"))
        self.assertGreater(self.tick, 120)
        self.assertLess(self.tick, 125)
        self.assertNotIn("migration_exit", self.record)
        self.assertEqual(self.record["exit_problem"], "no exit event")

    def closing_down(self, looks=(), removals=(), **change):
        """Close down after a migration that went well, on a simulated clock. Each entry of looks is what one list
        of the release app gets, and the last repeats: "real" is the app as it stands. Each entry of removals is
        one answer to the removal, as (it worked, the answer)."""
        self.record = dict(dict(machine_name="migration-7", machine_id="abc", sent="yes", migration_exit=0, site="closed",
                                creation_attempt="yes", phase="forward migration started", errors=[]), **change)
        self.tick, self.asked, app = 0, [], [dict(id="abc", name="migration-7", state="stopped")]
        looks, removals = list(looks) or ["real"], list(removals) or [(True, {})]

        def api(url, token, method="GET", data=None, statuses=()):
            self.tick += .1
            if method == "DELETE":
                self.asked.append(url)
                worked, answer = removals.pop(0) if len(removals) > 1 else removals[0]
                if worked:
                    app.clear()
            else:
                self.assertEqual(url, r.MACHINES)
                answer = looks.pop(0) if len(looks) > 1 else looks[0]
                answer = list(app) if answer == "real" else answer
            if isinstance(answer, BaseException):
                raise answer
            return answer

        def advance(seconds):
            self.tick += seconds

        def retire(record, save):
            record["absent"] = "yes"

        with patch.object(r, "api", side_effect=api), patch.object(r, "retire", side_effect=retire), \
                patch.object(r.time, "monotonic", side_effect=lambda: self.tick), patch.object(r.time, "sleep", advance):
            r.cleanup(self.record, Mock())

    def unclear_answers(self):
        return (r.HTTPError("u", 408, "x", {}, None), r.HTTPError("u", 429, "x", {}, None), r.HTTPError("u", 502, "x", {}, None),
                TimeoutError(), URLError(ConnectionResetError()), http.client.IncompleteRead(b""), ValueError(), self.a_202())

    def test_a_bad_answer_to_a_look_while_closing_down_is_looked_at_again(self):
        """326 box 2, row 1. The migration went well: one bad list, before or after the removal, does not end it."""
        for bad in (*self.unclear_answers(), None):
            for looks in ([bad, "real"], ["real", bad, "real"]):
                with self.subTest(bad=repr(bad), looks=len(looks)):
                    self.closing_down(looks)
                    self.assertTrue(self.record["machine_removed"] and self.record["cleanup_verified"])
                    self.assertEqual(len(self.asked), 1)

    def test_an_unanswered_removal_is_settled_by_looking(self):
        """326 box 2, row 1. If it worked, the empty app says so. If not, the same Machine is asked for again."""
        for bad in self.unclear_answers():
            with self.subTest(bad=repr(bad)):
                self.closing_down(removals=[(True, bad)])
                self.assertEqual((len(self.asked), bool(self.record["cleanup_verified"])), (1, True))
                self.closing_down(removals=[(False, bad), (True, {})])
                self.assertEqual((self.asked, bool(self.record["cleanup_verified"])),
                                 ([r.MACHINES + "/abc?force=true"] * 2, True))
        # Already being destroyed: the first request worked, so there is nothing to ask for again.
        self.closing_down(["real", [dict(id="abc", name="migration-7", state="destroying")], "real"], [(True, TimeoutError())])
        self.assertEqual((len(self.asked), bool(self.record["cleanup_verified"])), (1, True))
        # The first request worked late: the second is told "no such Machine", and the look decides.
        self.closing_down(removals=[(False, TimeoutError()), (True, r.HTTPError("u", 404, "x", {}, None))])
        self.assertTrue(self.record["cleanup_verified"])

    def refused_for_now(self, code):
        """Fly refuses the first request with this code and takes the second. One that never yields stays unconfirmed."""
        refusal = r.HTTPError("u", code, "x", {}, None)
        self.closing_down(removals=[(False, refusal), (True, {})])
        self.assertEqual((len(self.asked), bool(self.record["cleanup_verified"])), (2, True))
        with self.assertRaisesRegex(r.ReportedError, "Release Machine removal unconfirmed"):
            self.closing_down(removals=[(False, refusal)])
        self.assertNotIn("cleanup_verified", self.record)
        self.assertAlmostEqual(self.tick, 200, delta=1)

    def test_a_409_to_the_removal_is_asked_again_within_the_limit(self):
        """332, N1. "Not now" is not a refusal: look, and ask again, as when a Machine is asked to start."""
        self.refused_for_now(409)

    def test_a_412_to_the_removal_is_asked_again_within_the_limit(self):
        """332, N1. The answer that release 11 met twice at the start, here at the removal."""
        self.refused_for_now(412)

    def test_a_first_404_to_the_removal_is_settled_by_looking(self):
        """332, N1. "No such Machine" is believed only when the release app is seen empty."""
        self.closing_down(removals=[(True, r.HTTPError("u", 404, "x", {}, None))])
        self.assertEqual((len(self.asked), bool(self.record["cleanup_verified"])), (1, True))
        self.refused_for_now(404)

    def test_a_removal_that_is_never_seen_is_never_called_clean(self):
        """326 box 2, row 1, the guard. No clear look, or a Machine that stays, ends as unconfirmed at the limit."""
        for looks, removals in (([TimeoutError()], ()), (["real", r.HTTPError("u", 503, "x", {}, None)], ()),
                                ((), [(False, {})]), ((), [(False, r.HTTPError("u", 503, "x", {}, None))])):
            with self.subTest(looks=looks, removals=removals):
                with self.assertRaisesRegex(r.ReportedError, "Release Machine removal unconfirmed"):
                    self.closing_down(looks, removals)
                self.assertFalse({"machine_removed", "cleanup_verified"} & self.record.keys())
                self.assertAlmostEqual(self.tick, 200, delta=1)
        self.assertLess(r.REMOVE_SECONDS + 249, w.CLEANUP, "With retiring the login it must fit the approved window.")

    def test_a_clear_refusal_another_machine_or_a_hold_still_stops_closing_down(self):
        """326 box 2, row 1, the guard. What Fly says clearly is not looked away from, and a held Machine is kept."""
        mine, other = (dict(id=i, name=n, state="stopped") for i, n in (("abc", "migration-7"), ("def", "migration-6")))
        for looks, removals, change, message in (
                ([r.HTTPError("u", 403, "x", {}, None)], (), {}, "removal unconfirmed.*HTTP 403"),
                ((), [(False, r.HTTPError("u", 403, "x", {}, None))], {}, "removal unconfirmed.*HTTP"),
                ((), [(False, r.HTTPError("u", 422, "x", {}, None))], {}, "removal unconfirmed.*HTTP"),
                ([[mine], [other]], (), {}, "Another release Machine is there"),
                ([[other]], (), {}, "Another release Machine is there"),
                ([[mine], [dict(mine, id="def")]], (), {}, "identity changed"),
                ([[dict(mine, id="def")]], (), {}, "identity changed"),
                ((), (), dict(machine_hold="out of memory"), "URGENT. out of memory")):
            with self.subTest(looks=looks, removals=removals, change=change):
                with self.assertRaisesRegex(r.ReportedError, message):
                    self.closing_down(looks, removals, **change)
                self.assertNotIn("cleanup_verified", self.record)
                self.assertLess(self.tick, 5)
        self.assertEqual(self.asked, [], "A held Machine is never asked to be removed.")

    def test_an_unclear_answer_to_the_creation_counts_as_not_sure(self):
        """326, O1. Cut short, not JSON, a 202 or an interruption: a Machine may exist, so nothing is called clean."""
        for bad in (http.client.IncompleteRead(b""), r.json.JSONDecodeError("x", "", 0), self.a_202(),
                    SystemExit("Release interrupted. Verify cleanup."), KeyboardInterrupt()):
            record = dict(machine_name="migration-7", creation_attempt=True, phase="preparing release Machine", errors=[])
            with self.subTest(bad=repr(bad)), patch.object(r, "retire"), patch.object(r, "machines", return_value=[]):
                with patch.object(r, "api", side_effect=bad), self.assertRaises(BaseException):
                    r.create_receiver(record, "migration-7", {}, r.time.monotonic() + 5)
                with self.assertRaisesRegex(r.ReportedError, "Creation unconfirmed"):
                    r.cleanup(record, Mock())
                self.assertNotIn("cleanup_verified", record)

    def test_a_creation_that_is_clearly_refused_is_not_called_unsure(self):
        """326, O1. A plain refusal made no Machine, so closing down may call an empty app clean, as before."""
        record = {}
        with patch.object(r, "api", side_effect=r.HTTPError("u", 422, "x", {}, None)), self.assertRaises(r.HTTPError):
            r.create_receiver(record, "migration-7", {}, r.time.monotonic() + 5)
        self.assertNotIn("creation_unconfirmed", record)

    def test_the_record_on_disk_is_not_sure_while_the_creation_is_asked_for(self):
        """326, O1. A run killed at that moment leaves a record that says so. A Machine whose id was read clears it."""
        record, saved, asked = dict(stage="test", run="7", digest="image", phase="login"), [], []
        save = Mock(side_effect=lambda phase, **_: saved.append(dict(record)))

        def create(*args):
            asked.append(saved[-1])
            return dict(id="abc", name="migration-7", region="lhr", image_ref=dict(digest="image"), state="created", config={})

        with patch.object(r, "machines", return_value=[]), patch.object(r, "bound", return_value=fly_database.target("test")), \
                patch.object(r, "issue", return_value="synthetic"), patch.object(r, "create_receiver", side_effect=create), \
                patch.object(r, "start_receiver", side_effect=SystemExit("enough")), patch.object(r, "cleanup"), \
                self.assertRaises(r.ReportedError):
            record["errors"] = []
            r.migrate(record, save, None, None)
        self.assertEqual(asked[0].get("creation_unconfirmed"), "migration-7")
        self.assertEqual(record["machine_id"], "abc")
        self.assertNotIn("creation_unconfirmed", record)

    def test_delivery_can_connect_after_thirty_tries(self):
        """C1-1953. The socket becomes available after the old attempt cap but within 30 seconds."""
        with patch.object(fly_migrate.socket, "AF_UNIX", 1, create=True), \
                patch.object(fly_migrate.socket, "socket") as make, patch.object(sys, "stdin") as source, \
                patch.object(fly_migrate.time, "monotonic", return_value=0) as clock, \
                patch.object(fly_migrate.time, "sleep", side_effect=lambda n: setattr(clock, "return_value",
                                                                                     clock.return_value + n)):
            source.buffer.readline.return_value = b'"synthetic"'
            client = make.return_value.__enter__.return_value
            client.connect.side_effect = [FileNotFoundError()] * 31 + [None]
            client.recv.return_value = b"1"
            fly_migrate.deliver()
            client.sendall.assert_called_once()
            self.assertEqual(client.connect.call_count, 32)
            self.assertLess(clock(), fly_migrate.DELIVER_SECONDS)

    def test_delivery_shares_one_deadline_and_rejects_a_late_ack(self):
        """C1-1953. Send and acknowledgement get only what is left. An unanswered send is never repeated."""
        with patch.object(fly_migrate.socket, "AF_UNIX", 1, create=True), \
                patch.object(fly_migrate.socket, "socket") as make, patch.object(sys, "stdin") as source, \
                patch.object(fly_migrate.time, "monotonic", return_value=0) as clock:
            source.buffer.readline.return_value = b'"synthetic"'
            client = make.return_value.__enter__.return_value
            client.connect.side_effect = lambda _: setattr(clock, "return_value", 26)
            client.sendall.side_effect = lambda _: setattr(clock, "return_value", 29)
            client.recv.side_effect = lambda _: setattr(clock, "return_value", 30) or b"1"
            with self.assertRaises(SystemExit):
                fly_migrate.deliver()
            self.assertEqual([c.args[0] for c in client.settimeout.call_args_list], [10, 4, 1])
            client.sendall.assert_called_once()

    def test_code_only_failure_survives_the_log_reader(self):
        """C1-1953. Both ends identify the failed release check. Keep the cause over the generic ending."""
        selected = fly_database.target("test")
        env = dict(selected.connection, FLY_APP_NAME="intevia-alpha-release-test", FLY_REGION="lhr", PATH=".",
                   INTEVIA_DATABASE_TARGET=selected.binding, INTEVIA_POSTGRES_USER="migrate_5")
        env[fly_migrate.KIND] = "code"
        failure = fly_migrate.subprocess.CalledProcessError(1, "plan", stderr=b"PlanError: This release holds a migration, and it was approved as a release without one.")
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["runner"]), \
                patch.object(fly_migrate, "receive", return_value="synthetic"), patch("builtins.print") as log, \
                patch.object(fly_migrate.subprocess, "run", side_effect=[None, failure]), \
                self.assertRaisesRegex(SystemExit, "Release check failed") as stop:
            fly_migrate.main()
        line = log.call_args.args[0]
        self.assertEqual(line, "Release check failed. PlanError: This release holds a migration, and it was approved as a release without one.")
        rows = "\n".join(r.json.dumps(dict(message=m)) for m in (line, str(stop.exception)))
        record = {}
        with patch.object(r, "cli", return_value=rows.encode()), patch.object(r.time, "sleep"):
            r.read_failure("abc", record, Mock())
        self.assertEqual(record["migration_cause"], line)

    def test_code_check_includes_delivery_and_stops_at_the_phase_end(self):
        """218. Delivery consumes the forward allowance. No late success, no duplicate send, no migration claim."""
        selected = fly_database.target("test")
        record = dict(stage="production", slot=dict(kind="code"), digest="image", run="5", phase="login")
        timer = Mock()
        timer.limit.side_effect = lambda end: min(12, end)
        machine = dict(id="abc", name="migration-5", image_ref=dict(digest="image"), region="lhr", state="created")

        def create(record, name, config, until):
            return dict(machine, config=config)

        def read(url, token, method="GET", *args):
            if method == "POST":
                return {}
            if clock() >= 12:
                return dict(machine, state="stopped", events=[dict(type="exit", request=dict(exit_event=dict(exit_code=0)))])
            return dict(machine, state="started", config=make.call_args.args[2])

        with patch.object(r.time, "monotonic", return_value=0) as clock, patch.object(r.time, "sleep"), \
                patch.object(r, "machines", return_value=[]), patch.object(r, "issue", return_value="synthetic"), \
                patch.object(r, "bound", return_value=selected), patch.object(r, "api", side_effect=read), \
                patch.object(r, "create_receiver", side_effect=create) as make, patch.object(r, "cleanup"), \
                patch.object(r, "cli", side_effect=lambda *a, **k: setattr(clock, "return_value", 12)) as send, \
                self.assertRaisesRegex(r.ReportedError, "Release check timed out"):
            r.migrate(record, Mock(), Mock(), timer)
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["timeout"], 12)
        self.assertNotIn("migration_exit", record)
        self.assertEqual(record["start_states"], ["created", "started"])

    def test_demonstration_read_does_not_retry_beyond_its_phase(self):
        """C1-1953. A read-only retry cannot spend the time reserved for opening."""
        record = dict(stage="production", site="closed", digest="image", app=r.PROD)
        timer = Mock()
        timer.limit.side_effect = lambda end: min(end, 7)
        with patch.object(r.time, "monotonic", return_value=0) as clock, patch.object(r, "STAGE", "production"), \
                patch.object(r.warning, "machine", return_value=("abc", "one")), patch.object(r, "cli") as cli:
            def expire(*args, **kwargs):
                clock.return_value = 7
                raise r.subprocess.TimeoutExpired("console", 7)
            cli.side_effect = expire
            with self.assertRaises(SystemExit):
                r.demonstration_check(record, Mock(), timer)
        cli.assert_called_once()
        self.assertEqual(cli.call_args.kwargs["timeout"], 7)
        self.assertNotIn("demonstration_check", record)

    def test_a_start_that_is_never_answered_ends_at_its_limit_and_a_started_machine_is_not_started_twice(self):
        """ACC1. A slow start ends at the call limit without a second request or a poll."""
        import time
        stuck = threading.Event()
        try:
            with patch.object(r, "CALL_SECONDS", 0.05), patch.object(r, "api", side_effect=lambda *a: stuck.wait()) as api:
                began = time.monotonic()
                with self.assertRaisesRegex(SystemExit, "No second start"):
                    r.start_receiver("u", "abc123", {}, Mock(), began + 5)
                self.assertLess(time.monotonic() - began, 2)
                api.assert_called_once()
        finally:
            stuck.set()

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
        listed = iter([[{"name": "migration-7", "id": "abc123", "state": "created"}], [], []])
        with patch.object(r, "machines", side_effect=lambda: next(listed)), \
                patch.object(r, "api", side_effect=lambda url, *a, **k: calls.append((url, a[1]))):
            r.remove(record, Mock())
        self.assertEqual(calls, [(r.MACHINES + "/abc123?force=true", "DELETE")])
        self.assertIn("machine_removed", record)

    def test_one_table_says_which_answers_settle_nothing_for_each_thing_asked(self):
        """TAR-1: direction 354. Contract test for the classification table. An unclear start can still require a stop."""
        def no(asked):
            return [c for c in (302, 403, 404, 408, 409, 412, 422, 429, 500, 503)
                    if r.clear_no(asked, r.HTTPError("u", c, "x", {}, None))]
        self.assertEqual([no(a) for a in ("look", "create", "start", "remove")],
                         [[302, 403, 404, 409, 412, 422], [403, 404, 409, 412, 422, 429],
                          [302, 403, 422], [302, 403, 422]])
        self.assertFalse(any(r.clear_no(a, TimeoutError()) for a in r.NOT_CLEAR))

    def test_a_machine_that_shows_only_at_a_later_look_is_asked_to_go(self):
        """TAR-1: direction 354, E1. A first list that is wrongly empty does not stop the removal being asked."""
        self.closing_down([[], "real"])
        self.assertEqual((len(self.asked), bool(self.record["cleanup_verified"])), (1, True))

    def test_an_unreadable_answer_to_a_start_or_its_looks_is_asked_again(self):
        """TAR-1: direction 354, E2. ACC1. An unanswered start ends the release. A dropped look may be repeated."""
        for bad in (http.client.IncompleteRead(b""), ValueError(),
                    *(r.HTTPError("u", code, "x", {}, None) for code in (408, 502, 504, 522, 524))):
            with self.subTest(bad=repr(bad)):
                record = {}
                replies = [bad, dict(id="abc", state="created"), {}]
                with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"):
                    with self.assertRaisesRegex(SystemExit, "No second start"):
                        r.start_receiver("u", "abc", record, Mock(), r.time.monotonic() + 90)
                self.assertEqual(api.call_count, 1)
                replies = [r.HTTPError("u", 412, "x", {}, None), bad, dict(id="abc", state="created"), {}]
                with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"):
                    r.start_receiver("u", "abc", record, Mock(), r.time.monotonic() + 90)
                self.assertEqual(api.call_count, 4)

    def test_a_list_with_a_broken_row_is_not_clear_and_not_the_end(self):
        """TAR-1: direction 354, E4. A broken row is looked at again, and the removal goes on."""
        for broken in ([{}], [None], [dict(state="stopped")]):
            with self.subTest(broken=broken):
                self.closing_down([broken, "real"])
                self.assertTrue(self.record["cleanup_verified"])

    def test_one_empty_list_does_not_prove_the_machine_gone(self):
        """TAR-1: direction 354, B. A wrongly empty list after a removal that did not take is not believed."""
        self.closing_down(["real", [], "real"], [(False, TimeoutError()), (True, {})])
        self.assertTrue(self.record["cleanup_verified"])
        self.assertGreater(self.tick, 3, "The Machine was still seen after the one empty list.")

    def test_one_login_list_without_the_name_does_not_prove_the_login_gone(self):
        """TAR-1: direction 354, B. The login is gone only when two lists in a row, a pause apart, lack it."""
        record = dict(stage="test", login="migrate_7")
        seen = [set(), {"migrate_7"}, set(), {"migrate_7"}]
        with patch.object(r, "bound", return_value=fly_database.target("test")), \
                patch.object(r, "test_role") as role, patch.object(r.time, "sleep") as pause, \
                patch.object(r, "accounts", side_effect=seen[:]), self.assertRaisesRegex(SystemExit, "URGENT"):
            r.retire(record, Mock())
        self.assertNotIn("absent", record)
        with patch.object(r, "bound", return_value=fly_database.target("test")), \
                patch.object(r, "test_role") as role, patch.object(r.time, "sleep") as pause, \
                patch.object(r, "accounts", return_value=set()) as looks:
            r.retire(record, Mock())
        self.assertEqual((looks.call_count, role.call_count, pause.call_count), (2, 1, 1))
        self.assertIn("absent", record)

    def test_after_a_503_to_the_start_a_machine_resting_at_stopped_is_asked_again(self):
        """TAR-1: direction 354, O2 of return 323. A failed start is asked again within its time."""
        replies = [r.HTTPError("u", 503, "x", {}, None), dict(id="abc", state="stopped"), {}]
        with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"):
            r.start_receiver("u", "abc", {}, Mock(), r.time.monotonic() + 90)
        self.assertEqual(sum(len(c.args) > 2 for c in api.call_args_list), 2)

    def test_after_a_503_a_listed_exit_still_refuses_the_machine(self):
        """TAR-1: direction 354, guard. A Machine that ran and ended is not started a second time."""
        exited = dict(id="abc", state="stopped", events=[dict(type="exit")])
        with patch.object(r, "api", side_effect=[r.HTTPError("u", 503, "x", {}, None), exited]) as api, \
                patch.object(r.time, "sleep"), self.assertRaisesRegex(SystemExit, "exited before login"):
            r.start_receiver("u", "abc", {}, Mock(), r.time.monotonic() + 90)
        self.assertEqual(api.call_count, 2)

    def test_a_removal_refused_to_the_end_names_the_last_number(self):
        """TAR-1: direction 354, O3 of return 336. Message and record carry the status number alone."""
        with self.assertRaisesRegex(r.ReportedError, "removal unconfirmed. Fly last refused with HTTP 412"):
            self.closing_down(removals=[(False, r.HTTPError("u", 412, "private body", {}, None))])
        self.assertEqual(self.record["removal_last_status"], 412)
        self.assertNotIn("private", str(self.record))

    def test_a_start_refused_to_the_end_names_the_last_number(self):
        """TAR-1: direction 354, O3 of return 336. The start's time-out says what Fly last answered."""
        record, clock = {}, [0]
        with patch.object(r, "api", side_effect=r.HTTPError("u", 412, "private", {}, None)), \
                patch.object(r.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(r.time, "sleep", side_effect=lambda n: clock.__setitem__(0, clock[0] + n)), \
                patch.object(r, "read_start", side_effect=lambda *a, **kw: clock.__setitem__(0, 90)), \
                self.assertRaisesRegex(SystemExit, "did not start in time .*Fly last refused with HTTP 412"):
            r.start_receiver("u", "abc", record, Mock(), 90)
        self.assertEqual(record["start_last_status"], 412)

    def test_one_dropped_first_look_does_not_keep_the_stop_order_from_being_sent(self):
        """TAR-1: direction 354, N4. The look before the stop order is made again."""
        running = dict(id="abc", state="started", image_ref=dict(digest="image"))
        stopped = dict(running, state="stopped", events=[dict(type="exit", request=dict(exit_event=dict(
            exit_code=137, requested_stop=True)))])
        replies = [http.client.IncompleteRead(b""), running, {}, stopped]
        record = dict(digest="image")
        with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"):
            self.assertEqual(r.stopped_exit("abc", record, Mock()), (True, None))
        self.assertEqual(sum(c.args[0].endswith("/stop") for c in api.call_args_list), 1)

    def test_a_long_start_keeps_each_change_and_a_bounded_list(self):
        """TAR-1: direction 354, C1-2241. Repeats go first, their number is kept, and the last state stays last."""
        record = {}
        for state in ["created", "starting"] + ["stopped"] * 200 + ["started"]:
            r.start_state(record, dict(state=state))
        self.assertEqual(len(record["start_states"]), 20)
        self.assertEqual(record["start_states_left_out"], 183)
        self.assertEqual(record["start_states"][:2] + record["start_states"][-3:],
                         ["created", "starting", "stopped", "stopped", "started"])

    def test_the_record_drops_not_sure_once_the_machine_is_seen_gone(self):
        """TAR-1: direction 354, E6. "Not sure" and "verified" do not stand in one record."""
        self.closing_down(creation_unconfirmed="migration-7")
        self.assertTrue(self.record["cleanup_verified"])
        self.assertNotIn("creation_unconfirmed", self.record)

    def test_nothing_is_marked_sent_when_no_time_is_left_to_send(self):
        """TAR-1: direction 354, E3. The time is looked at before the record says "sent"."""
        with patch.object(r, "FORWARD_SECONDS", 0), self.assertRaisesRegex(r.ReportedError, "timed out"):
            self.watched(dict(state="started"))
        self.assertNotIn("sent", self.record)

    def test_the_sender_ends_in_its_own_words(self):
        """TAR-1: direction 354, E5. The receiver's sentence is not the sender's."""
        with patch.object(sys, "stdin") as source, patch.object(fly_migrate.socket, "AF_UNIX", 1, create=True), \
                patch.object(fly_migrate.socket, "socket"), \
                patch.object(fly_migrate, "left", side_effect=TimeoutError("The login did not arrive")), \
                self.assertRaisesRegex(TimeoutError, "was not handed over within the sender"):
            source.buffer.readline.return_value = b'"fixture"'
            fly_migrate.deliver()

    def test_one_empty_answer_before_a_release_machine_is_made_is_not_believed(self):
        """TAR-1: direction 354, addition 1. A Machine or a leftover login shown by the second look refuses."""
        record = dict(stage="test", login="migrate_7")
        with patch.object(r.time, "sleep"), patch.object(r, "accounts", return_value=set()), \
                patch.object(r, "machines", side_effect=[[], [dict(id="a")]]), \
                self.assertRaisesRegex(SystemExit, "prior release Machine"):
            r.check_blockers(record)
        with patch.object(r.time, "sleep") as pause, patch.object(r, "machines", return_value=[]), \
                patch.object(r, "accounts", side_effect=[set(), {"migrate_6"}]), \
                self.assertRaisesRegex(SystemExit, "leftover migration login"):
            r.check_blockers(record)
        pause.assert_called_once_with(2)

    def test_a_broken_row_in_the_test_volume_lists_is_not_clear(self):
        """TAR-1: direction 354, addition 1. A broken row is not passed over."""
        for found in ([None], [{}], {}):
            with self.subTest(found=found), patch.object(r, "STAGE", "test"), \
                    patch.object(r, "api", return_value=found), self.assertRaises(r.UnclearAnswer):
                r.test_volume()

    def test_after_a_start_sent_again_the_login_is_still_sent_once(self):
        """TAR-1: direction 354, addition 3. One delivery after acceptance, none after a lost reply."""
        self.receiver_after_two_refusals({}, [dict(state="stopped"), dict(state="started")])
        self.assertEqual((len(self.posts), len(self.deliveries)), (3, 1))
        with self.assertRaisesRegex(r.ReportedError, "No second start"):
            self.receiver_after_two_refusals(TimeoutError(), [dict(state="started")])
        self.assertFalse(self.deliveries)
        self.assertNotIn("sent", self.record)

    def test_a_login_gone_at_the_third_list_is_looked_for_once_more_while_a_round_still_fits(self):
        """TAR-1: direction 359, F3. A slow list does not turn a clean end into an urgent one."""
        there, gone = {"migrate_7"}, set()
        for seconds, clean in ((1, True), (40, False), (45, False)):
            record, self.tick = dict(stage="test", login="migrate_7"), 0
            def spend(*_, **kwargs):
                self.tick += min(seconds, kwargs.get("until", float("inf")) - self.tick)
            answers = [there, there, gone, gone]
            with patch.object(r, "bound", return_value=fly_database.target("test")), \
                    patch.object(r, "test_role", side_effect=spend), \
                    patch.object(r, "accounts", side_effect=lambda *a, **kw: (spend(**kw), answers.pop(0))[1]), \
                    patch.object(r.time, "monotonic", side_effect=lambda: self.tick), \
                    patch.object(r.time, "sleep", side_effect=lambda n: setattr(self, "tick", self.tick + n)):
                if clean:
                    r.retire(record, Mock())
                else:
                    with self.assertRaisesRegex(SystemExit, "URGENT"):
                        r.retire(record, Mock())
            self.assertEqual("absent" in record, clean)
            self.assertLessEqual(self.tick, 249)

    def test_one_bad_answer_does_not_end_a_look_for_leftovers(self):
        """TAR-1: direction 359, F1. After the site is shut, one dropped list does not end the release. A clear no and a third bad answer do."""
        busy, no = (r.HTTPError("u", code, "x", {}, None) for code in (503, 403))
        slow = r.subprocess.TimeoutExpired("flyctl", 40)
        def check(look):
            with patch.object(r, "machines", look), patch.object(r, "accounts", return_value=set()):
                r.check_blockers({})
        with patch.object(r.time, "sleep"):
            for bad in (busy, slow):
                look = Mock(side_effect=[[], bad, []])
                check(look)
                self.assertEqual(look.call_count, 3)
            with self.assertRaisesRegex(SystemExit, "prior release Machine"):
                check(Mock(side_effect=[busy, ["m"]]))
            for answers, asked in (([no], 1), ([busy] * 3, 3)):
                look = Mock(side_effect=answers)
                with self.assertRaises(r.HTTPError):
                    check(look)
                self.assertEqual(look.call_count, asked)
            with patch.object(r.time, "monotonic", return_value=0) as clock:
                def late():
                    clock.return_value += 16
                    return []
                with self.assertRaises(TimeoutError):
                    check(late)

    def test_a_new_login_that_shows_one_list_late_is_confirmed(self):
        """TAR-1: direction 359, F1. The list after the login is made may be behind once, and no more."""
        none, there = {"intevia_web"}, {"intevia_web", "migrate_7"}
        for late, made in (([none, none, none, there], True), ([none] * 4, False)):
            with patch.object(r, "bound", return_value=fly_database.target("test")), patch.object(r, "test_role") as role, \
                    patch.object(r.time, "sleep"), patch.object(r, "accounts", side_effect=late):
                if made:
                    r.issue(dict(login="migrate_7"), Mock(), None)
                else:
                    with self.assertRaisesRegex(SystemExit, "Migration login unconfirmed"):
                        r.issue(dict(login="migrate_7"), Mock(), None)
            self.assertEqual(role.call_count, 1)

    def test_one_bad_look_after_the_stop_order_does_not_end_the_wait_for_the_stop(self):
        """TAR-1: direction 359, F2. The Machine was told to stop. One dropped look is made again, inside the same 60 seconds."""
        image = dict(digest="sha256:" + "a" * 64)
        running = dict(id="abc", state="started", image_ref=image)
        stopped = dict(running, state="stopped", events=[dict(type="exit", request=dict(
            exit_event=dict(exit_code=143, requested_stop=True)))])
        for bad in (r.HTTPError("u", 503, "x", {}, None), URLError("x"), TimeoutError(), ValueError(), [], {}):
            record = dict(digest=image["digest"], phase="p")
            with patch.object(r, "api", side_effect=[running, {}, bad, stopped]) as api, patch.object(r.time, "sleep"):
                self.assertEqual(r.stopped_exit("abc", record, Mock()), (True, None))
            self.assertEqual(sum(len(c.args) > 2 for c in api.call_args_list), 1)
        with patch.object(r, "api", side_effect=[running, r.UnclearAnswer("Unconfirmed"), stopped]) as api, \
                patch.object(r.time, "sleep"):
            self.assertEqual(r.stopped_exit("abc", dict(digest=image["digest"], phase="p"), Mock()), (True, None))
            self.assertEqual(sum(len(c.args) > 2 for c in api.call_args_list), 1)
        no = r.HTTPError("u", 403, "x", {}, None)
        with patch.object(r, "api", side_effect=[running, {}, no]), patch.object(r.time, "sleep"), self.assertRaises(r.HTTPError):
            r.stopped_exit("abc", dict(digest=image["digest"], phase="p"), Mock())

    def test_one_unreadable_log_answer_is_asked_again_and_the_reason_is_kept(self):
        """TAR-1: direction 359, F2. One failed read of the log after a failed migration does not put the Machine on hold."""
        line = b'{"message":"Forward migration failed. Wrong migration login."}'
        for bad in (r.subprocess.CalledProcessError(1, "flyctl"), r.subprocess.TimeoutExpired("flyctl", 40), b"{cut"):
            record = {}
            with patch.object(r, "cli", side_effect=[bad, line]), patch.object(r.time, "sleep"):
                r.read_failure("abc", record, Mock())
            self.assertEqual(record["migration_cause"], "Forward migration failed. Wrong migration login.")
        with patch.object(r, "cli", side_effect=[b"{cut"] * 5) as logs, patch.object(r.time, "sleep"), self.assertRaises(ValueError):
            r.read_failure("abc", {}, Mock())
        self.assertEqual(logs.call_count, 5)

    def test_a_cut_line_in_the_log_does_not_hide_the_reason_beside_it(self):
        """TAR-1: direction 365, F5. A line that is not JSON, above or below the reason, does not put the Machine on hold."""
        line, cut = b'{"message":"Forward migration failed. Wrong migration login."}', b'ge":"boot"}'
        for log in (cut + b"\n" + line, line + b"\n" + cut, cut + line, b"null" + line, b"\xff" + line):
            record = {}
            with patch.object(r, "cli", side_effect=[log] * 5) as logs, patch.object(r.time, "sleep"):
                r.read_failure("abc", record, Mock())
            self.assertEqual((record["migration_cause"], logs.call_count), ("Forward migration failed. Wrong migration login.", 1))
        with patch.object(r, "cli", side_effect=[cut] * 5), patch.object(r.time, "sleep"), self.assertRaises(ValueError):
            r.read_failure("abc", {}, Mock())

    def test_a_login_list_without_the_logins_that_are_always_there_is_asked_again(self):
        """TAR-1: direction 365, F6. An empty or broken login list settles nothing. A third one still ends the look."""
        good = b'[{"name":"intevia_web"},{"name":"fly-user"}]'
        cluster = patch.object(r, "bound", return_value=Mock(cluster="c"))
        for bad in (b"[]", b"[{}]", b"null", b'{"error":"x"}', b'[{"name":"fly-user"}]'):
            with cluster, patch.object(r, "machines", return_value=[]), patch.object(r, "users", side_effect=[bad, good, good]) as users, patch.object(r.time, "sleep"):
                r.check_blockers({})
            self.assertEqual(users.call_count, 3)
            with cluster, patch.object(r, "machines", return_value=[]), patch.object(r, "users", side_effect=[bad] * 3), patch.object(r.time, "sleep"), \
                    self.assertRaisesRegex(SystemExit, "Incomplete login list"):
                r.check_blockers({})

    def test_a_log_whose_entries_run_over_several_lines_gives_the_reason(self):
        """TAR-1: direction 368, F8. The reason is found however flyctl lays its entries out, and with an entry cut before or after it."""
        said = ("Starting machine", "Forward migration failed. Wrong migration login.", "Main child exited with code: 1")
        rows = [json.dumps(dict(level="info", message=m, meta=dict(event=dict(provider="app"))), indent=4) for m in said]
        whole = "\n".join(rows).encode()
        for log in (whole, whole[20:], whole[:-20], b"null\n" + whole + b"\nnull", "".join(rows).encode()):
            record = {}
            with patch.object(r, "cli", return_value=log) as logs, patch.object(r.time, "sleep"):
                r.read_failure("abc", record, Mock())
            self.assertEqual((record["migration_cause"], logs.call_count), (said[1], 1))
        for log in (whole[:whole.index(b" migration login")], b"null", b'{"message":5}', b'{}', b'', b'\xff'):  # The reason itself is cut, or no entry at all.
            record = {}
            with patch.object(r, "cli", return_value=log), patch.object(r.time, "sleep"), self.assertRaises(ValueError):
                r.read_failure("abc", record, Mock())
            self.assertEqual(record, {})

    def test_exit_rules_out_a_retry_even_after_a_temporary_refusal(self):
        """RS-06. A fresh look with a listed exit ends the attempt for every temporary refusal."""
        for code in (409, 412, 429, 503):
            replies = [r.HTTPError("u", code, "x", {}, None), dict(id="abc", state="stopped", events=[dict(type="exit")]), {}]
            with patch.object(r, "api", side_effect=replies) as api, patch.object(r.time, "sleep"), self.assertRaisesRegex(SystemExit, "exited"):
                r.start_receiver("u", "abc", {}, Mock(), r.time.monotonic() + 90)
            self.assertEqual(api.call_count, 2)

    def test_cleanup_spends_only_the_time_left(self):
        """RS-11. A late second absence cannot count as a timely confirmation."""
        record = dict(login="migrate_7", phase="cleanup")
        with patch.object(r, "bound", return_value=Mock(cluster="c")), patch.object(r.time, "sleep"), \
                patch.object(r.time, "monotonic", return_value=0) as clock:
            def call(*args, **kwargs):
                clock.return_value += 1
                if clock.return_value == 3:
                    clock.return_value = 250
                return b'[{"name":"intevia_web"},{"name":"fly-user"}]'
            with patch.object(r, "cli", side_effect=call), self.assertRaisesRegex(SystemExit, "URGENT"):
                r.retire(record, Mock())
        self.assertNotIn("absent", record)

    def test_lost_delete_followed_by_a_refused_look(self):
        """RS-12. A refused confirmation must preserve the uncertain removal and status."""
        with self.assertRaisesRegex(r.ReportedError, "removal unconfirmed.*HTTP 403"):
            self.closing_down(["real", r.HTTPError("u", 403, "x", {}, None)], [(False, TimeoutError())])
        self.assertNotIn("machine_removed", self.record)

    def test_stopped_then_silent(self):
        """RS-20. Silence after "stopped" ends the wait in 120 seconds, not at the migration limit. A good end that Fly tells late still counts."""
        with self.assertRaisesRegex(r.ReportedError, "did not say how it ended: no exit event"):
            self.watched(dict(state="stopped"), TimeoutError())
        self.assertGreater(self.tick, 120)
        self.assertLess(self.tick, 125)
        self.assertEqual(self.record["exit_problem"], "no exit event")
        self.watched(dict(state="stopped"), *[TimeoutError()] * 15, self.ended_with(0))
        self.assertGreater(self.tick, 40)
        self.assertEqual(self.record["migration_exit"], 0)

    def test_an_empty_line_in_the_log_does_not_make_it_unreadable(self):
        """RS-09. A log with no reason in it and one empty message was read. It does not hold the Machine as unreadable."""
        for log, readable in ((b'{"message":"Machine started"}\n{"message":""}', True), (b'{"message":"Machine started"}\n{}', False)):
            record = {}
            with patch.object(r, "cli", return_value=log), patch.object(r.time, "sleep"):
                if readable:
                    r.read_failure("abc", record, Mock())
                else:
                    self.assertRaises(ValueError, r.read_failure, "abc", record, Mock())
            self.assertEqual(record, {})

    def test_a_machine_whose_creation_reply_lists_an_exit_is_known_by_its_id(self):
        """RS-06. The attempt ends before any start, and the record does not call the Machine unconfirmed."""
        self.record, asked = dict(stage="test", run="7", digest="image", phase="login"), []
        def api(url, token, method="GET", data=None, statuses=()):
            asked.append(url)
            return dict(id="abc", name="migration-7", region="lhr", image_ref=dict(digest="image"), state="stopped",
                        config=data["config"], events=[dict(type="exit")])
        with patch.object(r, "machines", return_value=[]), patch.object(r, "bound", return_value=fly_database.target("test")), \
                patch.object(r, "issue", return_value="synthetic"), patch.object(r, "api", side_effect=api), \
                patch.object(r, "cleanup"), patch.object(r.time, "sleep"), \
                self.assertRaisesRegex(r.ReportedError, "exited before login"):
            r.migrate(self.record, Mock(), None, None)
        self.assertEqual((asked, self.record["machine_id"]), ([r.MACHINES], "abc"))
        self.assertNotIn("creation_unconfirmed", self.record)
