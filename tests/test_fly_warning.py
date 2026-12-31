"""Fly A. Protected release control, admission and privacy. Never contact a provider."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase, override_settings

from intevia import fly_notice as server
from intevia.fly_maintenance import PAGE
from intevia.fly_warning import Warning
from ops.fly import warning as runner


# Wednesday, well outside the former Saturday rule. The runner consumes an approved gap.
TARGET = int(datetime(2026, 12, 16, 14, 20, tzinfo=timezone.utc).timestamp())
OWNER = dict(stage="test", run="41", attempt="1", target=TARGET, expiry=TARGET + 360)


class ControlTests(SimpleTestCase):
    def setUp(self):
        self.site = server.Notice()
        self.now = TARGET - 1100
        self.sequence = 0
        for part in (patch.object(server, "instant", side_effect=lambda: self.now),
                     patch.object(server.time, "monotonic", side_effect=lambda: self.now - TARGET + 2000),
                     patch.object(server, "ed25519", side_effect=self.authenticate)):
            part.start()
            self.addCleanup(part.stop)

    def authenticate(self, data, key, signature):
        server.require(signature == "verified-for-test")

    def call(self, op, signature="verified-for-test", **changes):
        self.sequence += 1
        host = server.HOSTS["test"][0]
        fields = dict(OWNER, method="POST", path=server.CONTROL, host=host,
                      issued=self.now, until=self.now + 20, op=op, nonce=f"{self.sequence:048x}")
        if op != "discover":
            fields.update(boot=self.site.boot)
        return self.site.control(server.canonical(fields | changes), signature, "test", host, None)

    def test_discovery_is_signed_and_never_arms(self):
        with self.assertRaises(ValueError):
            self.call("discover", signature="")
        self.assertEqual(set(self.call("discover")), {"nonce", "boot"})
        self.assertNotIn("target", self.site.display())
        for bad in (dict(host=server.HOSTS["test"][1]), dict(boot="other"), dict(stage="production"),
                    dict(attempt="2"), dict(method="GET"), dict(path="/"), dict(message="unapproved"),
                    dict(issued=self.now - 30, until=self.now - 10), dict(expiry=TARGET + 361)):
            with self.subTest(changes=bad), self.assertRaises(ValueError):
                self.call("set", **bad)
        self.assertIsNone(self.site.active)

    def test_continuous_warning_and_no_restart(self):
        self.call("set")
        for offset, elapsed in ((-901, 0), (-900, 0), (-1, 899), (0, 900), (240, 1140)):
            self.now = TARGET + offset
            value = self.call("inspect")
            self.assertEqual(value["record"], OWNER)
            self.assertEqual(value["elapsed"], elapsed)
            self.assertEqual(set(self.site.display()), {"now", "expiry", "target"})
        self.now = OWNER["expiry"]
        self.assertNotIn("target", self.site.display())
        self.assertIsNone(self.call("inspect")["record"])

    def test_cancellation_and_replay(self):
        nonce = "a" * 48
        self.call("set", nonce=nonce)
        for bad in (dict(nonce=nonce), dict(run="42"), dict(boot="old")):
            with self.assertRaises(ValueError):
                self.call("clear", **bad)
        self.assertEqual(self.site.active, OWNER)
        self.call("clear")
        with self.assertRaises(ValueError):
            self.call("set")
        self.call("set", run="42")
        with self.assertRaises(ValueError):
            self.call("clear")
        self.assertEqual(self.site.active["run"], "42")

    def test_lost_set_reply_and_replaced_boot(self):
        old = self.site.boot
        self.call("clear")
        with self.assertRaises(ValueError):
            self.call("set")
        self.site = server.Notice()
        with self.assertRaises(ValueError):
            self.call("set", boot=old)
        self.assertIsNone(self.site.active)

    def test_self_contained_maintenance_page(self):
        self.assertEqual(PAGE.count(b"data:image/png;base64,"), 2)
        self.assertIn(b"data:font/woff2;base64,", PAGE)
        self.assertIn(b"The site is closed for an update or repair.<br>Please try again later.", PAGE)
        from intevia.fly_maintenance import REFUSED
        self.assertIn(b"Keep this tab open and try again when the site reopens.", REFUSED)
        self.assertNotIn(b"Keep this tab open", PAGE)
        for body in (PAGE, b"We will be back shortly.<br>Please try again in a few minutes."):
            with patch.object(runner, "exchange", return_value=(body, {"Cache-Control": "no-store", "Retry-After": "60"})):
                runner.pages("test", runner.time.monotonic()+5)
        self.assertIn(b"Find your people. Decide together. Remember why.", PAGE)
        for forbidden in (b"Estimated", b"<script", b"/static/", b"20:45"):
            self.assertNotIn(forbidden, PAGE)

    @override_settings(ALLOWED_HOSTS=["testserver"], SESSION_SAVE_EVERY_REQUEST=True)
    def test_machine_probes_and_lapse(self):
        poll = RequestFactory().get("/_update-status", secure=True)
        handler = Warning(lambda request: self.fail("The poll reached session middleware."))
        for mode, status in (("check", 503), ("closed", 503), ("live", 401)):
            with patch.dict(os.environ, INTEVIA_MODE=mode):
                response = handler(poll)
                self.assertEqual((response.status_code, response.content), (status, b""))
                self.assertIn("no-store", response["Cache-Control"])
                self.assertFalse(response.cookies)
                if status == 503:
                    self.assertEqual(response["Retry-After"], "60")


class RunnerTests(SimpleTestCase):
    def test_paired_readbacks_and_early_second(self):
        operator = runner.Operator(OWNER, None, "boot")
        seen = []

        def answer(host, op):
            seen.append(host)
            return dict(record=OWNER, boot="boot", elapsed=899 if host == operator.hosts[1] else 900)

        with patch.object(operator, "send", side_effect=answer):
            operator.pair("inspect", float("inf"))
            self.assertCountEqual(seen, operator.hosts)
            with self.assertRaises(SystemExit):
                operator.pair("inspect", float("inf"), closing=True)
            self.assertCountEqual(seen, operator.hosts * 2)
        for changes in ({"boot": "new"}, {"record": None}, {"record": OWNER | {"run": "99"}}):
            with patch.object(operator, "send", side_effect=lambda host, op:
                              dict(record=OWNER, boot="boot", elapsed=900) |
                              (changes if host == operator.hosts[1] else {})):
                with self.assertRaises(SystemExit):
                    operator.pair("inspect", float("inf"), closing=True)

    def test_announced_weekday_and_empty_target(self):
        record = dict(stage="test", commit="a"*40)
        plan = f"{record['commit']}|initial|{TARGET}|{TARGET+300}|empty-proved"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, WARNING_PLAN=plan, GITHUB_RUN_ID="41", RUNNER_TEMP=tmp), patch.object(
                runner.time, "time", return_value=TARGET-1100) as clock, patch.object(
                runner.Operator, "pair", side_effect=AssertionError("no live boot")), patch.object(runner, "ed25519"):
            operator = runner.arm(record, None, None)
            self.assertIn("skipped", record["notice"])
            clock.return_value = TARGET
            with self.assertRaises(SystemExit):
                runner.final_check(operator, record)
            operator.earliest = 0
            runner.final_check(operator, record)
            clock.return_value = TARGET + 300
            with self.assertRaises(SystemExit):
                runner.final_check(operator, record)
            self.assertEqual(json.loads((Path(tmp)/"notice.json").read_bytes())["phase"], "closing")

    def test_no_partial_address_success(self):
        for mode in ("live", "check"):
            with patch.object(runner, "exchange", side_effect=lambda url: (
                    b"ready", {"X-Intevia-Core-Applied": "a" if ".fly.dev" in url else "b"})):
                with self.assertRaises(SystemExit):
                    runner.ready("production", mode, "[ab]", float("inf"))
        with patch.object(runner, "exchange", return_value=(b"proxy", {})):
            with self.assertRaises(SystemExit):
                runner.pages("test", float("inf"))
        with self.assertRaises(SystemExit):
            runner.bounded(["expired"], lambda _: self.fail("past deadline"), 0)

    def test_lost_reply_cleanup_has_no_login_dependency(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict(
                GITHUB_EVENT_NAME="push", GITHUB_RUN_ID="41", GITHUB_RUN_ATTEMPT="1",
                WARNING_SIGNING_KEY="fixture", RUNNER_TEMP=tmp), clear=True):
            runner.save(OWNER, "prior", "intent")
            with patch.object(runner.Operator, "pair", side_effect=["prior", 0]) as pair, patch.object(
                    runner.Operator, "change") as change:
                runner.cleanup()
                runner.cleanup()
                self.assertEqual(change.call_count, 1)
                self.assertEqual(change.call_args.args[0], "clear")
                self.assertTrue(pair.call_args.kwargs["empty"])

    def test_reopened_requires_one_new_boot_and_empty_owner(self):
        op = runner.Operator(OWNER, None, "old")
        with patch.object(runner.Operator, "pair", side_effect=["new", 0, 0]) as pair, patch.object(
                runner.Operator, "change") as change:
            op.reopened(float("inf"))
            self.assertEqual([c.args[0] for c in pair.call_args_list], ["discover", "inspect", "inspect"])
            self.assertTrue(all(c.kwargs["empty"] for c in pair.call_args_list[1:]))
            self.assertEqual(change.call_args.args[0], "clear")
        with patch.object(runner.Operator, "pair", return_value="old"), patch.object(
                runner.Operator, "change", side_effect=AssertionError("old boot")):
            with self.assertRaises(SystemExit):
                op.reopened(float("inf"))

    def test_redirect_and_bad_tls_cannot_be_retried_as_success(self):
        self.assertIsNone(runner.NoRedirect().redirect_request())
        with patch.object(runner, "build_opener") as opener:
            opener.return_value.open.side_effect = runner.URLError(runner.ssl.SSLError("test"))
            with self.assertRaisesRegex(SystemExit, "TLS verification failed"):
                runner.exchange("https://" + server.HOSTS["test"][0] + "/_ready")
            self.assertEqual(opener.return_value.open.call_count, 1)

    def test_stalled_address_ends_the_round(self):
        from threading import Event

        gate = Event()
        try:
            with self.assertRaises(runner.Temporary):
                runner.bounded(["slow"], lambda host: gate.wait(3), runner.time.monotonic() + .1)
        finally:
            gate.set()
