"""Fly B protected release controls. Synthetic times and metadata only."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import textwrap
from unittest.mock import MagicMock, Mock, patch

from django.test import SimpleTestCase

from intevia import fly_notice as server
from ops.fly import windows as w

with patch.dict(os.environ, RUNNER_TEMP=".", GITHUB_EVENT_NAME="workflow_dispatch", FLY_OPERATION="promote-production"):
    from ops.fly import release as r


ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
IMAGE = "sha256:" + "b" * 64


def stamp(day=18, hour=20, minute=45):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc).timestamp())


T = stamp()


def settings(t=T, kind="code", duration=600, *, initial=False, widths=None):
    phases = dict.fromkeys(w.PHASES, 80)
    phases["check"] += duration - 600
    schedule = dict(setting="T-23477", version="synthetic", measured=True, approved=True,
                    exceeded=False, valid_from=t-90000, expires=t+90000,
                    reserve=40, dispatch_ms=20, code=phases, migration=phases,
                    widths=widths or dict(lead=120, trail=60, full=540, diff=420, incr=180))
    start, end = next(((l, b) for l, b in w.gaps(t, schedule["widths"]) if l <= t < b), (t, t+1))
    cutoff = min(t+300, end-duration)
    digest = "initial" if initial else IMAGE
    return dict(GITHUB_SHA=SHA, PREVIOUS_PRODUCTION_DIGEST=digest, RELEASE_KIND=kind,
                EVERY_ROW="no", WINDOW_CONFIRMED="true", BACKUP_WINDOWS=json.dumps(schedule),
                WARNING_PLAN="|".join((SHA, digest, str(t), str(cutoff), "empty-proved" if initial else "live")))


# The sample windows in this module give every phase 80 seconds, and every number in its tests hangs on that.
# A real window must give far more (ops/fly/windows.py LIMITS), so these tests run with the limits set to the
# samples' own 80 seconds. The real limits are tried in tests/test_fly_room_to_finish.py.
SAMPLE_LIMITS = {kind: {"forward": 80, "cleanup": 80} for kind in ("code", "migration")}


def sample_limits():
    return patch.object(w, "LIMITS", SAMPLE_LIMITS)


_sample = sample_limits()


def setUpModule():
    _sample.start()


def tearDownModule():
    _sample.stop()


def change(env, key, **updates):
    data = json.loads(env[key])
    data.update(updates)
    env[key] = json.dumps(data)


class WindowTests(SimpleTestCase):
    def test_weekday_saturday_sunday_both_kinds(self):
        """Check weekday and weekend starts for both release kinds."""
        for day in (16, 19, 20):
            for kind in ("migration", "code"):
                for hour, minute in ((14, 20), (20, 45), (0, 20)):
                    t = stamp(day, hour, minute)
                    admitted = w.admission(settings(t, kind), t-2000)
                    self.assertEqual((admitted["target"], admitted["kind"]), (t, kind))
                    self.assertEqual(admitted["longest"], 2940)
                    self.assertEqual(admitted["end"], t-minute*60+3480)

    def test_backup_event_types_delay_and_half_open_edges(self):
        """Check each backup interval, its delay and the half-open endpoints."""
        for hour, duration in ((0, 540), (6, 420), (12, 420), (18, 420), (23, 180)):
            event = stamp(18, hour, 0)
            gaps = w.gaps(event, json.loads(settings()["BACKUP_WINDOWS"])["widths"])
            end = event + 300 + duration + 60
            def safe(at):
                return any(a <= at < b for a, b in gaps)
            self.assertFalse(safe(event-120))
            self.assertFalse(safe(event))
            self.assertFalse(safe(event+300))
            self.assertFalse(safe(end-1))
            self.assertTrue(safe(end))
            self.assertTrue(any(b == event-120 for _, b in w.gaps(event-121,
                                json.loads(settings()["BACKUP_WINDOWS"])["widths"])))

    def test_touching_blanks_and_midnight(self):
        """Merge touching exclusions and carry them across midnight."""
        widths = dict(full=3120, diff=3300, incr=180, lead=120, trail=60)
        self.assertFalse(any(a <= stamp(18, 0, 59) < b for a, b in w.gaps(T, widths)))
        self.assertFalse(any(a <= stamp(18, 7, 0) < b for a, b in w.gaps(T, widths)))
        t = stamp(18, 23, 45)
        slot = w.admission(settings(t), t-1200)
        self.assertEqual(slot["end"], stamp(19, 0, 0)-120)

    def test_original_announcement_remains_unsafe_after_wait(self):
        """Waiting cannot make an unsafe announced minute valid."""
        t = stamp(16, 14, 1)
        for kind in ("migration", "code"):
            with self.assertRaises(SystemExit) as error:
                w.admission(settings(t, kind), t+1000, preparing=False)
            self.assertEqual(str(error.exception), "Production release not started. The proposed closure at "
                             "14:01:00 UTC on 2026-12-16 is inside a backup window. Nothing was changed. "
                             "Announce a new slot and start again.")

    def test_strict_fit_and_lost_room(self):
        """Require a strict fit and refuse a start after the remaining room expires."""
        w.admission(settings(duration=779), T-1500)
        for duration in (780, 781):
            with self.assertRaisesRegex(SystemExit, "not enough room"):
                w.admission(settings(duration=duration), T-1500)
        slot = w.admission(settings(), T-1500)
        self.assertEqual(slot["cutoff"], T+180)
        w.actual(slot, T+179.999)
        for late in (180, 181):
            with self.assertRaises(SystemExit) as error:
                w.actual(slot, T+late)
            self.assertEqual(str(error.exception), f"Production release not started. At 20:48:0{late-180} UTC "
                             "on 2026-12-18 there is not enough room before the next backup window at "
                             "20:58:00 UTC on 2026-12-18. Nothing was changed. Announce a new slot and start again.")

    def test_no_slot_and_unapproved_or_expired_bounds(self):
        """Reject absent slots and missing, expired or unapproved measurements."""
        with self.assertRaisesRegex(SystemExit, "No announced minute"):
            w.admission(settings(duration=2940), T-1500)
        for edits in (dict(approved=False), dict(measured=False), dict(exceeded=True),
                      dict(expires=T-1600), dict(reserve=0), dict(dispatch_ms=0.1)):
            env = settings()
            change(env, "BACKUP_WINDOWS", **edits)
            with self.assertRaises(SystemExit):
                w.admission(env, T-1500)
        with self.assertRaises(SystemExit):
            w.admission(dict(settings(), BACKUP_WINDOWS=""), T-1500)

    def test_announcement_priority_and_early_admission(self):
        """Check the announcement first and enforce both preparation limits."""
        env = settings(stamp(16, 14, 1))
        env["GITHUB_SHA"] = "f" * 40
        for raw, result in (("", w.MISSING), ("{", w.MISSING), (env["WARNING_PLAN"], w.WRONG)):
            with self.assertRaises(SystemExit) as error:
                w.admission(dict(env, WARNING_PLAN=raw), T)
            self.assertEqual(str(error.exception), result)
        for k in ("PREVIOUS_PRODUCTION_DIGEST", "RELEASE_KIND", "EVERY_ROW", "WINDOW_CONFIRMED"):
            with self.assertRaises(SystemExit):
                w.admission(dict(settings(), **{k: "other"}), T-2000)
        w.admission(settings(), T-2700)
        w.admission(settings(), T-1020)
        with self.assertRaisesRegex(SystemExit, "too early to prepare"):
            w.admission(settings(), T-2700.01)
        with self.assertRaisesRegex(SystemExit, "too little time"):
            w.admission(settings(), T-1019)

    def test_full_allowance_default_and_non_default(self):
        """Check both edges of the five-minute start allowance at two announced times."""
        for t in (T, stamp(16, 14, 20)):
            slot = w.admission(settings(t, widths=dict(full=1, diff=1, incr=1, lead=1, trail=1),
                                        duration=530), t-1200)
            with self.assertRaises(SystemExit) as early:
                w.actual(slot, t-1)
            self.assertEqual(str(early.exception), "Production release not started. This release cannot start "
                             f"before the announced time of {w.utc(t, True)}. Nothing was changed.")
            for offset in (0, 60, 299, 299.999):
                w.actual(slot, t+offset)
            for delta in (300, 301):
                with self.assertRaises(SystemExit) as late:
                    w.actual(slot, t+delta)
                self.assertEqual(str(late.exception), f"Production release not started. It is {w.utc(t+delta)}. "
                                 f"This release was announced for {w.utc(t, True)}. The start allowance has ended. "
                                 "Nothing was changed. Announce a new slot and start again.")

    def test_busy_requires_proof_at_each_cutoff(self):
        """Require evidence of a busy cluster at each applicable cutoff."""
        for t, label in ((T, "20:48:00"), (stamp(16, 14, 20), "14:25:00")):
            slot = w.admission(settings(t), t-1100)
            cutoff = slot["cutoff"]
            with self.assertRaises(SystemExit) as ordinary:
                w.actual(slot, cutoff)
            self.assertNotIn("still busy", str(ordinary.exception))
            with self.assertRaises(SystemExit) as busy:
                w.actual(slot, cutoff, busy=True)
            self.assertEqual(str(busy.exception), "Production release not started. Fly was still busy with "
                             f"a backup at {label} UTC. Nothing was changed. Announce a new slot and start again.")

    def test_database_approval_is_checked_before_checkout_and_again_in_the_runner(self):
        """Direction 532. Both admission copies read the same approval and apply identical rules."""
        workflow = (ROOT / r.WORKFLOW).read_text(encoding="utf-8")
        inline = workflow.split("python3 -I - <<'ADMISSION'\n", 1)[1].split("          ADMISSION\n", 1)[0]
        self.assertEqual(textwrap.dedent(inline), Path(w.__file__).read_text(encoding="utf-8"))
        self.assertEqual(workflow.count("BEGIN_DATABASE: ${{ vars.BEGIN_DATABASE }}"), 3)

    def test_initial_is_not_permission_to_begin(self):
        """Direction 532. Only the protected word for this site and commit authorises an empty start."""
        env = settings(kind="migration", initial=True)
        self.assertNotIn("begin_database", w.admission(env, T-1100))
        word = f"production:{SHA}:begin"
        self.assertTrue(w.admission(dict(env, BEGIN_DATABASE=word), T-1100)["begin_database"])
        for bad in ("begin", f"test:{SHA}:begin", word.replace(SHA, "f"*40)):
            with self.assertRaises(SystemExit):
                w.admission(dict(env, BEGIN_DATABASE=bad), T-1100)
        with self.assertRaises(SystemExit):
            w.admission(dict(settings(kind="migration"), BEGIN_DATABASE=word), T-1100)

    def test_production_may_begin_after_an_ordinary_test_release(self):
        """Ruling AMG. Production's beginning does not ask the test site to be emptied again."""
        proof = dict(previous_digest="initial", every_row="no", impact_declaration=SHA + ":no", window_confirmed=True,
                     smoke="no previous production", smoke_digest=IMAGE, smoke_schema="0001_head")
        record = dict(commit=SHA, app=r.PROD, digest=IMAGE, slot=dict(begin_database=True))
        with patch.object(r, "ENV", settings(kind="migration", initial=True)), patch.object(r, "fleet", return_value=[]), \
                patch.object(r, "HEAD", ".+"):
            r.plan(record, True, proof)
        self.assertTrue(record["begin_database"])

    def test_changed_cutoff_and_first_installation(self):
        """Recheck the first installation slot and reject a changed cutoff."""
        env = settings(kind="migration", initial=True)
        slot = w.admission(env, T-1100)
        self.assertEqual(slot, w.admission(env, T, preparing=False))
        with self.assertRaisesRegex(SystemExit, "First installation"):
            w.admission(dict(env, RELEASE_KIND="code"), T-1100)
        change(env, "BACKUP_WINDOWS", reserve=60)
        with self.assertRaisesRegex(SystemExit, "cutoff"):
            w.admission(env, T, preparing=False)

    def test_whole_provider_second_transit_stale_and_backwards(self):
        """Allow for provider timestamp precision and reject stale or reversed time."""
        slot = w.admission(settings(), T-1400)
        # The Date may be behind by the one allowance, so the last second that still leaves room is five earlier.
        late = 178 - r.FLY_DATE_BEHIND_SECONDS
        for offset, transit, accepted in ((0, .1, True), (late, .2, True), (late + 1, .2, False), (180, 0, False)):
            with patch("ops.fly.release.time.time", return_value=T+offset+.2), \
                    patch("ops.fly.release.time.monotonic", return_value=100):
                timer = r.Timing(dict(slot=slot))
                timer.dated(datetime.fromtimestamp(T+offset, timezone.utc), 100-transit)
                if accepted:
                    timer.dispatch()
                else:
                    with self.assertRaises(SystemExit):
                        timer.dispatch()
                for invalid in (T+offset-2-r.FLY_DATE_BEHIND_SECONDS, T+offset+1):
                    with self.assertRaises(SystemExit):
                        timer.dated(datetime.fromtimestamp(invalid, timezone.utc), 99.9)
                with self.assertRaises(SystemExit):
                    timer.dated(datetime.fromtimestamp(T+offset, timezone.utc), 89)

    def test_flys_measured_dates_pass_and_a_refusal_keeps_its_figures(self):
        """Fly's five measured replies, 1.4 to 2.3 seconds behind, pass; a Date too far behind or ahead is refused with its figures kept."""
        first = datetime(2026, 12, 23, 17, 19, 21, tzinfo=timezone.utc).timestamp()
        # Seconds after the first Date, seconds the Date was behind the runner at the reply, round trip.
        replies = ((0, 1.81, 1.01), (3, 2.31, .44), (7, 2.25, .93), (12, 1.45, 1.20), (16, 1.41, .95))
        record = {}
        with patch.object(r.time, "time", return_value=first) as wall, \
                patch.object(r.time, "monotonic", return_value=100) as tick:
            timer = r.Timing(record)

            def reply(second, behind, trip):
                wall.return_value, tick.return_value = first + second + behind, 100 + second + behind
                date = datetime.fromtimestamp(first + second, timezone.utc)
                return date, lambda: timer.dated(date, tick.return_value - trip)

            self.assertEqual(r.FLY_DATE_BEHIND_SECONDS, 5)
            for second, behind, trip in replies:
                with self.subTest(second=second):
                    self.assertEqual(behind >= 1 + trip, second in (3, 7), "Reads 2 and 3 are the two the one-second rule refused.")
                    date, read = reply(second, behind, trip)
                    read()
                    self.assertEqual((record["provider_at"], record["runner_at"]), (date.isoformat(), wall.return_value))
                    self.assertAlmostEqual(record["transit"], trip, places=5)
            for second, behind, trip in ((20, 6.5, .5), (30, -.2, .5)):
                with self.subTest(second=second):
                    date, read = reply(second, behind, trip)
                    with self.assertRaisesRegex(SystemExit, "provider clock is uncertain"):
                        read()
                    self.assertEqual((record["provider_at"], record["runner_at"]), (date.isoformat(), wall.return_value),
                                     "A refused reply must leave its Date and the runner's time in the record.")
                    self.assertAlmostEqual(record["transit"], trip, places=5)

    def test_phase_exceeded_blocks_next_action(self):
        """Stop the next action when the current phase exceeds its budget."""
        record = dict(slot=w.admission(settings(), T-1100))
        with patch("ops.fly.release.time.time", return_value=T+.1) as wall, \
                patch("ops.fly.release.time.monotonic", return_value=100) as tick:
            timer = r.Timing(record)
            timer.dated(datetime.fromtimestamp(T, timezone.utc), 99.95)
            timer.dispatch()
            tick.return_value += 81
            wall.return_value += 81
            with self.assertRaisesRegex(SystemExit, "budget"):
                timer.enter("copies")
            self.assertEqual(record["overrun"], "close")


class RunnerEvidenceTests(SimpleTestCase):
    def setUp(self):
        env = patch.dict(os.environ, RUNNER_TEMP=".", MPG_CLUSTER_ID=r.LEGACY_PRODUCTION)
        env.start()
        self.addCleanup(env.stop)
        stage = patch.object(r, "STAGE", "production")
        stage.start()
        self.addCleanup(stage.stop)

    def test_fresh_blocker_refuses_without_a_deploy(self):
        """Refuse a new blocker before dispatching a deployment."""
        operator = SimpleNamespace(timing=None, authorise=Mock(side_effect=SystemExit("New blocker.")))
        with patch.object(r, "command") as command, self.assertRaisesRegex(SystemExit, "New blocker"):
            r.deploy({"app": r.PROD}, Mock(), "", IMAGE, "closed", operator)
        command.assert_not_called()

    def test_request_then_verification_markers(self):
        """A failed deployment reports the requested transition without claiming verification."""
        for mode, expected in (("closed", "closing"), ("check", "checking"), ("live", "opening")):
            record = dict(site="before" if mode == "closed" else "closed", app=r.PROD,
                          stage="production", database_target="production:" + r.LEGACY_PRODUCTION)
            saved = []
            operator = SimpleNamespace(timing=None, authorise=Mock(), close_by=float("inf"),
                                       owner=dict(target=T, expiry=T+360))
            with patch.object(r, "command", side_effect=OSError), patch("time.time", return_value=T), \
                    self.assertRaises(OSError):
                r.deploy(record, lambda _: saved.append(record["site"]), "", IMAGE, mode, operator)
            self.assertEqual(saved, [expected])
            record["errors"] = ["Transport failed."]
            self.assertTrue(r.status_message(record)[0].endswith(r.UNKNOWN))

    def test_eight_closed_stops_short_endings_and_conflict(self):
        """Report each backup stop with one closed-site instruction and the error count."""
        causes = (w.CLOCK, "Fly returned an incomplete backup list.", "The earlier backup inventory changed.",
                  "The requested full backup is missing or more than one appeared.",
                  "The full backup identity changed after the request.",
                  "The full backup failed or its status is unknown.",
                  "No completed full backup was confirmed within the time limit.",
                  "The verified full backup could not be confirmed again.",
                  "Ambiguous backup listing.", "New backup's times or size missing or invalid.",
                  "New backup's times fall outside the request.",
                  "Backup history changed or another full appeared during closure. Check Fly.")
        source = Path(r.__file__).read_text(encoding="utf-8") + Path(w.__file__).read_text(encoding="utf-8")
        for cause in causes:
            self.assertIn(cause, source)
            message, detail = r.status_message(dict(site="closed", errors=["release: "+cause, "cleanup"]))
            self.assertEqual(message, cause+" "+r.CLOSED)
            self.assertEqual(message.count(r.CLOSED), 1)
            self.assertIn("1 additional", detail)

    def test_login_migration_and_interruption(self):
        """Describe the actual site state after login, migration or interruption failures."""
        for cause in ("Check leftover migration login.", "Forward migration failed.",
                      "Release interrupted.", "Cleanup failed.", "The reviewed closure budget was exceeded."):
            for site, suffix in (("closed", r.CLOSED), ("opening", r.UNKNOWN), ("reopened", r.LIVE)):
                line, _ = r.status_message(dict(site=site, errors=[cause]))
                self.assertEqual(line, cause + " " + suffix)
                self.assertNotIn("Nothing was changed", line)

    def test_refusal_and_clearance(self):
        """Only claim safety when closure and warning clearance permit it."""
        record = dict(site="before", errors=["release: "+w.WRONG])
        self.assertEqual(r.status_message(record)[0], w.WRONG)
        record["clearance"] = "unconfirmed"
        line, _ = r.status_message(record)
        self.assertEqual(line, w.WRONG.replace(w.SAFE, " "+r.UNCLEARED))
        self.assertNotIn(w.SAFE, line)
        record["site"] = "closed"
        self.assertTrue(r.status_message(record)[0].endswith(r.CLOSED))
        self.assertNotIn(w.SAFE, r.status_message(record)[0])

    def test_recovery_counts_escaped_diagnostic_bytes(self):
        """RS-13. A valid diagnostic must leave recovery evidence readable."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "release.json"
            phases = [dict(phase="waiting for one completed full backup", started_at="2026-12-26T00:00:00.000Z",
                           ended_at="2026-12-26T00:00:00.000Z")] * 70
            path.write_text(json.dumps(dict(run="7", stage=r.STAGE, release_app=r.RELEASE,
                                            site="closing", phase="closing", phase_times=phases)))

            def capture(item, save):
                item["migration_cause"] = "Forward migration failed. TestError: " + "\U00010400" * 790
                save("release diagnostic captured")

            with patch.object(r, "RECORD", path), patch.object(r, "ENV", {"GITHUB_RUN_ID": "7"}), \
                    patch.object(r, "incident", side_effect=capture), self.assertRaises(r.ReportedError):
                r.recover()
            self.assertLess(path.stat().st_size, 16384)
            saved = json.loads(path.read_bytes())
            self.assertEqual(saved["run"], "7")
            self.assertEqual(saved["migration_cause"], "Forward migration failed. TestError: " + "\U00010400" * 790,
                             "The lists are shortened first. The reason is kept nowhere else.")

    def test_recovered_notes_and_ordered_cleanup(self):
        """Keep recovered notes separate and preserve cleanup failures in order."""
        record = dict(site="closed", phase="login", errors=["Forward migration failed."],
                      machine_name="migration-22", creation_attempt=True)
        r.remember(record, Mock(), "recovered", ValueError("private"), note=True)
        with patch.object(r, "remove", side_effect=ValueError("private")), \
                patch.object(r, "retire", side_effect=RuntimeError("private")), \
                self.assertRaises(r.ReportedError) as exc:
            r.cleanup(record, Mock())
        self.assertEqual(len(record["notes"]), 1)
        self.assertEqual(len(record["errors"]), 3)
        self.assertIn("Machine cleanup", record["errors"][1])
        self.assertIn("login cleanup", record["errors"][2])
        self.assertNotIn("private", json.dumps(record))
        self.assertIn("2 additional errors", str(exc.exception))
        self.assertIn("Inspect the release Machine and login", str(exc.exception))

    def test_failed_row_start_and_ordered_measurement(self):
        """Distinguish a valid start from a completed backup with ordered times and size."""
        failed = dict(status="failed", started_at="2026-12-16T00:00:00Z")
        self.assertTrue(r.started(failed))
        self.assertIsNone(r.measured(failed))
        for bad in (None, "2026-02-30T00:00:00Z", "unknown"):
            self.assertFalse(r.started(dict(failed, started_at=bad)))
        done = dict(failed, status="completed", finished_at="2026-12-16T00:00:01Z", size_bytes=1)
        self.assertTrue(r.measured(done))
        for size in (0, -1, True, 1.5):
            self.assertIsNone(r.measured(dict(done, size_bytes=size)))

    def test_only_same_pending_row_supports_cutoff_diagnosis(self):
        """Only the same pending ID on this run's approved cluster can support the cutoff cause."""
        slot = w.admission(settings(), T-1300)
        cutoff = slot["cutoff"]
        timer = Mock(slot=slot)
        timer.now.return_value = cutoff+1
        for name in ("original", "other"):
            record = dict(stage="production", database_target="production:" + r.LEGACY_PRODUCTION,
                          _pending=["original"], busy_observed=datetime.fromtimestamp(
                cutoff-1, timezone.utc).isoformat(), clearance="confirmed",
                errors=["release: "+w.refusal("room", cutoff, T, slot["end"], cutoff)])
            listing = dict(data=[dict(id=name, status="pending", type="full")])
            with patch.object(r.warning, "bounded", return_value=[
                    (listing, datetime.fromtimestamp(cutoff+1, timezone.utc))]):
                r.confirm_wait(record, timer)
            self.assertEqual("still busy" in record["errors"][0], name == "original")

    def test_workflow_placement_and_identical_inline_sources(self):
        """The promote job checks the triggering actor before admission and checkout, and its inline admission script equals the warning module."""
        folder = ROOT / ".github/workflows"
        workflow = (folder/"fly-trial.yml").read_text(encoding="utf-8")
        promotion = workflow.split("  promote:", 1)[1]
        self.assertLess(promotion.index("GITHUB_TRIGGERING_ACTOR"), promotion.index("Admit the announced"))
        self.assertLess(promotion.index("Admit the announced"), promotion.index("uses: actions/checkout"))
        self.assertEqual(workflow.count("retention-days: 90"), 5)
        self.assertEqual(workflow.count("group: intevia-fly-release"), 3)
        self.assertIn("timeout-minutes: 180", promotion)
        self.assertNotIn("TEST_SNAPSHOT_TOKEN", promotion)
        body = promotion.split("<<'ADMISSION'\n", 1)[1].split("          ADMISSION\n", 1)[0]
        self.assertEqual(textwrap.dedent(body), Path(w.__file__).read_text(encoding="utf-8"))

    def backup_path(self, events, *, consume=False, early=False, reply=None, doubtful=0, dated=None):
        """Exercise the production reader, identity checks and re-observation with a fake transport.

        Lists read before the request are dated T+10 and those after it T+40. reply is what Fly answers to
        the request. doubtful is how many of the first reads carry a Date the clock rule refuses.
        Each list after the request is dated a second later than the one before, from T+40, unless dated gives
        the seconds after T for each of them in turn."""
        record = dict(stage="production", database_target="production:" + r.LEGACY_PRODUCTION, run="22", site="before")
        timer = Mock(slot=w.admission(settings(), T-1200))
        timer.now.return_value = T
        timer.limit.side_effect = lambda end: end
        done = dict(id="old", type="diff", status="completed", size_bytes=2,
                    started_at="2026-12-18T12:00:00Z", finished_at="2026-12-18T12:01:00Z")
        # The site is certainly shut by T+16: the last list before the request, dated T+10, plus the allowance.
        full = dict(done, id="new", type="full", started_at="2026-12-18T20:45:20Z",
                    finished_at="2026-12-18T20:45:22Z")
        rows = dict(base=dict(data=[done]), ambiguous=dict(data=[done, done]), incomplete={},
                    pending=dict(data=[done, dict(full, status="pending")]),
                    competing=dict(data=[done, full, dict(full, id="other")]),
                    changed=dict(data=[dict(done, size_bytes=5), full]), conflict=dict(data=[done, full]),
                    failed=dict(data=[done, dict(full, status="failed")]),
                    size=dict(data=[done, dict(full, size_bytes=0)]),
                    early=dict(data=[done, dict(full, started_at="2026-12-18T20:45:16Z")]),
                    good=dict(data=[done, full]), switch=dict(data=[done, dict(full, id="other")]),
                    altered=dict(data=[done, dict(full, size_bytes=5)]),
                    bad_start=dict(data=[done, dict(full, status="failed", started_at=None)]))
        schedule = iter(events)
        calls = []
        def api(url, token, method="GET", *args, **kwargs):
            calls.append(method)
            if method == "POST":
                return reply
            after = calls.count("GET") - calls.index("POST") - 1 if "POST" in calls else None
            at = 10 if after is None else dated[after] if dated else 40 + after
            return rows[next(schedule)], datetime.fromtimestamp(T+at, timezone.utc)

        if doubtful:
            timer.dated.side_effect = [SystemExit(w.CLOCK)]*doubtful + [None]*40

        def close(deadline, fresh):
            fresh()
            record["site"] = "closed"

        with patch.object(r, "api", side_effect=api), patch.object(r.time, "sleep"), \
                patch.object(r.warning, "bounded", side_effect=lambda items, op, end: [op(items[0])]):
            try:
                check = r.named_backup(record, Mock(), close, timer, early=early)
                if consume:
                    check("before_login")
                    check("before_send")
            except SystemExit as error:
                record["errors"] = ["release: "+str(error)]
        return record, calls

    def test_three_identical_reads_before_closure_and_single_full(self):
        """Verify the stable baseline and recheck the single new full backup."""
        record, calls = self.backup_path(["base"]*4+["good"]*4, consume=True)
        self.assertEqual(calls, ["GET"]*4+["POST"]+["GET"]*4)
        self.assertEqual(record["backup"]["id"], "new")
        self.assertIn("before_send", record)

    def test_early_reading_stops_a_faulty_list_and_keeps_nothing(self):
        """Before the wait one reading stops a faulty backup list; a good or busy list passes, asks for nothing and keeps nothing."""
        for event in ("base", "pending"):
            with self.subTest(event=event):
                record, calls = self.backup_path([event], early=True)
                self.assertEqual((calls, record["site"]), (["GET"], "before"), "The early reading must read once and close nothing.")
                self.assertFalse({"errors", "backup", "baseline_at", "_pending", "busy_observed"} & record.keys(),
                                 "The early reading must bind nothing for the closing time.")
        for event, cause in (("ambiguous", "Ambiguous backup listing"), ("incomplete", "incomplete backup list"),
                             ("bad_start", "Backup times or size missing or invalid")):
            with self.subTest(event=event):
                record, calls = self.backup_path([event], early=True)
                self.assertEqual(calls, ["GET"])
                self.assertIn(cause, record["errors"][0])

    def test_new_blocker_and_idle_reset_on_activity(self):
        """Reset idle evidence after activity and stop if a new blocker appears."""
        record, calls = self.backup_path(["base", "base", "pending"])
        self.assertEqual(record["site"], "before")
        self.assertNotIn("POST", calls)
        self.assertIn("Idle backup evidence changed", record["errors"][0])
        record, calls = self.backup_path(["base", "pending"]+["base"]*4+["good"]*2)
        self.assertEqual(calls.index("POST"), 6)
        self.assertEqual(record["backup"]["id"], "new")

    def test_shared_listing_failures_before_and_after(self):
        """Reject ambiguous and incomplete inventories on either side of closure."""
        for event in ("ambiguous", "incomplete"):
            for count in (0, 3):
                record, calls = self.backup_path(["base"]*count+[event])
                self.assertNotIn("POST", calls)
                self.assertEqual(r.status_message(record)[0].endswith(r.CLOSED), count == 3)
        record, calls = self.backup_path(["bad_start"]*2)
        self.assertIn("Backup times or size missing or invalid. Site closure not attempted.", record["errors"][0])
        self.assertNotIn("POST", calls)

    def test_closed_conflict_and_actual_backup_falsifications(self):
        """Stop on a conflicting backup or a change in the confirmed evidence."""
        record, calls = self.backup_path(["base"]*3+["conflict"])
        self.assertNotIn("POST", calls)
        self.assertTrue(r.status_message(record)[0].endswith(r.CLOSED))
        for events, cause in ((["changed"], "earlier backup inventory changed"),
                              (["competing"], "missing or more than one"),
                              (["pending", "switch"], "identity changed"),
                              (["failed"], "failed or its status"),
                              (["size"], "times or size"),
                              (["early"], "outside the request"),
                              (["good", "altered"], "could not be confirmed again")):
            record, calls = self.backup_path(["base"]*4+events)
            self.assertEqual(calls.count("POST"), 1)
            line = r.status_message(record)[0]
            self.assertIn(cause, line)
            self.assertTrue(line.endswith(r.CLOSED))

    def test_addresses_and_checkout_contract(self):
        """Match the trial domains and checkout rules to their reviewed files."""
        from intevia.fly_notice import HOSTS
        import tomllib
        for stage, file, domain in (("test", "fly.toml", "alpha.openintevia.dev"),
                                    ("production", "fly.production.toml", "alpha.openintevia.app")):
            config = tomllib.loads((ROOT/file).read_text(encoding="utf-8"))
            hosts = [domain, config["app"]+".fly.dev"]
            self.assertEqual(set(HOSTS[stage]), set(hosts))
            self.assertEqual(config["env"]["ALLOWED_HOSTS"], ",".join(hosts))
            self.assertEqual(config["env"]["CSRF_TRUSTED_ORIGINS"], ",".join("https://"+h for h in hosts))
        self.assertEqual((ROOT/".gitattributes").read_text(encoding="utf-8").splitlines()[-3:],
                         ["Dockerfile text eol=lf", "*.dockerignore text eol=lf", "*.toml text eol=lf"])

    def test_fractional_margins_round_outwards(self):
        """Round fractional backup margins outwards."""
        env = settings()
        widths = dict(full=539.01, diff=419.2, incr=179.9, lead=119.2, trail=59.1)
        change(env, "BACKUP_WINDOWS", widths=widths)
        slot = w.admission(env, T-1300)
        self.assertEqual((slot["longest"], slot["cutoff"]), (2940, T+180))

    def snapshot_poll(self, record, polls, *, baselines=None):
        date = datetime.fromtimestamp(T, timezone.utc)
        replies = [*(baselines if baselines is not None else [[], []]), (None, date), *polls]
        self.snapshot_api = Mock(side_effect=replies)
        self.clock = Mock()
        self.clock.monotonic.return_value = 0

        def advance(seconds):
            self.clock.monotonic.return_value += seconds

        self.clock.sleep.side_effect = advance
        with patch.multiple(r, STAGE="test", test_volume=Mock(return_value="vol_db"),
                            api=self.snapshot_api, time=self.clock, now=Mock(return_value=date)):
            r.volume_snapshot(record, Mock(), "vol_db", Mock())

    def test_snapshot_read_uses_the_remaining_seconds(self):
        """C1-1953. Even the final snapshot read ends inside 600 seconds. The request goes only once."""
        record = dict(stage="test")
        with patch.object(r, "ended", side_effect=lambda seconds, operation: operation()) as calls:
            self.snapshot_poll(record, [[]] * 119 + [[dict(id="vs_new", status="created",
                               created_at=datetime.fromtimestamp(T, timezone.utc).isoformat())]])
        self.assertEqual([c.args[0] for c in calls.call_args_list[-2:]], [5, 5])
        self.assertEqual(sum(len(c.args) > 2 for c in self.snapshot_api.call_args_list), 1)

    def test_transient_snapshot_listing_then_created(self):
        """An unusable poll waits once and the next unique created snapshot succeeds without another POST."""
        row = dict(id="vs_fresh", status="created", created_at=datetime.fromtimestamp(T, timezone.utc).isoformat())
        for bad in (None, {}, "pending", json.JSONDecodeError("fixture", "", 0),
                    [None], [{}], [dict(id=42)], [dict(id="bad")], [row, row]):
            with self.subTest(reply=bad):
                record = dict(stage="test")
                self.snapshot_poll(record, [bad, [row]])
                self.assertEqual(record["backup"], dict(row, type="volume", volume="vol_db"))
                self.assertNotIn("snapshot_listings", record)
                self.clock.sleep.assert_called_once_with(5)
                self.assertEqual([c.args[2] for c in self.snapshot_api.call_args_list if len(c.args) > 2], ["POST"])

    def test_one_bad_answer_while_the_snapshot_is_awaited_does_not_end_the_release(self):
        """TAR-1: direction 354, O3 of return 323. A failed look is made again, and the snapshot is asked once."""
        row = dict(id="vs_fresh", status="created", created_at=datetime.fromtimestamp(T, timezone.utc).isoformat())
        for bad in (TimeoutError(), ConnectionResetError(), r.HTTPError("u", 502, "x", {}, None),
                    r.UnclearAnswer("Unconfirmed Fly response.")):
            with self.subTest(bad=repr(bad)):
                record = dict(stage="test")
                self.snapshot_poll(record, [bad, [row]])
                self.assertEqual(record["backup"]["id"], "vs_fresh")
                self.assertEqual(sum(len(c.args) > 2 for c in self.snapshot_api.call_args_list), 1)

    def test_one_bad_answer_to_the_volume_check_does_not_end_the_release(self):
        """TAR-1: direction 354, O3 of return 323. The check after the snapshot shows as made is made again."""
        row = dict(id="vs_fresh", status="created", created_at=datetime.fromtimestamp(T, timezone.utc).isoformat())
        with patch.object(r, "within", side_effect=self.first_volume_check_fails()):
            record = dict(stage="test")
            self.snapshot_poll(record, [[row], [row]])
        self.assertEqual(record["backup"]["id"], "vs_fresh")

    def first_volume_check_fails(self):
        real, failed = r.within, []

        def call(deadline, operation, *args):
            if getattr(r, "test_volume") is operation and not failed:
                failed.append(True)
                raise TimeoutError()
            return real(deadline, operation, *args)
        return call

    def test_unusable_snapshot_deadline_keeps_latest_bounded_answers(self):
        """Unusable replies stop at 600 seconds with ambiguity and at most the last twenty safe answers."""
        record = dict(stage="test")
        with self.assertRaisesRegex(SystemExit, r"^Ambiguous test snapshot listing\.$"):
            self.snapshot_poll(record, [None] * 119 + [[dict(id="bad", extra="omit")] * 12])
        self.assertEqual(self.clock.monotonic.return_value, 600)
        self.assertEqual(self.snapshot_api.call_count, 123)
        answers = record["snapshot_listings"]
        self.assertEqual(len(answers), 20)
        self.assertEqual(answers[0]["type"], "NoneType")
        self.assertEqual(answers[-1], dict(at="2026-12-18T20:45:00.000Z", type="list", rows=[{"id": "bad"}] * 10))
        self.assertNotIn("backup", record)

    def test_snapshot_competition_retains_only_allowed_fields(self):
        """Two new IDs still refuse immediately after a bad reply and disclose only the three bounded strings."""
        record = dict(stage="test")
        rows = [dict(id="vs_"+letter*80, status="running", created_at="x"*80,
                     extra="omit", headers={"nested": "omit"}) for letter in "ab"]
        with self.assertRaisesRegex(SystemExit, r"^Competing test snapshots\.$"):
            self.snapshot_poll(record, [[dict(id={"nested": "omit"})], rows])
        bad, final = record["snapshot_listings"]
        self.assertEqual(bad["rows"], [{}])
        self.assertEqual(final["rows"], [dict(id=row["id"][:64], status="running", created_at="x"*64)
                                         for row in rows])
        self.assertNotIn("omit", json.dumps(record))
        self.assertNotIn("backup", record)

    def test_snapshot_gap_preserves_identity_and_terminal_status(self):
        """An unusable answer cannot reset a known ID or turn an unknown status into a retry."""
        first = dict(id="vs_first", status="running")
        for final, reason in ((dict(first, id="vs_other"), "Test snapshot identity changed"),
                              (dict(first, status="unknown"), "Test snapshot failed or unknown")):
            with self.subTest(final=final):
                record = dict(stage="test")
                with self.assertRaisesRegex(SystemExit, reason):
                    self.snapshot_poll(record, [[first], None, [final]])
                self.assertEqual([a["rows"] for a in record["snapshot_listings"]], [[], [final]])
                self.assertNotIn("backup", record)

    def test_snapshot_record_budget_counts_json_escapes(self):
        """Escaped provider strings fit the evidence budget and leave room for the final refusal."""
        record = dict(stage="test", padding="x"*6400)
        before = len(json.dumps(record, separators=(",", ":")))
        rows = [dict(id="bad", status="\U0001f4be"*90, created_at="x"*90)] * 12
        with self.assertRaisesRegex(SystemExit, "Ambiguous test snapshot listing"):
            self.snapshot_poll(record, [rows]*120)
        after = len(json.dumps(record, separators=(",", ":")))
        self.assertLessEqual(after-before, 2048)
        self.assertLess(after+512, 8192)
        self.assertEqual(record["snapshot_listings"][-1]["rows"][0]["status"], "\U0001f4be"*64)

    def test_snapshot_baselines_never_retry_ambiguity(self):
        """An unusable listing on either side of closure refuses before the snapshot POST."""
        for listings in ([None], [[], None]):
            with self.subTest(count=len(listings)):
                record = dict(stage="test")
                with self.assertRaisesRegex(SystemExit, "Ambiguous test snapshot listing"):
                    self.snapshot_poll(record, [], baselines=listings)
                self.assertEqual(self.snapshot_api.call_count, len(listings))
                self.clock.sleep.assert_not_called()
                self.assertEqual(record["snapshot_listings"][-1]["type"], "NoneType")

    def test_volume_snapshot_uses_new_completed_id(self):
        """A missing, null Msg, null backup or matching acknowledgement selects only the new created ID."""
        date = datetime.fromtimestamp(T, timezone.utc)
        old = dict(id="vs_old", status="created")
        new = dict(id="vs_new", status="running")
        completed = dict(new, status="created", created_at=date.isoformat())
        for case, ack in (("absent", None), ("null Msg", {"Msg": None}), ("null backup", {"Msg": {"backup": None}}),
                          ("matched", {"Msg": {"backup": {"graph_id": new["id"]}}})):
            calls = [[old], [old], (ack, date), [old, new], [old, completed]]
            record = dict(stage="test")
            with self.subTest(reply=case), patch.object(r, "STAGE", "test"), \
                    patch.object(r, "test_volume", return_value="vol_db"), \
                    patch.object(r, "api", side_effect=calls) as transport, patch.object(r.time, "sleep"):
                try:
                    r.volume_snapshot(record, Mock(), "vol_db", Mock())
                except (AttributeError, SystemExit) as error:
                    self.fail(f"{case} blocked a valid listed snapshot with {type(error).__name__}")
                self.assertEqual(record["backup"], dict(completed, type="volume", volume="vol_db"))
                self.assertEqual(transport.call_count, len(calls))
                self.assertEqual(transport.call_args_list[2].args[2], "POST")

    def test_snapshot_refuses_wrong_ambiguous_failed_or_old(self):
        """Wrong ID, competing ID, failed status and a time just outside the allowance each prevent a receipt."""
        date = datetime.fromtimestamp(T, timezone.utc)
        complete = dict(id="vs_new", status="created", created_at=date.isoformat())
        stale = date - timedelta(seconds=1, microseconds=1)
        for case, rows in (("wrong", [dict(complete, id="vs_other")]),
                           ("competing", [complete, dict(complete, id="vs_second")]),
                           ("failed", [dict(complete, status="failed")]),
                           ("too early", [dict(complete, created_at=stale.isoformat())])):
            calls = [[], [], ({"Msg": {"backup": {"graph_id": complete["id"]}}}, date), rows]
            record = dict(stage="test")
            with self.subTest(reason=case), patch.object(r, "STAGE", "test"), \
                    patch.object(r, "test_volume", return_value="vol_db"), patch.object(r, "api", side_effect=calls):
                with self.assertRaises(SystemExit):
                    r.volume_snapshot(record, Mock(), "vol_db", Mock())
                self.assertNotIn("backup", record)

    def test_volume_must_be_attached_to_the_only_test_database_machine(self):
        """Only one attached volume qualifies across clean, destroyed, missing, detached and duplicate listings."""
        machine = dict(id="db", region="lhr", state="started")
        volume = dict(id="vol_db", region="lhr", state="created", attached_machine_id=machine["id"])
        gone = dict(volume, id="vol_gone", state="destroyed")
        with patch.object(r, "STAGE", "test"):
            for case, rows in (("clean", [volume]), ("destroyed", [gone, volume])):
                with self.subTest(layout=case), patch.object(r, "api", side_effect=[[machine], rows]):
                    try:
                        found = r.test_volume()
                    except SystemExit:
                        self.fail(f"{case} listing hid the only attached test volume")
                    self.assertEqual(found, volume["id"])
            for case, rows in (("missing", []), ("detached", [dict(volume, attached_machine_id="other")]),
                               ("duplicate", [volume, volume])):
                with self.subTest(layout=case), patch.object(r, "api", side_effect=[[machine], rows]), \
                        self.assertRaises(SystemExit):
                    r.test_volume()

    def test_first_test_snapshot_is_consumable_by_promotion(self):
        """Promotion accepts the first completed snapshot receipt and rejects its running variant."""
        stage = dict(stage="test", app=r.TEST, release_app="intevia-alpha-release-test", run="21",
                     actor_id=7, commit=SHA, digest=IMAGE, created=True, absent=True, machine_removed=True,
                     cleanup_verified=True, migration_exit=0, notice_capability_verified=True,
                     health="passed", phase="complete", schema_head="0001_initial")
        row = dict(id="vs_proved", status="created", created_at=datetime.fromtimestamp(T, timezone.utc).isoformat())
        replies = [[], [], (None, datetime.fromtimestamp(T, timezone.utc)), [row]]
        with patch.object(r, "STAGE", "test"), patch.object(r, "test_volume", return_value="vol_db"), \
                patch.object(r, "api", side_effect=replies):
            r.volume_snapshot(stage, Mock(), "vol_db", Mock())
        run = dict(event="push", path=r.WORKFLOW, workflow_id=3, status="completed", conclusion="success",
                   head_repository={"full_name": "example/repo"}, head_branch="fly-trial", head_sha=SHA,
                   run_attempt=1, actor={"id": 7})
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, RUNNER_TEMP=root, TEST_RUN="21",
                REQUEST_DIGEST=IMAGE, GITHUB_RUN_ID="22", GITHUB_SHA=SHA, GITHUB_REPOSITORY="example/repo"), \
                patch.object(r, "github", return_value=run):
            path = Path(root)/"proof"/"release.json"
            path.parent.mkdir()
            path.write_text(json.dumps(stage), encoding="utf-8")
            self.assertEqual(r.verify_test()["backup"]["id"], row["id"])
            stage.update(notice_capability_verified=False, notice=r.TEST_NOTICE,
                         armed_at=None, notice_target=None, checked="checked", site="reopened",
                         reopened="verified", phase_times=[{"phase": "verified live"}, {"phase": "complete"}])
            path.write_text(json.dumps(stage), encoding="utf-8")
            self.assertEqual(r.verify_test()["notice"], r.TEST_NOTICE)
            for field, wrong in (("notice", ""), ("armed_at", "armed"), ("site", "closed"),
                                 ("phase_times", [{"phase": "complete"}])):
                with self.subTest(field=field), self.assertRaises(SystemExit):
                    path.write_text(json.dumps(dict(stage, **{field: wrong})), encoding="utf-8")
                    r.verify_test()
            path.write_text(json.dumps(dict(stage, stage="production")))
            with self.assertRaisesRegex(SystemExit, "Wrong stage for test record"):
                r.verify_test()
            stage["backup"]["status"] = "running"
            path.write_text(json.dumps(stage), encoding="utf-8")
            with self.assertRaises(SystemExit):
                r.verify_test()

    def test_a_test_record_too_large_to_read_is_not_called_missing(self):
        """TAR-1: direction 354, C1-2241. The release names the size, not a missing record."""
        run = dict(event="push", path=r.WORKFLOW, workflow_id=3, status="completed", conclusion="success",
                   head_repository={"full_name": "example/repo"}, head_branch="fly-trial", head_sha=SHA,
                   run_attempt=1, actor={"id": 7})
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, RUNNER_TEMP=root, TEST_RUN="21",
                REQUEST_DIGEST=IMAGE, GITHUB_RUN_ID="22", GITHUB_SHA=SHA, GITHUB_REPOSITORY="example/repo"), \
                patch.object(r, "github", return_value=run):
            path = Path(root)/"proof"/"release.json"
            path.parent.mkdir()
            path.write_text("{}".ljust(16384), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "Test record too large to read"):
                r.verify_test()

    def test_busy_snapshot_stops_before_closure(self):
        """A waiting or running snapshot prevents both site closure and a new snapshot request."""
        for status in ("waiting", "running"):
            close = Mock()
            row = dict(id="vs_busy", status=status)
            with self.subTest(status=status), patch.object(r, "STAGE", "test"), \
                    patch.object(r, "test_volume", return_value="vol_db"), \
                    patch.object(r, "api", return_value=[row]) as transport:
                with self.assertRaises(SystemExit) as refusal:
                    r.volume_snapshot(dict(stage="test"), Mock(), "vol_db", close)
                self.assertEqual(str(refusal.exception),
                                 "A test volume snapshot is waiting or running. Wait for it to finish.")
                close.assert_not_called()
                self.assertEqual(transport.call_count, 1)

    def test_busy_snapshot_first_seen_after_closure_stops_before_post(self):
        """A busy snapshot first seen after closure stops the release before a new snapshot request."""
        for status in ("waiting", "running"):
            events = []

            def volume():
                events.append("volume")
                return "vol_db"

            def read(url, token, method="GET", **kwargs):
                self.assertEqual(method, "GET", "The release must not POST a new snapshot while one is busy.")
                events.append(method)
                return [dict(id="vs_busy", status=status)] if "close" in events else []

            with self.subTest(status=status), patch.object(r, "STAGE", "test"), \
                    patch.object(r, "test_volume", side_effect=volume), patch.object(r, "api", side_effect=read):
                save, record = Mock(), dict(stage="test")
                with self.assertRaises(SystemExit, msg="The second listing must stop the release.") as refusal:
                    r.volume_snapshot(record, save, "vol_db", lambda: events.append("close"))
                self.assertEqual(str(refusal.exception),
                                 "A test volume snapshot is waiting or running. Follow the runbook's recovery section.")
                save.assert_not_called()
                self.assertNotIn("backup", record)
                cause, _ = r.status_message(dict(site="closed", errors=["release: " + str(refusal.exception)]))
                self.assertEqual(cause,
                                 "A test volume snapshot is waiting or running. Follow the runbook's recovery section. "
                                 "The site is closed. Check Fly. Keep the site closed and contact the Human Governor.",
                                 "The operator must read one consistent instruction once the closed ending is added.")
                self.assertEqual(events, ["volume", "GET", "close", "volume", "GET"],
                                 "The release must recheck the volume after closure before listing snapshots again.")

    def test_finished_history_excludes_ids_on_both_sides_of_closure(self):
        """Failed and other finished history on either listing cannot block or impersonate a new snapshot."""
        date = datetime.fromtimestamp(T, timezone.utc)
        prior = dict(id="vs_before", status="failed")
        during = dict(id="vs_during", status="created", created_at=date.isoformat())
        fresh = dict(during, id="vs_after")
        events = []
        replies = iter(([prior], [during], (None, date), [prior, during, fresh]))

        def read(url, token, method="GET", **kwargs):
            events.append(method)
            return next(replies)

        record = dict(stage="test")
        with patch.object(r, "STAGE", "test"), patch.object(r, "test_volume", return_value="vol_db"), \
                patch.object(r, "api", side_effect=read):
            try:
                r.volume_snapshot(record, Mock(), "vol_db", lambda: events.append("close"))
            except SystemExit:
                self.fail(f"Finished history blocked a fresh snapshot after {events}")
        self.assertEqual(events, ["GET", "close", "GET", "POST", "GET"])
        self.assertEqual(record["backup"]["id"], fresh["id"])

    def test_snapshot_accepts_start_of_preceding_second(self):
        """A unique created snapshot at the exact previous second qualifies."""
        date = datetime.fromtimestamp(T, timezone.utc)
        row = dict(id="vs_boundary", status="created", created_at=(date - timedelta(seconds=1)).isoformat())
        replies = [[], [], (None, date), [row]]
        record = dict(stage="test")
        with patch.object(r, "STAGE", "test"), patch.object(r, "test_volume", return_value="vol_db"), \
                patch.object(r, "api", side_effect=replies):
            try:
                r.volume_snapshot(record, Mock(), "vol_db", Mock())
            except SystemExit:
                self.fail("The inclusive one-second boundary rejected the new snapshot")
        self.assertEqual(record["backup"]["created_at"], row["created_at"])

    def test_skipped_test_release_suppresses_both_receipt_steps(self):
        """Both test checksum and upload depend on the test release step having run."""
        job = (ROOT/r.WORKFLOW).read_text(encoding="utf-8").split("  rehearse:", 1)[0]
        steps = job.split("      - ")[1:]
        publish, = [s for s in steps if "ops/fly/release.py test" in s]
        self.assertIn("\n        id: release\n", publish)
        for target in ("sha256sum release.json", "name: Keep the test record"):
            with self.subTest(step=target):
                step, = [s for s in steps if target in s]
                self.assertIn("\n        if: always() && steps.release.outcome != 'skipped'\n", step)

    def test_all_fly_jobs_receive_job_token_for_cli_install(self):
        """All three Fly jobs bind the GitHub job token to the CLI install step."""
        workflow = (ROOT/r.WORKFLOW).read_text(encoding="utf-8")
        ordinary, rest = workflow.split("  rehearse:", 1)
        rehearsal, promotion = rest.split("  promote:", 1)
        for stage, job in (("test", ordinary), ("rehearse", rehearsal), ("promote", promotion)):
            with self.subTest(stage=stage):
                install, = [s for s in job.split("      - ") if "ops/fly/release.py install" in s]
                self.assertIn("\n          GH_TOKEN: ${{ github.token }}\n", install)

    def test_cli_lookup_passes_job_token(self):
        """The CLI release metadata lookup passes the job token to the GitHub reader."""
        marker = object()
        with patch.object(r, "ENV", {"GH_TOKEN": marker}), patch.object(r, "read", side_effect=OSError) as read:
            with self.assertRaises(OSError):
                r.install()
        self.assertEqual(len(read.call_args.args), 2, "Unauthenticated CLI release lookup")
        self.assertIs(read.call_args.args[1], marker)

    def test_runner_lag_accepts_ceiling_and_refuses_excess(self):
        """A runner behind the Date second by the ceiling qualifies but one millisecond more fails."""
        slot = w.admission(settings(), T-1200)
        start = slot["target"] + 1
        date = datetime.fromtimestamp(start, timezone.utc)
        self.assertEqual(r.RUNNER_LAG_SECONDS, 0.100)
        for excess in (0, .001):
            with self.subTest(excess=excess), patch.object(r.time, "monotonic", return_value=100), \
                    patch.object(r.time, "time", return_value=start-r.RUNNER_LAG_SECONDS-excess):
                timer = r.Timing(dict(slot=slot))
                if excess:
                    with self.assertRaises(SystemExit):
                        timer.dated(date, 99.875)
                else:
                    try:
                        timer.dated(date, 99.875)
                        timer.dispatch()
                    except SystemExit:
                        self.fail("A runner at the lag ceiling was refused despite sufficient room")

    def test_lag_does_not_advance_earliest_close(self):
        """A provider sample at T cannot allow a runner still before T to dispatch."""
        slot = w.admission(settings(), T-1200)
        with patch.object(r.time, "time", return_value=T-r.RUNNER_LAG_SECONDS/2), \
                patch.object(r.time, "monotonic", return_value=100):
            timer = r.Timing(dict(slot=slot))
            timer.dated(datetime.fromtimestamp(T, timezone.utc), 99.875)
            with self.assertRaisesRegex(SystemExit, "cannot start before"):
                timer.dispatch()

    def test_lag_consumes_idle_inventory_deadline(self):
        """The pre-closure backup read loses the full lag allowance from its remaining time."""
        slot = w.admission(settings(), T-1200)
        tick = 100
        with patch.object(r.time, "time", return_value=slot["cutoff"]-1), \
                patch.object(r.time, "monotonic", return_value=tick), \
                patch.object(r.warning, "bounded", side_effect=r.warning.Temporary) as bounded:
            record = dict(stage="production", database_target="production:" + r.LEGACY_PRODUCTION, slot=slot)
            with self.assertRaises(SystemExit):
                r.named_backup(record, Mock(), Mock(), r.Timing(record))
        self.assertAlmostEqual(bounded.call_args.args[2], tick+1-r.RUNNER_LAG_SECONDS, places=5)

    def test_lag_consumes_last_dispatch_margin(self):
        """A provider interval with only half the lag allowance left cannot authorise closure."""
        slot = w.admission(settings(), T-1200)
        start = slot["cutoff"] - 2
        transit = 1 - slot["dispatch_ms"]/1000 - r.RUNNER_LAG_SECONDS/2
        with patch.object(r.time, "time", return_value=start+.25), \
                patch.object(r.time, "monotonic", return_value=100):
            timer = r.Timing(dict(slot=slot))
            timer.dated(datetime.fromtimestamp(start, timezone.utc), 100-transit)
            with self.assertRaises(SystemExit):
                timer.dispatch()

    def test_lag_debits_clock_and_phase_slack(self):
        """Dispatch and phase entry both reserve the entire lag ceiling even with no observed lag."""
        slot = w.admission(settings(), T-1200)
        record = dict(slot=slot)
        transit = .125
        with patch.object(r.time, "time", return_value=T+.25), patch.object(r.time, "monotonic", return_value=100):
            timer = r.Timing(record)
            timer.dated(datetime.fromtimestamp(T, timezone.utc), 100-transit)
            timer.dispatch()
        latest = r.fly_latest(T) + transit + slot["dispatch_ms"]/1000 + r.RUNNER_LAG_SECONDS
        self.assertAlmostEqual(record["close_clock"]["slack"], slot["cutoff"]-latest, places=5)
        self.assertAlmostEqual(record["remaining_slack"], slot["end"]-latest-slot["D"], places=5)


class TrialReleaseTests(SimpleTestCase):
    """T5. Exercise the release decisions without a network, Fly, Docker or a database."""

    def test_workflow_limits_warning_to_production(self):
        """Only promotion and deliberate rehearsal receive the warning settings and cleanup."""
        test, rest = (ROOT/r.WORKFLOW).read_text(encoding="utf-8").split("  rehearse:", 1)
        rehearsal, promotion = rest.split("  promote:", 1)
        for marker in ("WARNING_PLAN", "WARNING_SIGNING_KEY", "ops/fly/warning.py cleanup"):
            self.assertNotIn(marker, test)
            self.assertIn(marker, promotion)
            self.assertIn(marker, rehearsal)
        self.assertIn("TEST_DECLARATION", test)
        self.assertIn("ops/fly/release.py cleanup", test)

    def test_dns_refusal_names_each_missing_address_before_certificate_read(self):
        """A name that does not resolve stops the check, naming that address, before any certificate read."""
        for stage, hosts in r.HOSTS.items():
            for bad in hosts:
                with self.subTest(stage=stage, bad=bad):
                    def resolve(name, port, **kwargs):
                        if name == bad:
                            raise r.socket.gaierror("fixture")
                        return [name]

                    reader = Mock()
                    with self.assertRaises(SystemExit) as error:
                        r.check_addresses(stage, resolve, reader)
                    self.assertEqual(str(error.exception), bad + ": no address (DNS resolution failed).")
                    reader.assert_not_called()

    def test_empty_app_resolves_both_names_and_reads_only_its_custom_certificate(self):
        """An app with no Machine passes on DNS for both names and one certificate read for the custom name."""
        for stage, app in (("test", r.TEST), ("production", r.PROD)):
            with self.subTest(stage=stage):
                default, custom = r.HOSTS[stage]
                resolve = Mock(return_value=["address"])
                reader = Mock(return_value=True)
                with patch.object(r.socket, "socket") as sock:
                    r.check_addresses(stage, resolve, reader)
                sock.assert_not_called()
                self.assertEqual([c.args[0] for c in resolve.call_args_list], [default, custom])
                reader.assert_called_once_with(app, custom)
                with self.assertRaises(SystemExit) as error:
                    r.check_addresses(stage, resolve, Mock(return_value=False))
                self.assertEqual(str(error.exception), custom + ": no issued certificate.")

    def test_certificate_list_requires_exact_hostname_and_flyctl_issued_flags(self):
        """Only one row for the exact host with flyctl's issued flags counts as an issued certificate."""
        for stage, app in (("test", r.TEST), ("production", r.PROD)):
            default, custom = r.HOSTS[stage]
            issued = dict(hostname=custom, configured=True, has_fly_certificate=True,
                          has_custom_certificate=False, status="active")
            other = dict(issued, hostname=default)
            with self.subTest(stage=stage), patch.object(r, "cli") as cli:
                resolve = Mock(return_value=["address"])
                cli.return_value = json.dumps([other, issued]).encode()
                r.check_addresses(stage, resolve)
                cli.assert_called_once_with(["certs", "list", "--app", app, "--json"], "FLY_API_TOKEN", timeout=9)
                for rows in ([], [other], [issued, issued], [dict(issued, configured=False)],
                             [dict(issued, has_fly_certificate=False, acme_requested=True)],
                             [dict(issued, has_custom_certificate=True)], [dict(issued, configured="true")]):
                    cli.return_value = json.dumps(rows).encode()
                    with self.assertRaises(SystemExit) as error:
                        r.check_addresses(stage, resolve)
                    self.assertEqual(str(error.exception), custom + ": no issued certificate.")

    def test_certificate_read_failure_and_timeout_stop_without_provider_text(self):
        """A failed or timed-out certificate read stops with a fixed line and no provider text."""
        custom = r.HOSTS["test"][1]
        unreadable = "cannot read certificate status with the stage token."
        for result, reason in ((r.subprocess.CalledProcessError(1, "fixture", stderr=b"fixture"), unreadable),
                               (b"unreadable fixture", unreadable), (b"{}", unreadable),
                               (r.subprocess.TimeoutExpired("fixture", 9), "no issued certificate (timed out).")):
            with self.subTest(reason=reason), patch.object(r, "cli", side_effect=[result]):
                with self.assertRaises(SystemExit) as error:
                    r.check_addresses("test", Mock(return_value=["address"]))
                self.assertEqual(str(error.exception), custom + ": " + reason)

    def test_production_cannot_deploy_without_its_operator(self):
        """A production deploy without the warning operator is refused before any command runs."""
        with patch.dict(os.environ, RUNNER_TEMP="."), patch.object(r, "command") as command:
            with self.assertRaisesRegex(SystemExit, "warning operator"):
                r.deploy(dict(app=r.PROD, stage="production"), Mock(), "", IMAGE, "closed", None)
            command.assert_not_called()

    def test_production_still_refuses_late_warning_readback(self):
        """Production still refuses a warning read back after T-1020."""
        with ExitStack() as stack:
            use = stack.enter_context
            root = Path(use(tempfile.TemporaryDirectory()))
            (root/"admission.json").write_text("{}", encoding="utf-8")
            env = dict(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1",
                       FLY_OPERATION="promote-production", MPG_CLUSTER_ID=r.LEGACY_PRODUCTION,
                       GITHUB_SHA=SHA, GITHUB_RUN_ID="22", GITHUB_ACTOR="actor", GITHUB_ACTOR_ID="7",
                       GITHUB_TRIGGERING_ACTOR="actor", HG_ID="7", T2_ISOLATION_PROVED="yes",
                       PREVIOUS_PRODUCTION_DIGEST="initial", EVERY_ROW="no", WINDOW_CONFIRMED="true",
                       RUNNER_TEMP=str(root), GITHUB_STEP_SUMMARY=str(root/"summary"))
            env.update(dict.fromkeys(("WARNING_SIGNING_KEY", "FLY_API_TOKEN", "RELEASE_TOKEN",
                                      "MPG_USERS_TOKEN", "MPG_BACKUP_TOKEN"), "fixture"))
            use(patch.multiple(r, ENV=env, STAGE="production", RELEASE="intevia-alpha-release-production",
                               RECORD=root/"release.json"))
            use(patch.object(r, "Path", side_effect=lambda name: ROOT / name))
            use(patch.object(r, "passing_rehearsal", return_value=19))
            addresses = use(patch.object(r, "check_addresses"))
            use(patch.object(r.windows, "admission", return_value={}))
            proof = dict(digest=IMAGE, run="21", schema_head="head", previous_digest="initial",
                         every_row="no", impact_declaration=SHA+":no", window_confirmed=True,
                         smoke="no previous production", smoke_digest=IMAGE, smoke_schema="head")
            use(patch.object(r, "verify_test", return_value=proof))
            use(patch.object(r, "fleet", return_value=[]))
            use(patch.object(r, "Timing", return_value=Mock(slot={})))
            use(patch.object(r, "machines", return_value=[]))
            use(patch.object(r, "try_machine"))
            use(patch.object(r, "accounts", return_value={"intevia_web", "fly-user"}))
            use(patch.object(r.time, "time", return_value=T))
            use(patch.object(r.time, "sleep", side_effect=lambda n: r.need(n == 2, "late warning entered wait")))
            arm = use(patch.object(r.warning, "arm", return_value=SimpleNamespace(owner={"target": T+1019})))
            clear = use(patch.object(r, "clear_before"))
            backup = use(patch.object(r, "named_backup"))
            with self.assertRaisesRegex(r.ReportedError, "warning read-back was late"):
                r.release(True)
            addresses.assert_called_once_with("production")
            arm.assert_called_once()
            clear.assert_called_once()
            backup.assert_not_called()

    def promotion(self, declared, tested, *, impact=None):
        """Exercise plan in a simulated first promotion. Stub admission, preliminary reads and test verification.
        Return the refusal, receipt and calls to arm, command, deploy, named_backup and migrate.
        An accepted plan reaches a deliberate stop at arm."""
        with ExitStack() as stack:
            use = stack.enter_context
            root = Path(use(tempfile.TemporaryDirectory()))
            (root/"admission.json").write_text("{}", encoding="utf-8")
            env = dict(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1",
                       FLY_OPERATION="promote-production", MPG_CLUSTER_ID=r.LEGACY_PRODUCTION,
                       GITHUB_SHA=SHA, GITHUB_RUN_ID="22", GITHUB_ACTOR="actor", GITHUB_ACTOR_ID="7",
                       GITHUB_TRIGGERING_ACTOR="actor", HG_ID="7", T2_ISOLATION_PROVED="yes",
                       PREVIOUS_PRODUCTION_DIGEST="initial", EVERY_ROW=declared, WINDOW_CONFIRMED="true",
                       RUNNER_TEMP=str(root), GITHUB_STEP_SUMMARY=str(root/"summary"))
            env.update(dict.fromkeys(("WARNING_SIGNING_KEY", "FLY_API_TOKEN", "RELEASE_TOKEN",
                                      "MPG_USERS_TOKEN", "MPG_BACKUP_TOKEN"), "fixture"))
            use(patch.multiple(r, ENV=env, STAGE="production", RELEASE="intevia-alpha-release-production",
                               RECORD=root/"release.json"))
            use(patch.object(r, "Path", side_effect=lambda name: ROOT / name))
            use(patch.object(r, "passing_rehearsal", return_value=19))
            use(patch.object(r, "check_addresses"))
            use(patch.object(r.windows, "admission", return_value={}))
            use(patch.object(r, "verify_test", return_value=dict(
                digest=IMAGE, run="21", schema_head="head", previous_digest="initial", every_row=tested,
                impact_declaration=SHA+":"+tested if impact is None else impact, window_confirmed=True,
                smoke="no previous production",
                smoke_digest=IMAGE, smoke_schema="head")))
            use(patch.object(r, "fleet", return_value=[]))
            use(patch.object(r, "Timing", return_value=Mock(slot={}, phase=None)))
            use(patch.object(r, "check_blockers"))
            use(patch.object(r, "try_machine"))
            use(patch.object(r, "clear_before"))
            use(patch("builtins.print"))
            outside = Mock()
            outside.arm.side_effect = SystemExit("Armed.")
            use(patch.object(r.warning, "arm", outside.arm))
            for name in ("command", "deploy", "named_backup", "migrate"):
                use(patch.object(r, name, getattr(outside, name)))
            with self.assertRaises(r.ReportedError) as refused:
                r.release(True)
            if declared == "yes":
                r.fleet.assert_not_called()
            return str(refused.exception), json.loads(r.RECORD.read_bytes()), outside

    def test_the_test_site_takes_a_declared_yes(self):
        """TAR-1: direction 386, ACY. The declared answer survives a simulated test release with or without a predecessor."""
        for previous, answer in (("initial", "yes"), ("initial", "no"), (IMAGE, "yes"), (IMAGE, "no")):
            with self.subTest(previous=previous, answer=answer), ExitStack() as stack:
                record, _ = self.trial(stack, previous, declaration=SHA+":"+answer)
                self.assertEqual((record["every_row"], record["impact_declaration"]), (answer, SHA+":"+answer))
                self.assertEqual((record["result"], record["site"]), ("complete", "reopened"))

    def test_production_refuses_a_declared_yes_before_it_touches_anything(self):
        """TAR-1: direction 386, ACY. Refuse before the fleet read or warning, even if the tested answer agrees."""
        for tested in ("yes", "no"):
            with self.subTest(tested=tested):
                said, record, outside = self.promotion("yes", tested)
                self.assertIn("Every-row changes are not authorised.", said)
                self.assertEqual((record["site"], outside.mock_calls), ("before", []))
                self.assertFalse({"sent", "creation_attempt", "closed_requested", "every_row"} & record.keys())

    def test_production_refuses_a_no_beside_a_test_that_said_yes(self):
        """TAR-1: direction 386. Production's answer must be the one that was tested. The same answer goes on to the warning."""
        for tested, impact in (("yes", SHA+":yes"), ("yes", SHA+":no"), ("no", SHA+":yes"), ("no", "c"*40+":no")):
            with self.subTest(tested=tested, impact=impact):
                said, record, outside = self.promotion("no", tested, impact=impact)
                self.assertIn("Repeat test against the current production image.", said)
                self.assertEqual((record["site"], outside.mock_calls), ("before", []))
        said, _, outside = self.promotion("no", "no")
        self.assertIn("Armed.", said)
        outside.arm.assert_called_once()

    def test_the_test_site_refuses_an_answer_that_is_not_for_this_commit(self):
        """TAR-1: direction 386. An answer for another commit, none at all, and a third word stop the test release before it closes the site."""
        for bad in ("c"*40+":yes", "c"*40+":no", "", SHA, SHA+":", SHA+":maybe", SHA+":yes ", "yes"):
            with self.subTest(bad=bad), ExitStack() as stack:
                with self.assertRaisesRegex(r.ReportedError, "Set TEST_DECLARATION for this announced commit"):
                    self.trial(stack, "initial", declaration=bad)
                record = json.loads(r.RECORD.read_bytes())
                self.assertEqual(record["site"], "before")
                self.assertNotIn("every_row", record)
                self.assertFalse(any("deploy" in c.args[0] for c in r.command.call_args_list))

    def trial(self, stack, previous, *, refuse=False, declaration=SHA+":no"):
        use = stack.enter_context
        root = Path(use(tempfile.TemporaryDirectory()))
        marker = "synthetic-private-marker"

        class TrialEnv(dict):
            def __getitem__(self, key):
                if key.startswith("WARNING_"):
                    raise AssertionError("test read warning settings")
                return super().__getitem__(key)

            def get(self, key, default=None):
                return self[key] if key in self or key.startswith("WARNING_") else default

            def pop(self, *args):
                raise AssertionError("test removed a setting")

        env = TrialEnv(GITHUB_EVENT_NAME="push", GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1",
                       GITHUB_SHA=SHA, GITHUB_RUN_ID="21", GITHUB_ACTOR="actor", GITHUB_ACTOR_ID="7",
                       T2_ISOLATION_PROVED="yes", TEST_DECLARATION=declaration, WINDOW_CONFIRMED="true",
                       PREVIOUS_PRODUCTION_DIGEST=previous, RUNNER_TEMP=str(root),
                       GITHUB_STEP_SUMMARY=str(root/"summary"))
        env.update(dict.fromkeys(("FLY_API_TOKEN", "RELEASE_TOKEN", "TEST_DB_ADMIN",
                                  "TEST_PROXY_TOKEN", "TEST_SNAPSHOT_TOKEN"), marker))
        use(patch.object(r, "cli", return_value=json.dumps(dict(host=r.db.PRIVATE, identity=True, count=201,
                                                               sha256="a"*64, names=[f"core.{i:04}_fixture" for i in range(201)]))))
        path = root/"release.json"
        (root/"image.json").write_text(json.dumps({"containerimage.digest": IMAGE}), encoding="utf-8")
        use(patch.multiple(r, ENV=env, STAGE="test", RELEASE="intevia-alpha-release-test", RECORD=path))
        use(patch.object(r, "Path", side_effect=lambda name: ROOT / name))
        calls = use(patch("builtins.print"))
        deploys = use(patch.object(r, "command"))
        volume = use(patch.object(r, "test_volume", return_value="vol_db"))
        use(patch.object(r, "check_addresses", side_effect=SystemExit("DNS failed") if refuse else None))
        use(patch.object(r.time, "sleep", side_effect=lambda n: r.need(n == 2, "unexpected wait")))
        for name in ("arm", "wait", "final_check", "save", "cleanup", "receipt", "Operator"):
            use(patch.object(r.warning, name, side_effect=AssertionError(name)))
        if refuse:
            with self.assertRaisesRegex(r.ReportedError, "^DNS failed$"):
                r.release(False)
            volume.assert_not_called()
            deploys.assert_not_called()
            return
        live = dict(id="id", instance_id="generation", image_ref=dict(digest=IMAGE),
                    config=dict(env=dict(r.db.target("test").connection, INTEVIA_MODE="live",
                                         INTEVIA_POSTGRES_USER="intevia_web", INTEVIA_DATABASE_TARGET="test:volume")))
        use(patch.object(r, "fleet", return_value=[] if previous == "initial" else [live]))
        use(patch.object(r, "machines", return_value=[]))
        use(patch.object(r, "try_machine"))
        use(patch.object(r, "accounts", return_value={"intevia_web"}))
        use(patch.object(r.warning, "inventory", side_effect=lambda *args:
                         [live] if previous != "initial" or any("deploy" in c.args[0]
                                                               for c in deploys.call_args_list) else []))
        use(patch.object(r.warning, "machine", return_value=("id", "generation")))
        use(patch.object(r.warning, "pages"))
        ready = use(patch.object(r.warning, "ready", return_value="0001_initial"))
        started = datetime.fromtimestamp(T, timezone.utc)
        snapshot = dict(id="vs_new", status="created", created_at=started.isoformat())
        use(patch.object(r, "api", side_effect=[[], [], (None, started), [snapshot]]))

        def migrate(record, save, recheck, timing):
            self.assertEqual(record["backup"]["id"], "vs_new")
            save("forward migration started")
            record.update(cleanup_verified=True, absent=True, created=True, machine_removed=True, migration_exit=0)

        use(patch.object(r, "migrate", side_effect=migrate))
        r.release(False)
        self.assertEqual([c.args[1] for c in ready.call_args_list][-4:], ["closed", "check", "check", "live"])
        self.assertEqual(sum("deploy" in c.args[0] for c in deploys.call_args_list), 4)
        self.assertLess(path.stat().st_size, 8192)
        record = json.loads(path.read_bytes())
        # The record of a public repository's release names its dispatcher by number alone.
        self.assertNotIn("actor", record)
        self.assertEqual(record["actor_id"], int(env["GITHUB_ACTOR_ID"]))
        self.assertNotIn(marker, path.read_text(encoding="utf-8"))
        self.assertNotIn(marker, str(calls.call_args_list))
        return record, calls

    def test_refuse_before_volume_build_or_deploy(self):
        """A failed address check stops the test release before the volume read, build or deploy."""
        with ExitStack() as stack:
            self.trial(stack, "initial", refuse=True)

    def test_push_never_arms_or_waits_even_with_a_live_predecessor(self):
        """A test push never arms or waits for a warning, with or without a live predecessor."""
        for previous in ("initial", "sha256:"+"c"*64):
            with self.subTest(previous=previous), ExitStack() as stack:
                record, _ = self.trial(stack, previous)
                self.assertEqual(record["health"], "passed")
                self.assertIs(record["notice_capability_verified"], False)
                self.assertIsNone(record["armed_at"])
                self.assertIsNone(record["notice_target"])
                if previous == "initial":
                    self.assertEqual(record["predecessor"], "initial")
                else:
                    self.assertEqual(record["predecessor"]["digest"], IMAGE)
                    self.assertNotEqual(record["previous_digest"], record["predecessor"]["digest"])

    def test_one_flushed_utc_line_per_phase_and_measurable_record(self):
        """Each phase change prints one flushed UTC line and the record holds measurable phase times."""
        with ExitStack() as stack:
            record, calls = self.trial(stack, "initial")
        phases = record["phase_times"]
        self.assertEqual([p["phase"] for p in phases[:3]], ["start", "checking addresses", "addresses verified"])
        self.assertEqual(phases[-1]["phase"], "complete")
        self.assertEqual([p["phase"] for p in phases].count("deploying check"), 2)
        lines = [c for c in calls.call_args_list if not c.args[0].startswith(("Confirmed Fly snapshot", "Migrations missing"))]
        self.assertEqual(len(lines), len(phases))
        for call, phase in zip(lines, phases, strict=True):
            self.assertEqual(call.args, (phase["started_at"]+" "+phase["phase"],))
            self.assertTrue(call.kwargs["flush"])
            start, end = (datetime.fromisoformat(phase[k]) for k in ("started_at", "ended_at"))
            self.assertEqual(start.tzinfo, timezone.utc)
            self.assertLessEqual(start, end)


class RehearsalTests(SimpleTestCase):
    """Manual test interruptions and GitHub promotion evidence, entirely offline."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "release.json"
        self.summary = self.root / "summary"
        self.output = self.root / "output"
        self.marker = "synthetic-private-marker"
        self.wall = T - 1200
        self.tick = 10000
        self.mode = "live"
        self.calls = []
        self.problem = None
        self.deployments = []
        self.site = server.Notice()
        self.initial = self.site.boot
        self.env = dict(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1",
                        GITHUB_SHA=SHA, GITHUB_RUN_ID="22", GITHUB_ACTOR="owner", GITHUB_ACTOR_ID="7",
                        GITHUB_TRIGGERING_ACTOR="owner", GITHUB_REPOSITORY="org/repo", HG_ID="7",
                        FLY_OPERATION="rehearse-test-warning", RELEASE_KIND="code", EVERY_ROW="no",
                        WINDOW_CONFIRMED="true", T2_ISOLATION_PROVED="yes", TEST_RUN="21", REQUEST_DIGEST=IMAGE,
                        WARNING_PLAN=f"{SHA}|{IMAGE}|{T}|{T+300}|live", TEST_WARNING_PUBLIC_KEY="test-public",
                        RUNNER_TEMP=str(self.root), GITHUB_STEP_SUMMARY=str(self.summary), GITHUB_OUTPUT=str(self.output))
        self.env.update(dict.fromkeys(("TEST_DB_ADMIN", "TEST_PROXY_TOKEN", "FLY_API_TOKEN",
                                       "WARNING_SIGNING_KEY", "RELEASE_TOKEN", "GH_TOKEN"), self.marker))
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.multiple(r, ENV=os.environ, RECORD=self.state, STAGE="test",
                                         RELEASE="intevia-alpha-release-test"))
        self.enterContext(patch.object(r, "Path", side_effect=lambda path: ROOT / path))
        self.printed = self.enterContext(patch("builtins.print"))
        self.enterContext(patch.object(r.time, "time", side_effect=lambda: self.wall))
        self.enterContext(patch.object(r.time, "monotonic", side_effect=lambda: self.tick))
        self.enterContext(patch.object(r.time, "sleep", side_effect=self.advance))
        self.enterContext(patch.object(r, "now", side_effect=lambda: datetime.fromtimestamp(self.wall, timezone.utc)))
        self.enterContext(patch.object(server, "instant", side_effect=lambda: self.wall))
        self.enterContext(patch.object(server, "ed25519", side_effect=self.sign))
        self.enterContext(patch.object(r.warning, "ed25519", side_effect=self.sign))
        self.enterContext(patch.object(r.warning, "exchange", side_effect=self.exchange))
        self.enterContext(patch.object(r.warning, "inventory", side_effect=lambda app, end: self.fleet(app)))
        self.enterContext(patch.object(r, "fleet", side_effect=self.fleet))
        self.enterContext(patch.object(r, "command", side_effect=self.deploy))
        self.addresses = self.enterContext(patch.object(r, "check_addresses"))
        self.logins = self.enterContext(patch.object(r, "accounts", return_value={"intevia_web"}))
        self.releases = self.enterContext(patch.object(r, "machines", return_value=[]))
        self.enterContext(patch.object(r, "github", side_effect=self.github))
        self.test_record = self.enterContext(patch.object(r, "verify_test", return_value=dict(
            digest=IMAGE, run="21", schema_head="head", site="reopened", reopened=True, checked=True,
            phase_times=[dict(phase="verified live"), dict(phase="complete")])))
        self.forbidden = [self.enterContext(patch.object(r, name, side_effect=AssertionError(name)))
                          for name in ("migrate", "issue", "retire", "volume_snapshot", "test_volume", "named_backup")]
        self.past = dict(workflow_id=3, id=20, run_number=20, head_sha="c"*40, path=r.WORKFLOW,
                         head_repository={"full_name": "org/repo"}, head_branch="fly-trial", run_attempt=1,
                         event="workflow_dispatch", status="completed", conclusion="success",
                         actor={"id": 7}, triggering_actor={"id": 7}, display_title="Rehearse test warning · " + "c"*40)
        self.runs = [self.past]
        self.code = r.warning_digest()
        self.job_status = "success"

    def advance(self, seconds):
        self.tick += seconds
        self.wall += seconds
        if self.problem == "clock":
            self.wall -= 10

    def sign(self, data, key, signature=None):
        if signature is None:
            if key != self.marker:
                raise ValueError(self.marker)
            return "synthetic-proof"
        self.assertEqual((key, signature), ("test-public", "synthetic-proof"))

    def github(self, path):
        if path == "/git/ref/heads/fly-trial":
            return dict(object=dict(sha="f"*40 if self.problem == "stale" else SHA))
        if path == "/actions/runs/22":
            return dict(workflow_id=3)
        if path.startswith("/actions/workflows/3/runs?"):
            return dict(workflow_runs=self.runs)
        for run in self.runs:
            if path == f"/actions/runs/{run['id']}/attempts/1/jobs?per_page=100":
                return dict(total_count=2, jobs=[dict(run_id=run["id"], head_sha=run["head_sha"], name=name,
                                                       status="completed", conclusion=self.job_status)
                                                  for name in ("Rehearse test warning", "Warning code " + self.code)])
        raise ValueError(path)

    def fleet(self, app):
        self.assertEqual(app, r.TEST)
        return [dict(region="lhr", state="started", host_status="ok", checks=[dict(status="passing")],
                     config=dict(env=dict(r.db.target("test").connection, INTEVIA_MODE=self.mode,
                                          INTEVIA_POSTGRES_USER="intevia_web", INTEVIA_DATABASE_TARGET="test:volume")),
                     id="one", instance_id=str(len(self.deployments)),
                     image_ref=dict(digest=IMAGE))]

    def deploy(self, args, *, fly):
        self.assertTrue(fly)
        self.assertEqual(args[1:8], ["deploy", "--app", r.TEST, "--config", "fly.toml", "--image", r.IMAGE+"@"+IMAGE])
        self.mode = args[args.index("--env")+1].split("=")[1]
        self.deployments.append(self.mode)
        if self.mode == "closed":
            self.assertGreaterEqual(self.wall, T)
            if self.problem == "lost-deploy":
                raise OSError(self.marker)
        if self.mode == "live" and self.problem != "old":
            self.site = server.Notice()

    def exchange(self, url, *, data=None, proof=None, page=False):
        host = url.split("/")[2]
        self.assertIn(host, server.HOSTS["test"])
        headers = {"Cache-Control": "no-store", "Retry-After": "60", "X-Intevia-Core-Applied": "head"}
        second = host == server.HOSTS["test"][1]
        if page:
            return (b"wrong" if second and self.problem == "page" else b"back shortly"), headers
        if url.endswith("/_ready"):
            if self.problem == "schema" and self.mode == "check" and second:
                headers["X-Intevia-Core-Applied"] = "other"
            return (b"closed" if self.mode == "closed" else b"ready"), headers
        self.assertTrue(url.endswith(server.CONTROL))
        op = json.loads(data)["op"]
        self.calls.append((host, op, self.wall))
        result = self.site.control(data, proof, "test", host, "test-public")
        if op == "set" and self.problem == "lost-set":
            raise SystemExit(self.marker)
        if self.wall >= T and second and op == "inspect":
            if self.problem == "short":
                result["elapsed"] = 899
            if self.problem == "not-empty" and self.site.boot != self.initial:
                result["record"] = {"run": "other"}
        return json.dumps(result).encode(), headers

    def rehearse(self):
        r.release(False, rehearsal=True)

    def test_push_cannot_enter_warning_rehearsal(self):
        """A push with planted manual inputs can enter neither manual release branch."""
        workflow = (ROOT / r.WORKFLOW).read_text(encoding="utf-8")
        job = workflow.split("  rehearse:\n", 1)[1].split("  warning-result:", 1)[0]
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.operation == 'rehearse-test-warning'"
                      " && github.ref == 'refs/heads/fly-trial' && github.run_attempt == 1\n", job)
        self.assertIn("environment: fly-test-warning", job)
        with patch.dict(os.environ, GITHUB_EVENT_NAME="push"):
            with self.assertRaisesRegex(SystemExit, "Governor dispatch"):
                self.rehearse()
            with self.assertRaisesRegex(SystemExit, "Governor dispatch"):
                r.release(True)
        self.addresses.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_dispatch_selects_exactly_one_authorised_job(self):
        """Only the original Governor, exact ref and explicit operation select a manual route."""
        env = os.environ
        self.assertEqual(r.warning.stage_for(env), "test")
        with patch.dict(env, FLY_OPERATION="promote-production"):
            self.assertEqual(r.warning.stage_for(env), "production")
            with self.assertRaises(SystemExit):
                self.rehearse()
        for bad in (dict(FLY_OPERATION="choose"), dict(FLY_OPERATION=""), dict(GITHUB_RUN_ATTEMPT="2"),
                    dict(GITHUB_ACTOR_ID="8"), dict(GITHUB_TRIGGERING_ACTOR="other"), dict(GITHUB_REF="refs/heads/main"),
                    dict(WINDOW_CONFIRMED="false"), dict(EVERY_ROW="yes"), dict(RELEASE_KIND="migration")):
            with self.subTest(bad=bad), patch.dict(env, bad), self.assertRaises(SystemExit):
                self.rehearse()
        # Give a foreign caller an otherwise valid production request and matching rehearsal.
        (self.root/"admission.json").write_text("{}")
        with patch.dict(env, FLY_OPERATION="promote-production", GITHUB_ACTOR_ID="8",
                        MPG_CLUSTER_ID=r.LEGACY_PRODUCTION, MPG_BACKUP_TOKEN=self.marker, MPG_USERS_TOKEN=self.marker), \
                patch.object(r, "STAGE", "production"), patch.object(r.windows, "admission", return_value={}), \
                patch.object(r, "passing_rehearsal", return_value=19) as lookup, \
                patch.object(r, "github") as github, self.assertRaisesRegex(SystemExit, "Governor dispatch required"):
            r.release(True)
        lookup.assert_not_called()
        github.assert_not_called()
        self.addresses.assert_not_called()
        self.assertFalse(self.calls)

    def test_manual_test_stage_survives_cleanup(self):
        """An independent dispatch cleanup can withdraw only its own live test warning."""
        self.problem = "lost-set"
        with patch.object(r, "clear_before"), self.assertRaises(SystemExit):
            self.rehearse()
        os.environ["WARNING_SIGNING_KEY"] = self.marker
        for bad in (dict(GITHUB_RUN_ID="44"), dict(FLY_OPERATION="promote-production"), dict(GITHUB_RUN_ATTEMPT="2")):
            with patch.dict(os.environ, bad), self.assertRaises(SystemExit):
                r.warning.cleanup()
        self.assertIsNotNone(self.site.active)
        intent = r.warning.receipt()
        saved = intent.read_bytes()
        intent.unlink()
        with self.assertRaises(SystemExit):
            r.warning.cleanup()
        wrong = json.loads(saved)
        wrong["owner"]["target"] += 60
        intent.write_text(json.dumps(wrong))
        with self.assertRaises(SystemExit):
            r.warning.cleanup()
        intent.write_bytes(saved)
        with patch.object(r.warning.Operator, "change", side_effect=SystemExit("lost clear")), self.assertRaises(SystemExit):
            r.warning.cleanup()
        self.assertIsNotNone(self.site.active)
        r.warning.cleanup()
        r.warning.cleanup()
        self.assertIsNone(self.site.active)
        self.assertEqual(sum(op == "clear" for _, op, _ in self.calls), 1)
        self.assertFalse(self.deployments)

    def test_rehearsal_requires_serving_push_and_clean_inventory(self):
        """No empty, conflicting, stale or unproved target may arm the warning."""
        wrong = self.fleet(r.TEST)[0]
        wrong["image_ref"]["digest"] = "sha256:"+"f"*64
        for method, value in (("fleet", []), ("fleet", [wrong]), ("machines", ["old"]),
                              ("accounts", {"migrate_9"}), ("healthy", ("other", "gen"))):
            with self.subTest(method=method), patch.dict(os.environ, self.env), \
                    patch.object(r, method, return_value=value), self.assertRaises(SystemExit):
                self.rehearse()
        for method in ("accounts", "check_addresses", "verify_test"):
            with self.subTest(refusal=method), patch.dict(os.environ, self.env), \
                    patch.object(r, method, side_effect=OSError(self.marker)), self.assertRaises(SystemExit) as err:
                self.rehearse()
            self.assertNotIn(self.marker, str(err.exception))
        for key in ("MPG_CLUSTER_ID", "PRODUCTION_FLY_API_TOKEN", "TEST_SNAPSHOT_TOKEN"):
            with patch.dict(os.environ, {**self.env, key: self.marker}), self.assertRaises(SystemExit):
                self.rehearse()
        self.problem = "stale"
        with patch.dict(os.environ, self.env), self.assertRaises(SystemExit):
            self.rehearse()
        self.test_record.assert_called()
        self.assertFalse(self.calls)
        self.assertFalse(self.deployments)

    def test_rehearsal_reuses_production_warning_calls(self):
        """The real paired control loop closes, checks and reopens the same image without data work."""
        with patch.object(r.warning, "arm", wraps=r.warning.arm) as arm, \
                patch.object(r.warning, "final_check", wraps=r.warning.final_check) as final:
            self.rehearse()
        arm.assert_called_once()
        final.assert_called_once()
        self.assertEqual(self.deployments, ["closed", "check", "live"])
        self.assertEqual(self.wall, T + 4)  # The second looks before closing and after it.
        record = json.loads(self.state.read_bytes())
        with self.assertRaises(SystemExit):
            r.deploy(record, Mock(), "fly.toml", IMAGE, "closed", None)
        self.assertEqual(self.logins.call_count, 6)  # Three checks, two looks each.
        self.assertTrue(all(not f.called for f in self.forbidden))
        for host in server.HOSTS["test"]:
            self.assertIn((host, "inspect", T + 2), self.calls)
        self.assertEqual(json.loads(self.state.read_bytes())["host_seconds"], dict.fromkeys(server.HOSTS["test"], 902))
        self.assertNotEqual(self.initial, self.site.boot)
        self.assertIsNone(self.site.active)
        self.assertEqual(json.loads(r.warning.receipt().read_bytes())["phase"], "done")

    def test_warning_plan_and_clock_boundaries(self):
        """T-1020 is inclusive, a late read, reversal or cutoff reached during save prevents closure."""
        with self.assertRaises(TypeError):
            r.warning.wait(SimpleNamespace(owner={"target": self.wall}, earliest=self.tick))
        for problem in ("clock", "late", "cutoff", "exact"):
            self.problem = problem
            self.wall = T-1022  # The first check pauses two seconds before the warning is armed.
            self.site = server.Notice()
            r.warning.receipt().unlink(missing_ok=True)
            original = r.warning.arm
            phase = r.mark_phase

            def arm(*args):
                op = original(*args)
                if problem == "late":
                    self.advance(.01)
                return op

            def mark(record, name, **kwargs):
                phase(record, name, **kwargs)
                if name == "deploying closed" and problem == "cutoff":
                    self.advance(300)

            with self.subTest(problem=problem), patch.dict(os.environ, self.env), \
                    patch.object(r.warning, "arm", arm), patch.object(r, "mark_phase", mark):
                if problem == "exact":
                    self.rehearse()
                    self.assertEqual(self.deployments, ["closed", "check", "live"])
                else:
                    with self.assertRaises(SystemExit):
                        self.rehearse()
                    self.assertFalse(self.deployments)
                    self.assertEqual(json.loads(self.state.read_bytes())["clearance"], "confirmed")

    def test_final_pair_must_cover_full_warning(self):
        """A short second host defeats a full first reading and the original process is withdrawn."""
        self.problem = "short"
        with self.assertRaisesRegex(SystemExit, "Full warning"):
            self.rehearse()
        self.assertFalse(self.deployments)
        self.assertIsNone(self.site.active)
        self.assertEqual(self.wall, T + 2)  # The second look before closing.
        with self.assertRaises(SystemExit):
            r.rehearsal_summary()
        self.assertIn(server.HOSTS["test"][1] + " · warning seconds 899", self.summary.read_text(encoding="utf-8"))
        self.assertFalse(self.output.exists())

    def test_closure_and_reopening_require_both_hosts(self):
        """A wrong page, mismatched check schema, old boot or uncleared second host cannot pass."""
        for issue, count in (("page", 1), ("schema", 2), ("old", 3), ("not-empty", 3)):
            self.wall, self.mode, self.problem = T-1200, "live", issue
            self.site = server.Notice()
            self.initial = self.site.boot
            self.deployments.clear()
            with self.subTest(issue=issue), patch.dict(os.environ, self.env), self.assertRaises(SystemExit):
                self.rehearse()
            self.assertEqual(len(self.deployments), count)
            self.assertEqual(json.loads(self.state.read_bytes())["result"], "stopped")

    def test_interruption_never_manufactures_pass(self):
        """A lost set reply can be cleared, but cleanup-only done and lost closure cannot qualify."""
        for issue in ("lost-set", "lost-deploy"):
            self.problem = issue
            with patch.dict(os.environ, self.env), self.assertRaises(SystemExit):
                self.rehearse()
            with patch.dict(os.environ, EXECUTION="success", WITHDRAWAL="success"), self.assertRaises(SystemExit):
                r.rehearsal_summary()
            self.assertFalse(self.output.exists())
            if issue == "lost-set":
                self.assertEqual(json.loads(r.warning.receipt().read_bytes())["phase"], "done")
                self.assertIsNone(self.site.active)
                self.site = server.Notice()
        self.assertEqual(self.deployments, ["closed"])
        self.assertNotIn(self.marker, self.summary.read_text())

    def test_production_refuses_without_passing_rehearsal(self):
        """Production sees no Fly access without the exact GitHub run, job and current code."""
        (self.root/"admission.json").write_text("{}")
        unavailable = ("unavailable", 403, 429, "incomplete-jobs")
        for bad in ("absent", "failed-job", "digest", *unavailable, dict(conclusion="failure"),
                    dict(run_attempt=2), dict(actor={"id": 8}), dict(triggering_actor={"id": 8}),
                    dict(head_branch="main"), dict(event="push"), dict(path="other"), dict(workflow_id=4),
                    dict(head_repository={"full_name": "other/repo"})):
            self.runs = [] if bad == "absent" else [dict(self.past, **bad) if isinstance(bad, dict) else self.past]
            self.job_status = "failure" if bad == "failed-job" else "success"
            self.code = "0"*64 if bad == "digest" else r.warning_digest()

            def lookup(path):
                if bad == "unavailable":
                    raise OSError(self.marker)
                response = self.github(path)
                if "jobs" in response:
                    if bad in (403, 429):
                        raise r.HTTPError(path, bad, self.marker, {}, None)
                    if bad == "incomplete-jobs":
                        response["total_count"] += 1
                return response

            with self.subTest(bad=bad), patch.dict(os.environ, FLY_OPERATION="promote-production",
                    MPG_CLUSTER_ID=r.LEGACY_PRODUCTION, MPG_BACKUP_TOKEN=self.marker, MPG_USERS_TOKEN=self.marker), \
                    patch.object(r, "STAGE", "production"), patch.object(r.windows, "admission", return_value={}), \
                    patch.object(r, "github", side_effect=lookup), \
                    patch.object(r, "api") as api, self.assertRaises(SystemExit) as err:
                r.release(True)
            expected = ("Production blocked. GitHub could not be checked for a rehearsal. Try again later."
                        if bad in unavailable else "Production blocked. Run a warning rehearsal for this warning code first.")
            self.assertEqual(str(err.exception), expected, bad)
            api.assert_not_called()
        self.addresses.assert_not_called()
        self.assertFalse(self.calls or self.deployments)

    def test_promotion_checks_run_and_warning_code(self):
        """Choose the newest qualifying run, allow an unrelated commit and pin exactly five source files."""
        self.runs.extend([dict(self.past, id=24, run_number=24), dict(self.past, id=25, run_number=25, run_attempt=2)])
        self.assertEqual(r.passing_rehearsal(), 24)

        def pages(path):
            if path.endswith("&page=1"):
                return {"workflow_runs": [dict(self.past, run_number=n, run_attempt=2) for n in range(100, 200)]}
            return self.github(path)

        with patch.object(r, "github", side_effect=pages):
            self.assertEqual(r.passing_rehearsal(), 24)
        for bad in (dict(conclusion="skipped"), dict(status="in_progress"), dict(head_sha="f"*40), dict(run_id=26)):
            def altered(path):
                response = self.github(path)
                if "jobs" in response:
                    response["jobs"][1].update(bad)
                return response

            with patch.object(r, "github", side_effect=altered), self.assertRaisesRegex(SystemExit, "Production blocked"):
                r.passing_rehearsal()
        self.assertEqual(set(r.WARNING_FILES), {"ops/fly/warning.py", "ops/fly/release.py", "ops/fly/windows.py",
                                                "intevia/fly_notice.py", "intevia/fly_warning.py"})
        original = Path.read_bytes
        for changed in r.WARNING_FILES:
            with patch.object(Path, "read_bytes", lambda p: original(p)+(b"x" if p.as_posix().endswith(changed) else b"")):
                with self.assertRaisesRegex(SystemExit, "Production blocked"):
                    r.passing_rehearsal()

    def test_a_slow_tunnel_opens_before_the_login_is_sent(self):
        """A tunnel opening after ten seconds receives exactly one login call."""
        now = [0.0]
        def connect(*args, **kwargs):
            if now[0] < 12:
                raise OSError("not open")
            return MagicMock()
        def sleep(seconds):
            now[0] += seconds
        grants = {name: "synthetic" for name in ("TEST_DB_ADMIN", "TEST_PROXY_TOKEN")}
        with patch.dict(os.environ, grants), patch.object(r, "STAGE", "test"), \
                patch.object(r.subprocess, "Popen") as proxy, patch.object(r.socket, "create_connection", side_effect=connect), \
                patch.object(r.subprocess, "run") as child, patch.object(r.time, "monotonic", side_effect=lambda: now[0]), \
                patch.object(r.time, "sleep", side_effect=sleep):
            proxy.return_value.__enter__.return_value.poll.return_value = None
            r.test_role(dict(rehearsal=True, login="migrate_22"), "list", until=30)
            self.assertGreaterEqual(now[0], 12)
            child.assert_called_once()
            for deadline in (5, 100):
                now[0] = 0
                child.reset_mock()
                with patch.object(r.socket, "create_connection", side_effect=OSError("not open")):
                    with self.assertRaisesRegex(SystemExit, "did not open after"):
                        r.test_role(dict(rehearsal=True, login="migrate_22"), "list", until=deadline)
                self.assertEqual(now[0], min(60, deadline))
                child.assert_not_called()
            now[0] = 0
            proxy.return_value.__enter__.return_value.poll.return_value = 1
            with self.assertRaisesRegex(SystemExit, "failed after 0.0 seconds"):
                r.test_role(dict(rehearsal=True, login="migrate_22"), "list", until=30)
            child.assert_not_called()

    def test_rehearsal_evidence_is_private_and_bounded(self):
        """Both host results and digest reach the summary without grants, raw responses or a new artifact."""
        job = (ROOT/r.WORKFLOW).read_text(encoding="utf-8").split("  rehearse:\n")[1].split("  promote:")[0]
        for value in ("timeout-minutes: 160", "timeout-minutes: 120", "needs.rehearse.outputs.digest",
                      "ops/fly/warning.py cleanup", "ops/fly/release.py warning-summary"):
            self.assertIn(value, job)
        for value in ("upload-artifact", "MPG_", "PRODUCTION_", "TEST_SNAPSHOT_TOKEN", "auth docker"):
            self.assertNotIn(value, job)
        grants = {name: "synthetic-" + name for name in ("WARNING_SIGNING_KEY", "TEST_DB_ADMIN",
                  "TEST_PROXY_TOKEN", "GH_TOKEN", "RELEASE_TOKEN", "FLY_API_TOKEN")}
        with patch.dict(os.environ, grants), patch.object(r.subprocess, "Popen") as proxy, \
                patch.object(r.socket, "create_connection"), patch.object(r.subprocess, "run") as child:
            proxy.return_value.__enter__.return_value.poll.return_value = None
            record = dict(rehearsal=True, login="migrate_22")
            for operation in ("create", "delete"):
                with self.assertRaises(SystemExit):
                    r.test_role(record, operation)
            proxy.assert_not_called()
            r.test_role(record, "list")
            self.assertEqual(child.call_args.args[0][1:], ["-I", "ops/fly/test_role.py", "migrate_22", "list"])
            for env, name in ((proxy.call_args.kwargs["env"], "TEST_PROXY_TOKEN"),
                              (child.call_args.kwargs["env"], "TEST_DB_ADMIN"), (r.runner_env(True), "FLY_API_TOKEN")):
                self.assertEqual(set(env.values()) & set(grants.values()), {grants[name]})
        with patch.dict(os.environ, WARNING_SIGNING_KEY="bad"), self.assertRaisesRegex(SystemExit, "key unavailable"):
            self.rehearse()
        self.rehearse()
        r.warning.cleanup()
        for outcome in ("failure", "skipped", "cancelled"):
            with patch.dict(os.environ, EXECUTION="success", WITHDRAWAL=outcome), self.assertRaises(SystemExit):
                r.rehearsal_summary()
            self.assertFalse(self.output.exists())
            self.summary.unlink()
        with patch.dict(os.environ, EXECUTION="success", WITHDRAWAL="success"):
            r.rehearsal_summary()
        body = self.summary.read_text()
        self.assertLess(len(body), 4096)
        for value in (*server.HOSTS["test"], "PASS", self.code, "902", "verified closed", "verified live"):
            self.assertIn(value, body)
        self.assertEqual(self.output.read_text(), "digest="+self.code+"\n")
        for private in (self.marker, "synthetic-proof", self.initial):
            self.assertNotIn(private, body + str(self.printed.call_args_list) + self.state.read_text())
