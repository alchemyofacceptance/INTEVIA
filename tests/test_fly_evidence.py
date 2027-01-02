"""Direction 379: the evidence of a failed release. Every answer from Fly is made up, on a simulated clock."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
from unittest.mock import MagicMock, Mock, patch

from django.test import SimpleTestCase

from intevia import fly_database, fly_migrate
from tests import test_fly_windows as base

r, ROOT, IMAGE = base.r, base.ROOT, base.IMAGE
STOPPED, DONE = "core.0246_reading_a_circle_asks_for_an_office_only_when_it_needs_one", "core.0245_an_act_stays_valid_at_commit"
PRIVATE = "ada@example.org"
OUTPUT = (f"Operations to perform:\n  Apply all migrations: auth, core\nRunning migrations:\n  Applying {DONE}... OK\n"
          f"  Applying {STOPPED}...").encode()
STDERR = (f"Traceback (most recent call last):\n  File \"x.py\", line 1\npsycopg.errors.UniqueViolation: duplicate key\n"
          f"DETAIL:  Key (email)=({PRIVATE}) already exists.\n\ndjango.db.utils.IntegrityError: duplicate {PRIVATE}\n").encode()
NOTE = f"INTEVIA migration note. Stopped: {STOPPED}. Last done: {DONE}. Error type: django.db.utils.IntegrityError."
FAILED = subprocess.CalledProcessError(1, "x", output=OUTPUT, stderr=STDERR)


def evidence():
    # Asked for in the test itself, so that a tree without it fails there.
    return importlib.import_module("ops.fly.evidence")


def machine_env(kind="migration"):
    selected = fly_database.target("test")
    return dict(selected.connection, FLY_APP_NAME="intevia-alpha-release-test", FLY_REGION="lhr", PATH=".",
                INTEVIA_DATABASE_TARGET=selected.binding, INTEVIA_POSTGRES_USER="migrate_5", INTEVIA_RELEASE_KIND=kind)


class ReleaseMachineTests(SimpleTestCase):
    def ends(self, runs, kind="migration"):
        """The release Machine's own program, run as Fly runs it. Gives its exit code and its log."""
        conn = MagicMock()
        conn.recv.side_effect = [b"synthetic", b""]
        server = MagicMock()
        server.__enter__.return_value = server
        conn.__enter__.return_value = conn
        server.accept.return_value = (conn, None)
        log = StringIO()
        with patch.dict(os.environ, machine_env(kind), clear=True), patch.object(sys, "argv", ["fly_migrate"]), \
                patch.object(socket, "AF_UNIX", 1, create=True), patch.object(socket, "socket", return_value=server), \
                patch.object(os, "unlink"), patch.object(os, "umask"), \
                patch.object(subprocess, "run", side_effect=runs) as run, redirect_stderr(log), \
                patch.dict(sys.modules), self.assertRaises(SystemExit) as stop:
            sys.modules.pop("intevia.fly_migrate")
            runpy.run_module("intevia.fly_migrate", run_name="__main__")
        self.run_calls = run.call_args_list
        return stop.exception.code, log.getvalue().splitlines()

    def test_a_failed_migration_names_itself_and_the_last_one_done(self):
        """TAR-1: direction 379. The log holds one line of our own with both names and the type of error, and no data in it."""
        code, log = self.ends([None, FAILED])
        self.assertIn(NOTE, log)
        self.assertIsInstance(self.run_calls[1].kwargs["stdout"], int)  # Read as it comes, and never printed.
        self.assertNotIn(PRIVATE, NOTE)
        self.assertEqual(log[-1], "Forward migration failed. Check the applied head.")
        self.assertEqual(log[-2], "Forward migration failed. Migration process exited with status 1. "
                                  "Error type: django.db.utils.IntegrityError.")

    def test_somebodys_data_stays_in_flys_log(self):
        """TAR-1: direction 381, C1-2390. The record gets our own sentence and the type of the error. Django's line, with a person's data in it, reaches neither."""
        for stderr, kind in ((STDERR, "django.db.utils.IntegrityError"), (STDERR + f"Smith: {PRIVATE}\n".encode(), "django.db.utils.IntegrityError"),
                             (f"django.db.migrations.exceptions.InconsistentMigrationHistory: {PRIVATE}\n".encode(),
                              "django.db.migrations.exceptions.InconsistentMigrationHistory")):
            _, log = self.ends([None, subprocess.CalledProcessError(1, "x", output=OUTPUT, stderr=stderr)])
            for lines in (log, [f"Forward migration failed. django.db.utils.IntegrityError: duplicate {PRIVATE}"]):
                record = {}
                rows = "\n".join(json.dumps(dict(message=m)) for m in lines)
                with patch.object(r, "cli", return_value=rows.encode()), patch.object(r.time, "sleep"):
                    r.read_failure("abc", record, Mock())
                self.assertNotIn(PRIVATE, json.dumps(record))
                self.assertNotIn("Smith", json.dumps(record))
                self.assertTrue(record["migration_cause"].startswith("Forward migration failed. "))
                if lines is log:
                    self.assertIn(f"Error type: {kind}.", record["migration_cause"])
        self.assertIn(PRIVATE, " ".join(log), "A person can still read the line at Fly.")

    def test_each_sentence_that_the_machine_writes_is_known_as_its_own(self):
        """TAR-1: direction 381. Every refusal in fly_migrate.py and fly_database.py passes to the record whole."""
        source = (ROOT/"intevia/fly_migrate.py").read_text(encoding="utf-8") + (ROOT/"intevia/fly_database.py").read_text(encoding="utf-8")
        found = re.findall(r'(?:heading \+ |ValueError\()f?"([^"]+)"', source)
        self.assertGreater(len(found), 15)
        for words in found:
            words = re.sub(r"\{\w+\}", "INTEVIA_DATABASE_TARGET", words)
            self.assertTrue(fly_migrate.OWN.fullmatch("Forward migration failed. " + words), words)
        for words in ("Migration process exited with status -9.", "Cannot launch migration process (OS error 2)."):
            self.assertTrue(fly_migrate.OWN.fullmatch("Forward migration failed. " + words), words)
        for words in ("X: y.", "ValueError: Smith.", f"Known as {PRIVATE}."):
            self.assertFalse(fly_migrate.OWN.fullmatch("Forward migration failed. " + words), words)

    def test_each_tenth_migration_says_the_pace_and_whether_the_rest_fits(self):
        """618, 619: a slowed build says so while it runs, in numbers alone, and its end is read back into the record."""
        for each, late in ((4.5, True), (.6, False)):
            log, tick = StringIO(), [0.0]
            with patch.object(fly_migrate.time, "monotonic", side_effect=lambda: tick[0]), redirect_stderr(log):
                pace = fly_migrate.Pace(290)
                pace.start = pace.last = 0
                for number in range(1, 26):
                    tick[0] = number * each
                    os.write(pace.sink, f"  Applying core.{number:04}_{'x'*9}... OK\n".encode())
                    while pace.ran < number:
                        threading.Event().wait(.001)
                pace.end()
            lines = log.getvalue().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn(f"Done: 10 of 290. Seconds: {round(each*10)}. Seconds for the rest at this pace: {round(each*280)}.", lines[0])
            self.assertEqual(["does not fit the limit of 1260 seconds" in line for line in lines[:2]], [late]*2)
            self.assertNotIn("xxx", log.getvalue())
            record = {}
            r.counted([dict(message=lines[2])], record)
            self.assertEqual((record["migration_run"]["ran"], record["migration_run"]["total"]), ("25", "290"))

    def test_a_full_progress_log_does_not_stop_the_pipe_reader(self):
        """Optional progress on a full or broken log pipe does not prevent draining migration output."""
        stderr = Mock()
        stderr.fileno.return_value = 999
        real_write = os.write

        def write(fd, data):
            if fd == 999:
                raise BlockingIOError()
            return real_write(fd, data)

        with redirect_stderr(stderr), patch.object(os, "get_blocking", return_value=True), \
                patch.object(os, "set_blocking") as blocking, patch.object(os, "write", side_effect=write):
            pace = fly_migrate.Pace(11)
            output = b"  Applying core.0001_fixture... OK\n" * 11
            os.write(pace.sink, output)
            pace.end()
        self.assertEqual((pace.ran, pace.text), (11, output))
        self.assertFalse(pace.reader.is_alive())
        self.assertIn((999, False), [call.args for call in blocking.call_args_list])

    def test_optional_count_leaves_time_for_cleanup(self):
        """A slow count read returns without spending the last seconds of the forward phase."""
        tick, record = [100.0], {}

        def cli(*args, timeout):
            tick[0] += timeout
            raise subprocess.TimeoutExpired("fixture", timeout)

        with patch.object(r.time, "monotonic", side_effect=lambda: tick[0]), \
                patch.object(r.time, "sleep", side_effect=lambda n: tick.__setitem__(0, tick[0] + n)), \
                patch.object(r, "cli", side_effect=cli), \
                patch.object(r, "ended", side_effect=lambda seconds, call: call()):
            r.read_count("abc", record, 105.0)
        self.assertLessEqual(tick[0], 103.0)
        self.assertEqual(record["migration_run"], "not read")

    def test_each_bad_end_has_an_exit_code_of_its_own(self):
        """TAR-1: direction 379. Where the log cannot be read, the exit code says what kind of end it was."""
        late, killed = subprocess.TimeoutExpired("x", 1, output=OUTPUT), subprocess.CalledProcessError(-9, "x", output=OUTPUT)
        plan = subprocess.CalledProcessError(1, "x", stderr=b"PlanError: x")
        seen = {}
        for name, runs, kind in (("check", [FAILED], "migration"), ("check late", [late], "migration"),
                                 ("failed", [None, FAILED], "migration"), ("late", [None, late], "migration"),
                                 ("killed", [None, killed], "migration"), ("launch", [OSError(2, "x")], "migration"),
                                 ("plan", [None, plan], "code"), ("plan late", [None, late], "code")):
            seen[name] = self.ends(runs, kind)[0]
        self.assertEqual(seen, {"check": 41, "check late": 42, "failed": 43, "late": 44, "killed": 45, "launch": 46,
                                "plan": 47, "plan late": 48})
        for code, message in fly_migrate.DATABASE_STOPS.items():
            error = subprocess.CalledProcessError(code, "x", stderr=STDERR)
            status, lines = self.ends([error], "migration" if code == 55 else "begin")
            self.assertEqual((status, len(self.run_calls)), (code, 1))
            self.assertEqual(lines, ["Forward migration failed. " + message])
            self.assertEqual(evidence().reason(dict(migration_cause=lines[0]))[0], message)
            self.assertIn(message, evidence().reason(dict(observed_exit=status))[0])
            facts = evidence().migrations(dict(sent=True, observed_exit=status))
            self.assertEqual(facts["touched"], "no")
            seen[message] = status
        for code, (message, word) in fly_migrate.RECORD_STOPS.items():
            status, lines = self.ends([None, subprocess.CalledProcessError(code, "x", output=OUTPUT)])
            self.assertEqual(lines[-2:], ["Forward migration failed. " + message, "Forward migration failed. Check the applied head."])
            record = {}
            with patch.object(r, "cli", return_value="\n".join(json.dumps(dict(message=m)) for m in lines).encode()):
                r.read_failure("abc", record, Mock())
            self.assertEqual(record["migration_note"], dict(stopped="none", done="none", error="none", record=word))
            self.assertEqual(evidence().reason(dict(record, observed_exit=status))[0], message)
            seen[message] = status
        self.assertEqual(set(seen.values()), set(fly_migrate.EXITS))

    def test_the_names_are_read_from_whatever_was_printed(self):
        """TAR-1: direction 379. One that ended well is never called stopped, and words that a migration prints change nothing."""
        ok = f"  Applying {DONE}... OK\n"
        for printed, expected in ((None, ("none", "none")), (b"", ("none", "none")), (b"\xff\n", ("none", "none")),
                                  (OUTPUT, (DONE, STOPPED)), (ok.encode(), (DONE, "none")),
                                  (f"  Applying {STOPPED}...".encode(), ("none", STOPPED)),
                                  (b"ONE PIECE\n" + OUTPUT, ("none", STOPPED)),
                                  (f"  Applying {DONE}...rows: 3\n OK\n  Applying {STOPPED}...rows: 4\n".encode(), (DONE, STOPPED)),
                                  ((ok + f"  Applying {STOPPED}... OK\n  Creating permissions\n").encode(), (STOPPED, "none"))):
            self.assertEqual(fly_migrate.progress(printed), expected, printed)


class FailedReleaseTests(SimpleTestCase):
    """A whole test release on made-up answers: the real script, from its start to its record."""
    trial = base.TrialReleaseTests.trial

    def fails(self, *, exit_code=43, oom=False, log=(NOTE, f"Forward migration failed. X: {PRIVATE}"), after=202, read=None,
              check=False, interrupt=False, no_guest=False, trial=None, schema="c"*64, atomic=True, lose_live=False):
        """Run it, with the migration ending as asked. Gives the record, the words on the job and the time that passed."""
        machine, self.reads, tick = {}, [], [1000.0]
        real, real_deploy = r.release, r.deploy
        self.return_calls = []
        self.old = "sha256:" + "d"*64

        def api(url, token, method="GET", data=None, statuses=(), *, dated=False):
            started = base.datetime.fromtimestamp(base.T, base.timezone.utc)
            if url.endswith("/snapshots"):
                self.shots = getattr(self, "shots", 0) + 1
                if method == "POST":
                    return None, started
                return [] if self.shots < 3 else [dict(id="vs_new", status="created", created_at=started.isoformat())]
            tried = (data or machine).get("name", machine.get("name", "")).startswith("trial-")
            if tried and trial == "refused" and url == r.MACHINES and method == "POST":
                raise r.HTTPError("u", 422, "x", {}, None)
            if tried and ((trial == "asleep" and url.endswith("/start")) or (trial == "stays" and method == "DELETE")):
                return dict(machine)
            if method == "POST" and url == r.MACHINES:
                machine.update(id="abc", name=data["name"], region="lhr", config=data["config"], state="created",
                               image_ref=dict(digest=IMAGE))
                if tried and trial == "wrong_size":
                    machine["config"] = dict(machine["config"], guest=dict(r.SHARED_CPU))
                if no_guest:
                    machine["config"] = dict(machine["config"])
                    machine["config"].pop("guest", None)
            elif url.endswith("/start"):
                machine["state"] = "started"
                if tried and trial == "wrong_when_started":
                    machine["config"] = dict(machine["config"], guest=dict(r.SHARED_CPU))
                    return {"state": "started"}
            elif method == "DELETE":
                machine.clear()
                return None
            elif url == r.MACHINES:
                return [dict(machine)] if machine else []
            return dict(machine)

        def cli(args, token, payload=None, timeout=None):
            if args[0] == "logs":
                if log is None:
                    raise subprocess.CalledProcessError(1, "flyctl")
                return "\n".join(json.dumps(dict(message=m)) for m in log).encode()
            if "deliver" in args[-1]:
                if interrupt:
                    raise SystemExit("Release interrupted. Verify cleanup.")
                event = dict(exit_code=exit_code, oom_killed=oom)
                machine.update(state="stopped", events=[dict(type="exit", request=dict(exit_event=event))])
                return b""
            if payload == r.JUDGE:
                return r.NO_JUDGE.encode()
            self.reads.append(True)
            if len(self.reads) > 1 and read:
                return read()
            count = 201 if len(self.reads) == 1 else after
            names = ["core.x"]*(count-1) + [DONE]
            return json.dumps(dict(host=r.db.PRIVATE, identity=True, count=count, sha256=("a" if count == 201 else "b")*64,
                                   schema_sha256="c"*64 if len(self.reads) == 1 else schema,
                                   names=names, ordered_sha256=r.ordered_digest(names))).encode()

        def deploy(record, save, config, digest, mode, operator):
            if record.get("returning"):
                self.return_calls.append((mode, digest))
                if lose_live and mode == "live":
                    r.warning.ready.side_effect = SystemExit("Addresses disagree.")
            if check and mode == "check":
                raise SystemExit("Checking check: no healthy website.")
            head = real_deploy(record, save, config, digest, mode, operator)
            r.fleet.return_value[0]["config"]["env"]["INTEVIA_MODE"] = mode
            return head

        def release(production):
            r.fleet.return_value[0]["image_ref"]["digest"] = self.old
            if atomic is not True:
                r.image_atomicity.return_value = (None if atomic is None else
                    dict(image=IMAGE, checked=300, non_atomic=["core.pending"]))
            with patch.object(r, "migrate", self.migrate), patch.object(r, "try_machine", self.try_machine), patch.object(r, "api", api), patch.object(r, "cli", cli), \
                    patch.object(r, "machines", side_effect=lambda: [dict(machine)] if machine else []), \
                    patch.object(r, "issue", side_effect=issue), patch.object(r, "retire", side_effect=retire), \
                    patch.object(r, "deploy", deploy), patch.object(r.time, "monotonic", side_effect=lambda: tick[0]), \
                    patch.object(r.time, "sleep", side_effect=lambda n: tick.__setitem__(0, tick[0] + n)), \
                    patch.object(r, "ended", side_effect=lambda seconds, call: call()):
                real(production)

        def issue(record, save, timing):
            record["creation_attempt"] = record["created"] = "2026-12-18T20:45:00+00:00"
            return "synthetic"

        def retire(record, save):
            record["absent"] = "2026-12-18T20:46:00+00:00"

        with ExitStack() as stack:
            stack.enter_context(patch.object(r, "release", release))
            with self.assertRaises(r.ReportedError) as stop:
                self.trial(stack, "sha256:" + "c"*64)
            text = r.RECORD.read_text()
            self.page = self.written(r.RECORD.parent)
        return json.loads(text), str(stop.exception), tick[0] - 1000

    def written(self, folder, kind="release"):
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = dict(GITHUB_RUN_ID="21", GITHUB_REPOSITORY="example/site", GITHUB_SHA="a"*40, RUNNER_TEMP=str(out),
                   GITHUB_STEP_SUMMARY=str(out/"summary"))
        with redirect_stdout(StringIO()):
            evidence().main([kind, str(folder)], env)
        text = (out/"evidence/EVIDENCE.md").read_text(encoding="utf-8")
        self.assertEqual((out/"summary").read_text(encoding="utf-8"), text)
        self.facts = json.loads((out/"evidence/evidence.json").read_text(encoding="utf-8"))
        return text

    def setUp(self):
        self.migrate, self.try_machine, self.shots = r.migrate, r.try_machine, 0

    def test_the_release_machine_is_not_slowed_and_the_record_keeps_what_it_cost(self):
        """618, 619: a release that migrates has a CPU of its own, and its size, life and cost stay in the record."""
        record, _, _ = self.fails()
        machine = record["release_machine"]
        self.assertEqual({k: machine[k] for k in r.OWN_CPU}, dict(cpu_kind="performance", cpus=1, memory_mb=2048))
        self.assertEqual(machine["gone"], record["machine_removed"])
        self.assertGreaterEqual(machine["lived_seconds"], 0)
        machine = dict(r.OWN_CPU, asked="2026-12-30T12:00:00+00:00")
        with redirect_stdout(StringIO()):
            r.machine_cost(dict(release_machine=machine, machine_removed="2026-12-30T12:26:40+00:00"))
        self.assertEqual((machine["lived_seconds"], machine["dollars_at_most"]), (1600, 0.0232))
        machine["cpus"] = []  # An incomplete provider figure must not invalidate proved removal.
        with redirect_stdout(StringIO()):
            r.machine_cost(dict(release_machine=machine, machine_removed="2026-12-30T12:26:40+00:00"))
        self.assertEqual(machine["dollars_at_most"], "not known")
        self.shots = 0
        record, _, _ = self.fails(no_guest=True)
        self.assertEqual(record["release_machine"]["cpu_kind"], "not known")
        self.assertEqual(record["release_machine"]["requested"], r.OWN_CPU)
        self.assertEqual(record["release_machine"]["dollars_at_most"], "not known")

    def test_a_shared_trial_does_not_prove_a_dedicated_machine(self):
        """A trial reported as shared is removed before any closure, backup or login."""
        for trial in ("wrong_size", "wrong_when_started"):
            with self.subTest(trial=trial):
                record, said, _ = self.fails(trial=trial)
                self.assertIn("different Machine size", said)
                self.assertEqual((record["site"], record["backup"], self.shots), ("before", None, 0))
                self.assertIn("machine_removed", record["trial_machine"])
                self.assertNotIn("creation_attempt", record)

    def test_more_migrations_than_the_limit_holds_stop_the_release_while_the_site_is_open(self):
        """619: the count, the time and the limit are said, and nothing is closed, backed up or made."""
        with patch.object(r, "MIGRATE_SECONDS", 100):
            record, said, _ = self.fails()
            with self.assertRaisesRegex(SystemExit, "whole list would not fit"):
                r.check_room({}, None)
        self.assertRegex(said, r"Too many migrations for one release\. Migrations missing: \d{3}\. .* Limit: 100 seconds\.")
        self.assertEqual((record["site"], record["backup"], self.shots), ("before", None, 0))
        self.assertNotIn("machine_name", record)
        self.assertEqual(record["migration_room"]["limit"], 100)
        self.assertNotIn("predecessor", record)

    def test_a_machine_that_fly_will_not_make_or_start_or_remove_stops_the_release_while_the_site_is_open(self):
        """637: the reason is one plain line, and nothing was closed, copied or migrated."""
        for trial, words in (("refused", "Fly refused the Machine that this release needs (HTTP 422). The site was not closed, and nothing was changed."),
                             ("asleep", "Fly did not start the Machine that this release needs. The site was not closed, and nothing was changed. "
                                        "Release receiver did not start in time (last state created)."),
                             ("stays", "The trial Machine trial-21 may still be there. The site was not closed, and nothing was changed. "
                                       "Look at intevia-alpha-release-test at Fly. If trial-21 is listed there, remove it before any further release. (Release Machine removal unconfirmed.)")):
            with self.subTest(trial=trial):
                self.shots = 0
                record, said, _ = self.fails(trial=trial)
                self.assertIn(words, said)
                self.assertEqual((record["site"], record["backup"], self.shots), ("before", None, 0))
                self.assertNotIn("machine_name", record)
                self.assertEqual("machine_removed" in record["trial_machine"], trial == "asleep")

    def test_a_trial_machine_left_by_a_run_that_was_cut_off_is_removed(self):
        """637: the cleanup step looks for the trial Machine too, and proves it gone."""
        row = dict(id="abc", name="trial-21", state="started")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"release.json"
            path.write_text(json.dumps(dict(run="21", stage="test", release_app="fixture", site="before", phase="p", trial_machine=dict(
                machine_name="trial-21", machine_id="abc"))))
            with patch.multiple(r, ENV=dict(GITHUB_RUN_ID="21"), STAGE="test", RELEASE="fixture", RECORD=path), \
                    patch.object(r, "machines", side_effect=[[row], [], []]), patch.object(r, "api") as api, \
                    patch.object(r.time, "sleep"):
                r.recover()
            self.assertEqual([call.args[2] for call in api.call_args_list], ["DELETE"])
            self.assertTrue(json.loads(path.read_text())["trial_machine"]["machine_removed"])

    def test_a_failed_migration_leaves_its_names_its_exit_and_the_databases_list(self):
        """TAR-1: direction 379. The record holds what the log, the exit code and the database each say, and where it stopped."""
        with patch.object(sys.modules[__name__], "evidence", return_value=Mock(main=lambda *a: self.skip_page(a))):
            record, said, _ = self.fails()
        self.assertEqual(record.get("migration_note"), dict(stopped=STOPPED, done=DONE, error="django.db.utils.IntegrityError"))
        self.assertEqual(record.get("observed_exit"), 43)
        names = ["core.x"]*201 + [DONE]
        self.assertEqual(record.get("database_after"), dict(target="test:volume", count=202, sha256="b"*64,
                         last=DONE, schema_sha256="c"*64, names=names, ordered_sha256=r.ordered_digest(names)))
        self.assertEqual(record["history_result"], "different")
        self.assertEqual(record["failed_at"], "forward migration started")
        self.assertTrue(r.timed(record.get("failed_time")))
        self.assertTrue(said.startswith("migration: Forward migration failed."))
        self.assertTrue(record["cleanup_verified"])

    def skip_page(self, call):
        out = Path(call[1]["RUNNER_TEMP"])
        (out/"evidence").mkdir()
        for name in ("summary", "evidence/EVIDENCE.md"):
            (out/name).write_text("")
        (out/"evidence/evidence.json").write_text("{}")

    def test_the_page_of_a_failed_migration(self):
        """TAR-1: direction 379. In plain words: what failed, where and when, both migrations, the database, the backup, what is left and one next step."""
        self.fails()
        for words in ("## The one next step\n\nThe release failed. The recorded list of migrations changed.", "Forward migration failed.", "(Exit code 43.)",
                      "Type of error: django.db.utils.IntegrityError.", "| Step | forward migration started |",
                      f"| Last recorded migration | {DONE} |", f"| Last migration seen without completion | {STOPPED} |",
                      "Yes. The recorded migration history changed.",
                      "| Recorded backup | vs_new |", "| Finished or created | 20:45:00 UTC on 18 December 2026 |",
                      "The release Machine: gone.", "The migration login: gone.", "| The site | Closed at the last check."):
            self.assertIn(words, self.page)
        self.assertEqual(self.page.count("## The one next step"), 1)
        self.assertNotIn(PRIVATE, self.page + json.dumps(self.facts))

    def test_without_the_log_the_exit_code_and_the_database_tell_it(self):
        """TAR-1: direction 379. A log that cannot be read keeps the Machine. The page still says how it ended and does not guess which migration was next."""
        last = sorted(p.stem for p in (ROOT/"core/migrations").glob("0[0-9]*.py"))[-2:]
        with patch.object(sys.modules[__name__], "DONE", "core." + last[0]):
            record, _, _ = self.fails(log=None)
        self.assertEqual(record["machine_hold"], "log unreadable")
        for words in ("The release Machine's log could not be read.", "The migration command failed. (Exit code 43.)",
                      "| Last migration seen without completion | Not known |",
                      "**The release Machine may still be there:** migration-21 abc", "Keep it closed"):
            self.assertIn(words, self.page)

    def test_too_little_memory(self):
        """TAR-1: direction 379. Fly's own word for it is shown, with the database's list, though the Machine said nothing."""
        self.fails(oom=True, exit_code=137, log=(), after=201)
        self.assertIn("ran out of memory", self.page)
        self.assertIn("The migration list and database structure are unchanged.", self.page)
        self.assertIn(f"| Last recorded migration | {DONE} |", self.page)

    def test_the_look_at_the_database_cannot_hide_the_cause_or_go_on_for_ever(self):
        """TAR-1: direction 379. It comes after the cleanup, with its own limit. Whatever it meets, the first cause and the bad end stay."""
        _, plain, _ = self.fails()
        for bad in (OSError("x"), subprocess.TimeoutExpired("x", 1), SystemExit("Release interrupted."), ValueError("x")):
            self.shots = 0
            record, said, _ = self.fails(read=Mock(side_effect=bad))
            self.assertEqual((said.splitlines()[0], record.get("database_after"), record["result"]),
                             (plain.splitlines()[0], "not read", "stopped"))
            self.assertIn("came too late" if isinstance(bad, subprocess.TimeoutExpired) else "could not be verified", said)
            self.assertEqual(len(record["errors"]), 1)
            self.assertEqual(record["history_result"], "late" if isinstance(bad, subprocess.TimeoutExpired) else "unreadable")
            self.assertEqual(len(self.reads), 2)
            self.assertIn("Not known. No verified comparison is available.", self.page)
        record, wait = dict(sent="x", site="closed", stopped_at="x", errors=[], phase="p", app="a"), threading.Event()
        with patch.object(r, "AFTER_SECONDS", 0.05), patch.object(r, "bound"), \
                patch.object(r, "fleet", side_effect=lambda app: wait.wait(20)):
            started = r.time.monotonic()
            r.database_after(record, Mock())
        wait.set()
        self.assertLess(r.time.monotonic() - started, 5)
        self.assertEqual(record["database_after"], "not read")
        self.assertEqual(record["history_result"], "late")

    def test_the_actual_predecessor_reopens_but_the_release_still_fails(self):
        """A failed migration with both proofs intact restores the serving test image and still fails the job."""
        record, said, _ = self.fails(after=201)
        self.assertNotIn(self.old, (record["digest"], record["previous_digest"]))
        self.assertEqual(self.return_calls, [("check", self.old), ("live", self.old)])
        self.assertEqual((record["result"], record["site"], record["older_open"]), ("stopped", "reopened", True))
        self.assertEqual(len(self.reads), 2)
        self.assertIn("The older version is open at both addresses", said)
        self.assertIn("People can use the site", self.page)

    def test_same_names_are_insufficient_without_structure_and_atomicity(self):
        """No deployment follows a missing or unequal structure digest or an unproved atomic plan."""
        for options, reason in ((dict(schema="e"*64), "schema"), (dict(schema=None), "schema unknown"),
                                (dict(atomic=False), "non-atomic"), (dict(atomic=None), "unknown")):
            with self.subTest(reason=reason):
                self.shots = 0
                record, said, _ = self.fails(after=201, **options)
                self.assertEqual((record["history_result"], record["return_reason"]), ("same", reason))
                self.assertEqual(self.return_calls, [])
                self.assertIn("People cannot use it", said)

    def test_an_active_writer_or_a_lost_cleanup_proof_prevents_the_return(self):
        """A matching list cannot stand in for proof that the release has stopped writing."""
        record, said, _ = self.fails(after=201, read=lambda: b'{"writers":true}')
        self.assertEqual(self.return_calls, [])
        self.assertIn("prepared transaction", said)
        self.assertEqual(record["return_reason"], "writers")
        self.shots = 0
        record, _, _ = self.fails(after=201)
        for field in ("live_requested", "returning", "return_reason"):
            record.pop(field, None)
        record["site"] = "closed"
        self.assertIsNone(r.return_block(record))
        for change, reason in ((dict(absent=None), "cleanup"), (dict(machine_removed=None, stopped_at=None), "cleanup"),
                               (dict(interrupted=True), "interrupted"), (dict(live_requested="yes"), "live"),
                               (dict(record_failed=True), "record"), (dict(overrun="forward"), "window")):
            with self.subTest(reason=reason):
                self.assertEqual(r.return_block(dict(record, **change)), reason)

    def test_atomicity_uses_the_pending_names_of_this_site(self):
        """The same image can have a non-atomic change pending on only one of the two sites."""
        flags = {f"{app}.{file.stem}": True for app in r.APPS
                 for file in (ROOT / app / "migrations").glob("[0-9]*.py")}
        flags["core.future"] = False
        with patch.object(r.subprocess, "run", return_value=Mock(stdout=json.dumps(flags).encode())) as call:
            proof = r.image_atomicity(IMAGE)
        self.assertIn("--network=none", call.call_args.args[0])
        self.assertIn(r.IMAGE + "@" + IMAGE, call.call_args.args[0])
        self.assertEqual(r.atomic_plan(proof, IMAGE, ["core.future"]), "atomic")
        self.assertEqual(r.atomic_plan(proof, IMAGE, []), "non-atomic")
        self.assertEqual(r.atomic_plan(proof, "another", []), "unknown")
        with patch.object(r.subprocess, "run", return_value=Mock(stdout=b"{}")):
            self.assertIsNone(r.image_atomicity(IMAGE))

    def test_an_unconfirmed_return_never_claims_live_or_repeats_the_request(self):
        """A lost live check on the older version leaves its opening unconfirmed with no second request."""
        record, said, _ = self.fails(after=201, lose_live=True)
        self.assertEqual(self.return_calls, [("check", self.old), ("live", self.old)])
        self.assertNotIn("older_open", record)
        self.assertIn("Check both addresses now", said)

    def test_a_reordered_list_changes_history_even_with_the_same_old_fingerprint(self):
        """A change of recorder order alone survives a failed release in the two saved lists."""
        before = ["core.x"]*200 + [DONE]
        after = before[::-1]
        reply = dict(host=r.db.PRIVATE, identity=True, count=len(after), sha256="a"*64,
                     names=after, schema_sha256="c"*64, ordered_sha256=r.ordered_digest(after))
        record, _, _ = self.fails(read=lambda: json.dumps(reply).encode())
        self.assertEqual(record["predecessor"]["names"], before)
        self.assertEqual(record["database_after"]["names"], after)
        self.assertEqual(record["history_result"], "different")
        self.assertIn("Yes. The recorded migration history changed.", self.page)
        self.assertEqual(record["result"], "stopped")

    def test_one_look_after_closure_even_before_login_creation(self):
        """A closed site without a login gets one bounded history read with no retry on timeout."""
        selected = r.db.target("test")
        env = dict(selected.connection, INTEVIA_MODE="closed", INTEVIA_POSTGRES_USER="intevia_web",
                   INTEVIA_DATABASE_TARGET=selected.binding)
        live = dict(id="id", config=dict(env=env))
        record = dict(site="closed", app=r.TEST, errors=[], predecessor=dict(target=selected.binding))
        with patch.object(r, "fleet", return_value=[live]), patch.object(r, "bound", return_value=selected), \
                patch.object(r, "machines", return_value=[]), patch.object(r.time, "sleep"), \
                patch.object(r, "cli", side_effect=subprocess.TimeoutExpired("look", 1)) as cli:
            r.database_after(record, Mock())
            r.database_after(record, Mock())
        self.assertEqual(cli.call_count, 1)
        self.assertTrue(0 < cli.call_args.kwargs["timeout"] <= r.AFTER_SECONDS)
        self.assertEqual((record["history_result"], record["database_after"]), ("late", "not read"))

    def test_a_cancelled_release_does_not_wait_for_the_look(self):
        """TAR-1: direction 379. GitHub gives a cancelled step ten seconds. They are not spent on the evidence."""
        record, said, _ = self.fails(interrupt=True)
        self.assertEqual(len(self.reads), 1, "Only the reading from before the release.")
        self.assertIn("Release interrupted.", said)
        self.assertEqual(self.return_calls, [])
        self.assertEqual(record["return_reason"], "interrupted")
        self.assertEqual(record["failed_at"], "sending migration input")
        self.assertIn("Not known. No verified comparison is available. Treat it as changed.", self.page)

    def test_a_new_version_that_fails_its_check_after_a_good_migration(self):
        """TAR-1: direction 379. The page reports the change of history, and names the check as what failed."""
        record, _, _ = self.fails(exit_code=0, check=True)
        self.assertEqual(record["migration_exit"], 0)
        for words in ("no healthy website", "Yes. The recorded migration history changed.", "| Last migration seen without completion | None |"):
            self.assertIn(words, self.page)

    def test_a_release_killed_part_way_keeps_where_it_was(self):
        """TAR-1: direction 379. The step that recovers changes the phase. It first keeps the step at which the run was stopped."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"release.json"
            path.write_text(json.dumps(dict(run="21", stage="test", release_app="intevia-alpha-release-test", site="closed",
                                            phase="forward migration started", sent="x", creation_attempt="x", login="migrate_21",
                                            machine_name="migration-21", digest=IMAGE, database_target="test:volume",
                                            predecessor=dict(count=1), phase_times=[])))

            def cleanup(record, save):
                record.update(cleanup_verified="x", machine_removed="x", absent="x")
                save("release cleanup verified")

            with patch.multiple(r, RECORD=path, ENV=dict(GITHUB_RUN_ID="21"), STAGE="test", RELEASE="intevia-alpha-release-test"), \
                    patch.object(r.warning, "ready"), patch.object(r.warning, "pages"), patch.object(r, "cleanup", side_effect=cleanup), \
                    self.assertRaises(r.ReportedError):
                r.recover()
            saved = json.loads(path.read_bytes())
            self.assertEqual((saved.get("failed_at"), saved.get("failed_time"), saved["phase"]),
                             ("forward migration started", "not known", "release cleanup verified"))
            self.assertIn("| Step | forward migration started |", self.written(folder))


    def test_the_list_is_not_read_while_the_migration_may_still_run(self):
        """TAR-1: direction 381. A list that has not changed yet would say that nothing was touched. A Machine that is not proved stopped gives no such answer."""
        blocked = dict(site="closed", app=r.TEST, errors=[], predecessor=dict(target="test:volume"))
        with patch.object(r, "bound"), patch.object(r, "machines", return_value=[dict(state="started")]), \
                patch.object(r, "read_site") as look:
            r.database_after(blocked, Mock())
            look.assert_not_called()
        for change, read in (({}, False), (dict(stopped_at="x"), True), (dict(machine_removed="x"), True),
                             (dict(stopped_at="x", site="checking"), True), (dict(stopped_at="x", site="opening"), False)):
            record = dict(dict(sent="x", site="closed", errors=[], phase="p", app="a", database_target="test:volume"), **change)
            with patch.object(r, "fleet", return_value=[dict(id="m")]), patch.object(r, "bound"), \
                    patch.object(r, "read_site", return_value=dict(count=1)) as look:
                r.database_after(record, Mock())
            self.assertEqual((look.call_count == 1, record.get("database_after") == dict(count=1)), (read, read), change)


class EvidencePageTests(SimpleTestCase):
    def facts(self, **change):
        stage = change.get("stage", "production")
        target = "test:volume" if stage == "test" else "production:source0123"
        record = dict(stage="production", run="21", commit="a"*40, digest=IMAGE, site="closed", errors=["migration: Forward migration failed."],
                      phase="x", failed_at="forward migration started", failed_time="2026-12-18T20:45:00+00:00",
                      app="intevia-alpha-"+stage, database_target=target, previous_digest=IMAGE,
                      cluster="source0123", restore_original_id="source0123", backup_verified_at="2026-12-18T20:42:00Z",
                      machine_id="abc", release_app="intevia-alpha-release-"+stage,
                      predecessor=dict(count=201, sha256="a"*64, target=target, digest=IMAGE, schema_head="0245"), sent="x", creation_attempt="x", absent="x", machine_removed="x",
                      machine_name="migration-21", login="migrate_21", cleanup_verified="x", migration_cause="x",
                      backup=dict(id="b1", type="full", accepted_at="2026-12-18T20:39:00Z", cluster="source0123", size_bytes=5242880, status="completed",
                                  started_at="2026-12-18T20:40:00+00:00", finished_at="2026-12-18T20:41:00+00:00"))
        record.update(change)
        if record.get("machine_hold"):
            record.pop("machine_removed", None)
        if isinstance(record.get("database_after"), dict):
            record["database_after"] = dict(target=target, **record["database_after"])
        return evidence().release_facts({k: v for k, v in record.items() if v is not None})

    def test_the_one_next_step_follows_what_the_script_allows(self):
        """TAR-1: direction 379. After a change to the database has begun: the backup (ACN2). Where the script would refuse, the page says so."""
        same = dict(count=201, sha256="a"*64, last=DONE)
        for change, step in (({}, "restore"), (dict(migration_exit=0), "restore"), (dict(database_after=same), "restore"),
                             (dict(sent=None), "way back"), (dict(slot=dict(kind="code"), migration_exit=0), "way back"),
                             (dict(cleanup_verified=None, machine_hold="out of memory"), "inspect, then restore"),
                             (dict(cleanup_verified=None, absent=None), "blocked"), (dict(cleanup_verified=None, stage="test"), "blocked"),
                             (dict(sent=None, absent=None), "blocked"), (dict(backup=None), "blocked"),
                             (dict(predecessor="initial"), "forward"), (dict(predecessor=None, sent=None), "earlier"),
                             (dict(stage="test"), "forward"), (dict(site="opening"), "look"), (dict(site="checking"), "look"),
                             (dict(site="closing"), "look"), (dict(site=None), "look"), (dict(site="reopened"), "report"),
                             (dict(stage="test", migration_exit=0, database_after=same), "way back"),
                             (dict(stage="test", migration_exit=0), "forward"), (dict(migration_exit=0, database_after=same), "restore"),
                             (dict(site="before", sent=None), "nothing"), (dict(site="before", sent=None, absent=None), "inspect")):
            with self.subTest(change=change):
                self.assertEqual(self.facts(**change)["next"], step)

    def test_an_uncertain_site_gets_its_second_step_too(self):
        """TAR-1: direction 381. If both addresses are closed, the page itself says what follows. After an opening it never sends him to the backup."""
        for change, words, never in ((dict(site="checking", migration_exit=0), "go back to the backup: part B", "part A of"),
                                     (dict(site="closing", sent=None), "part A of", "part B of"),
                                     (dict(site="checking", slot=dict(kind="code"), migration_exit=0), "part A of", "part B of"),
                                     (dict(site="checking", cleanup_verified=None, machine_hold="log unreadable"), "part C, step 3", "part A of"),
                                     (dict(site="opening", migration_exit=0), "do not go back yet", "part B of")):
            said = self.facts(**change)["next_words"]
            self.assertIn(words, said)
            self.assertNotIn(never, said)
            self.assertIn("lets people in" if change["site"] != "opening" else "let in for a while", said)

    def test_the_page_does_not_name_a_migration_that_never_began(self):
        """TAR-1: direction 381. A late observation or a missing progress line proves no particular migration."""
        same = dict(count=201, sha256="a"*64, last=DONE)
        for code in (41, 1, 46, 43, None):
            for note in (None, dict(stopped="none", done="none", error="none")):
                text = evidence().page(self.facts(database_after=same, observed_exit=code, migration_note=note))
                self.assertNotIn("Worked out", text)
                self.assertIn("| Last migration seen without completion | Not known |", text)
        self.assertIn("(Exit code 1.)", evidence().page(self.facts(observed_exit=1)))
        self.assertIn("exit code 137, which is not one of ours", evidence().page(self.facts(observed_exit=137)))

    def test_what_the_page_says_of_the_database_after_a_good_end(self):
        """TAR-1: direction 381. "Every migration was done" is not said where there was none, or where nobody looked."""
        same, more = dict(count=201, sha256="a"*64, last=DONE), dict(count=202, sha256="b"*64, last=DONE)
        for after, words in ((same, "No change in recorded migration history."), (more, "Yes. The recorded migration history changed."),
                             (None, "Not known. No verified comparison is available.")):
            self.assertIn(words, evidence().page(self.facts(migration_exit=0, database_after=after)))
        self.assertNotIn("Yes. 0 of", evidence().page(self.facts(database_after=dict(count=201, sha256="b"*64, last=DONE))))

    def test_a_first_release_has_no_site_to_call_open(self):
        """TAR-1: direction 381. Before Production's first release there is no older version that people see."""
        for change in (dict(previous_digest="initial"), dict(predecessor="initial")):
            facts = self.facts(site="before", sent=None, **change)
            self.assertIn("This was the first release" if "predecessor" in change else "Check both addresses",
                          facts["next_words"])
            self.assertNotIn("still the one that people see", evidence().page(facts))

    def test_the_backup_has_its_name_its_time_its_size_and_its_last_day(self):
        """TAR-1: direction 379. What he needs to find the right backup on Fly."""
        text = evidence().page(self.facts())
        for words in ("| Recorded backup | b1 |", "| Finished or created | 20:41:00 UTC on 18 December 2026 |", "5.0 MB (5,242,880 bytes)",
                      "| Ten days from start, check availability on Fly | 20:40:00 UTC on 28 December 2026 |", "part B of [", "this run is 21."):
            self.assertIn(words, text)

    def test_nothing_that_our_own_code_did_not_write_is_shown(self):
        """TAR-1: direction 379. A private value in any part of the record reaches neither the page nor the file."""
        bad = f"{PRIVATE} | postgres://u:synthetic@h/db"
        whole = dict(migration_cause="Forward migration failed. X: " + bad, notes=[bad], migration_note=dict(stopped=bad, done=bad, error=bad),
                     database_after=dict(count=202, sha256=bad, last=bad), backup=dict(id=bad, type=bad, cluster=bad, finished_at=bad, started_at=bad),
                     machine_name=bad, machine_removed=None, absent=None, login=bad, release_app=bad, run=bad, commit=bad, digest=bad,
                     errors=["release: " + bad, bad], failed_at=bad, failed_time=bad, stage="production", site=bad, observed_exit=bad)
        for change in (whole, *({k: v} for k, v in whole.items())):
            facts = self.facts(**change)
            text = evidence().page(facts) + json.dumps(facts)
            self.assertNotIn(PRIVATE, text, list(change))
            self.assertNotIn("synthetic", text, list(change))
        self.assertIn("Migration exceeded the 1260-second limit.", evidence().page(
            self.facts(migration_cause="Forward migration failed. Migration exceeded the 1260-second limit.")))

    def test_a_way_back_that_fails(self):
        """TAR-1: direction 379. A way back that may have opened the site is never to be started again. One that did not says what to do."""
        for state, step, words in (("opening", "look", "Never start this opening again."), ("closed", "hold again", "hold again"),
                                   ("before", "read", "No opening is recorded."), ("checking", "look", "Open both addresses")):
            with tempfile.TemporaryDirectory() as folder:
                (Path(folder)/"failed.json").write_text(json.dumps(dict(
                    run="21", stage="production", site=state, phase="deploying live" if state == "opening" else "checking the hold receipt", cause="Hold expired. Hold again.", release_run="12",
                    hold="20", backup="b1", finished="2026-12-18T20:45:00+00:00", database_target="production:restored012345678")))
                text = FailedReleaseTests.written(self, folder, "way-back")
            self.assertEqual(self.facts["next"] if isinstance(self.facts, dict) else None, step)
            for expected in (words, "Hold expired. Hold again.", "| For release run | 12 |", "production:restored012345678"):
                self.assertIn(expected, text)
            del self.facts

    def test_a_run_whose_record_is_lost_or_broken_still_has_a_page(self):
        """TAR-1: direction 379. No file, another run's file, a cut file or a link: one next step, and nothing is guessed."""
        for body in (None, "{cut", "[]", json.dumps(dict(run="20", stage="test")), json.dumps(dict(run="21", result="failed", phase="workflow"))):
            with tempfile.TemporaryDirectory() as folder:
                if body is not None:
                    (Path(folder)/"release.json").write_text(body)
                text = FailedReleaseTests.written(self, folder)
            self.assertIn("## The one next step\n\nOpen both addresses now", text)
            self.assertIn("Start no other release", text)


    def test_an_early_copy_tells_what_happened_and_promises_no_way_back(self):
        """TAR-1: direction 381, C1-2391. Where a cancel cost the full record, the early copy fills the page. A full record always comes first."""
        for full, early in ((False, True), (True, False)):
            with tempfile.TemporaryDirectory() as root:
                folder = Path(root)/"record"
                for at, step in ((folder, "the full one"), (Path(root)/"record-early", "forward migration started")):
                    if at != folder or full:
                        at.mkdir()
                        rec = dict(run="21", stage="test", site="closed", sent="x", phase=step,
                                   creation_attempt="x", login="migrate_21", predecessor=dict(count=1),
                                   machine_name="migration-21", backup=dict(id="vs_1"))
                        if at == folder:
                            (at/"release.json").write_text(json.dumps(rec))
                        else:
                            (at/"early.json").write_text(json.dumps(dict(before_cleanup=rec)))
                text = FailedReleaseTests.written(self, folder)
            self.assertEqual("This is an early copy only" in text, early)
            self.assertIn("forward migration started" if early else "the full one", text)
            self.assertIn("vs_1", text)


class EvidenceJobTests(SimpleTestCase):
    def test_the_job_holds_no_secret_and_comes_after_the_release(self):
        """TAR-1: direction 379. It runs only for a bad end, cancelled runs too. It cannot reach Fly, delay the cleanup or wait for an approval."""
        for name, needs, upload in (("fly-trial.yml", "[test, promote]", "fly-${{ env.STAGE }}-"), ("way-back.yml", "[recovery, opening]", "way-back-failed-")):
            _, job = (ROOT/".github/workflows"/name).read_text(encoding="utf-8").split("\n  evidence:\n")
            self.assertIn(f"needs: {needs}\n", job)
            self.assertRegex(job, r"\n    if: always\(\) && \(.*'failure'.*'cancelled'")
            self.assertNotRegex(job, r"secrets|environment:|vars\.|concurrency|github\.token")
            self.assertNotRegex(job, r"\n  \w")
            early = name == "fly-trial.yml"
            self.assertEqual(job.count("continue-on-error: true"), 1 + early)
            self.assertEqual(job.count("timeout-minutes:"), 5 + early)
            self.assertIn(upload + "${{ github.run_id }}", job)
            self.assertIn("evidence-${{ github.run_id }}", job)
            self.assertIn("retention-days: 90", job)
        for name in ("subprocess", "urllib", "ops.fly", "TOKEN"):
            self.assertNotIn(name, (ROOT/"ops/fly/evidence.py").read_text(encoding="utf-8"))

    def test_the_early_copy_is_made_only_for_a_cancelled_run_and_before_its_cleanup(self):
        """TAR-1: direction 381, C1-2391. It has a name that the way back never asks for, and its failure stops nothing."""
        text = (ROOT/".github/workflows/fly-trial.yml").read_text(encoding="utf-8")
        for stage in ("test", "production"):
            before, after = text.split(f"name: early-fly-{stage}-${{{{ github.run_id }}}}\n")
            step = before.rsplit("      - name: ", 1)[1]
            for words in ("if: cancelled()\n", "continue-on-error: true\n", "timeout-minutes: 1\n"):
                self.assertIn(words, step)
            self.assertIn("if-no-files-found: ignore", after[:200])
            local = before.rsplit("      - name: Keep an early copy", 1)[1]
            self.assertIn("if: cancelled()", local.split("      - name: Verify cleanup", 1)[0])
            self.assertLess(local.index("evidence.py snapshot"), local.index("Verify cleanup after interruption"))
            self.assertLess(local.index("Verify cleanup after interruption"), local.index(f"name: fly-{stage}-"))
            self.assertIn("/record-early/early.json", after[:200])
        self.assertNotIn("early-fly", (ROOT/".github/workflows/way-back.yml").read_text(encoding="utf-8"))

    def test_the_sheet_agrees_with_the_code(self):
        """TAR-1: direction 379. Every exit code, every action of the way back and every phrase that the page sends him to is on the sheet."""
        sheet = (ROOT/evidence().SHEET).read_text(encoding="utf-8")
        for code, words in fly_migrate.EXITS.items():
            self.assertIn(f"| {code} | {words.rstrip('.')} |", sheet)
        actions = set(re.findall(r"-f action=([\w-]+)", sheet))
        self.assertEqual(actions, {"hold-code", "open-code", "hold-data", "open-data", "try-login"})
        for heading in ("## A. ", "## B. ", "## C. ", "## 2. "):
            self.assertEqual(sheet.count("\n" + heading), 1)
        self.assertIn("NOT TRIED", sheet)

    def test_the_sheet_shows_the_backups_times_in_utc(self):
        """TAR-1: direction 383, RS-36. PowerShell 7 turns a record's time into local time. In summer that is an hour off Fly's list, and B2 says stop on doubt."""
        sheet = (ROOT/evidence().SHEET).read_text(encoding="utf-8")
        for name in ("started_at", "finished_at"):
            self.assertEqual(sheet.count("$rec.backup." + name), 1)
            self.assertIn(f"$(([DateTimeOffset]$rec.backup.{name}).UtcDateTime.ToString('u'))", sheet)
