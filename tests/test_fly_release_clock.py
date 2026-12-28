"""Direction 136, box 2: one allowance for Fly's late Date from the first reading to the last check, and the backup that is the one asked for. Offline."""

from datetime import datetime, timezone
from unittest.mock import patch

from django.test import SimpleTestCase

from tests import test_fly_windows as base

r, w, T = base.r, base.w, base.T
_sample = base.sample_limits()  # These tests use the 80-second sample windows of tests/test_fly_windows.py.


def setUpModule():
    _sample.start()


def tearDownModule():
    _sample.stop()


class OneClockTests(SimpleTestCase):
    def test_the_measured_reply_passes_the_reading_and_then_the_closing_check(self):
        """TAR-1: the measured case. A Date 2.31 seconds late with 0.44 seconds in transit is read, and the closing check that follows no longer refuses it."""
        record = dict(slot=w.admission(base.settings(), T-1200))
        with patch.object(r.time, "time", return_value=T+2.31), patch.object(r.time, "monotonic", return_value=100):
            timer = r.Timing(record)
            timer.dated(datetime.fromtimestamp(T, timezone.utc), 100-.44)
            timer.dispatch()
        self.assertAlmostEqual(record["transit"], .44, places=5)
        self.assertAlmostEqual(record["close_clock"]["upper"],
                               r.fly_latest(T) + .44 + record["slot"]["dispatch_ms"]/1000 + r.RUNNER_LAG_SECONDS, places=5)

    def test_a_later_reply_dated_a_second_earlier_is_read_and_one_too_old_is_not(self):
        """TAR-1, direction 136, box 2: the reported clock fault concerned replies dated out of order. In the simulated sequence, a reply dated second 17 after one dated 18 is accepted; a reply outside the allowed age is refused."""
        with patch.object(r.time, "time", return_value=T+19.2) as wall, patch.object(r.time, "monotonic", return_value=100) as tick:
            timer = r.Timing({})
            timer.dated(datetime.fromtimestamp(T+18, timezone.utc), 99.9)
            wall.return_value, tick.return_value = T+19.3, 100.1
            timer.dated(datetime.fromtimestamp(T+17, timezone.utc), 100)
            wall.return_value, tick.return_value = T+19.4, 100.2
            with self.assertRaisesRegex(SystemExit, "provider clock is uncertain"):
                timer.dated(datetime.fromtimestamp(T+17-1-r.FLY_DATE_BEHIND_SECONDS, timezone.utc), 100.1)


class BackupAskedForTests(SimpleTestCase):
    def setUp(self):
        base.RunnerEvidenceTests.setUp(self)

    def path(self, events, **more):
        return base.RunnerEvidenceTests.backup_path(self, events, **more)

    def test_a_full_that_began_before_the_site_was_certainly_shut_is_not_taken_and_fly_is_asked_once(self):
        """TAR-1, direction 136, box 2: the reported fault was accepting a backup begun too early. The simulated early backup is refused and the eligible one is accepted, with one backup request in each case."""
        record, calls = self.path(["base"]*4+["early"])
        self.assertIn("outside the request", record["errors"][0])
        self.assertEqual(calls.count("POST"), 1)
        record, calls = self.path(["base"]*4+["good"]*4, consume=True)
        self.assertEqual((record["backup"]["id"], calls.count("POST")), ("new", 1))
        self.assertEqual(record["backup_after"], datetime.fromtimestamp(r.fly_latest(T+10), timezone.utc).isoformat())
        self.assertLess(r.stamp(record["backup"]["accepted_at"]), r.stamp(record["backup"]["started_at"]))

    def test_where_fly_names_the_backup_only_that_one_is_taken_and_a_doubtful_read_is_read_again(self):
        """TAR-1: box 2 (b) and (a). Fly's reply names a backup: the one listed under another name is refused. A read with a doubtful Date is read again, and the request still goes once."""
        named = dict(id="other", type="full", status="pending")
        record, calls = self.path(["base"]*4+["good"], reply=named)
        self.assertIn("not the one Fly named", record["errors"][0])
        # The first read is the doubtful one, so one more list is read before the site closes.
        record, calls = self.path(["base"]*5+["good"]*4, consume=True, reply=dict(data=dict(named, id="new")), doubtful=1)
        self.assertEqual((record["backup"]["id"], record["backup_named"], record["doubtful_reads"]), ("new", True, 1))
        self.assertEqual((calls.count("POST"), calls.count("GET")), (1, 9))

    def test_the_same_answer_sent_again_does_not_pass_the_last_backup_checks(self):
        """TAR-1: Alpha-9's case. An answer dated second 27 was sent again up to second 32.3 and passed both last checks. Each check now needs an answer dated later than the last one accepted, asks again until it has one, and stops if none comes. The backup is still asked for once."""
        record, calls = self.path(["base"]*4+["good"]*6, consume=True, dated=[40, 40, 40, 41, 42, 43])
        self.assertEqual((record["backup"]["id"], record["stale_reads"], calls.count("POST")), ("new", 2, 1))
        self.assertLess(r.stamp(record["backup_verified_at"]), r.stamp(record["before_login"]))
        self.assertLess(r.stamp(record["before_login"]), r.stamp(record["before_send"]))
        record, calls = self.path(["base"]*4+["good"]*(1+r.FRESH_READS), dated=[40]*(1+r.FRESH_READS))
        self.assertIn("provider clock is uncertain", record["errors"][0])
        self.assertEqual((calls.count("POST"), "backup" in record), (1, False))
