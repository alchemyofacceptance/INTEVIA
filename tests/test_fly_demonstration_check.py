"""The production release's check for demonstration two-factor secrets. No provider, Docker or database access."""
import json
import os
import re
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

with patch.dict(os.environ, RUNNER_TEMP=".", GITHUB_EVENT_NAME="workflow_dispatch", FLY_OPERATION="promote-production"):
    from ops.fly import release as r

IMAGE = "sha256:" + "a" * 64


class DemonstrationCheckTests(SimpleTestCase):
    def check(self, reply, *, stage="production", site="closed"):
        record = dict(stage=stage, app=r.PROD if stage == "production" else r.TEST, site=site, digest=IMAGE)
        timing = Mock()
        timing.limit.side_effect = lambda end: end
        save = Mock()
        outcome = dict(side_effect=reply) if isinstance(reply, BaseException) else dict(return_value=reply)
        with patch.object(r, "STAGE", stage), patch.object(r, "cli", **outcome) as cli, \
                patch.object(r.warning, "machine", return_value=("site", "generation")) as machine:
            try:
                r.demonstration_check(record, save, timing)
            finally:
                self.calls, self.machine, self.saved = cli, machine, [c.args[0] for c in save.call_args_list]
        return record

    def test_a_clean_site_passes_and_any_other_answer_keeps_production_closed(self):
        """A clean answer passes; holders are counted, never named, and the site stays closed; no usable answer never opens it."""
        counted = self.check(json.dumps(dict(app=True, passed=True, held=0, unrecorded=2)))
        self.assertEqual((counted["demonstration_check"], counted["demonstration_names_unrecorded"]), ("passed", 2),
                         "A demonstration username with no set-up record is counted and does not stop the release.")
        self.saved.clear()
        record = self.check(json.dumps(dict(app=True, passed=True, held=0)))
        self.assertNotIn("demonstration_names_unrecorded", record)
        self.assertEqual((record["demonstration_check"], record["site"]), ("passed", "closed"))
        self.assertEqual(self.saved, ["checking demonstration accounts", "demonstration accounts checked"])
        args, token, payload = self.calls.call_args.args
        self.assertEqual(args, ["ssh", "console", "--app", r.PROD, "--machine", "site", "--pty=false",
                                "-C", "/usr/local/bin/python - " + r.PROD])
        self.assertEqual(token, "FLY_API_TOKEN")
        self.assertIn(b"len(demonstration.holders())", payload)
        self.machine.assert_called_with(r.PROD, IMAGE, "check", self.machine.call_args.args[3])

        with self.assertRaises(SystemExit) as stop:
            self.check(json.dumps(dict(app=True, passed=False, held=2, accounts=["alpha-rowan"])))
        self.assertEqual(str(stop.exception),
                         "2 production account(s) hold a public demonstration secret. Do not open. "
                         "To read their names, run on the production console: "
                         "python manage.py second_step_demonstration check")
        self.assertNotIn("alpha-rowan", str(stop.exception))
        self.assertEqual(self.saved, ["checking demonstration accounts"])
        self.assertNotIn(b"get_username", self.calls.call_args.args[2])

        for reply, words in ((b"not json", "no usable answer"), (json.dumps([]), "no usable answer"),
                             (json.dumps(dict(app=False, passed=True, held=0)), "no usable answer"),
                             (json.dumps(dict(app=True, passed=False, held=0)), "no usable answer"),
                             (json.dumps(dict(app=True, passed=True, held=1)), "no usable answer"),
                             (json.dumps(dict(app=True, passed=False, held=None)), "no usable answer"),
                             (json.dumps(dict(app=True, passed=False, held=None, cause="Refused")),
                              "could not inspect every account (Refused)"),
                             (json.dumps(dict(app=True, passed=True, held=0, cause="CannotOpen")),
                              "could not inspect every account"),
                             (json.dumps(dict(app=True, passed=False, held=None, cause="not a name; rm")),
                              "no usable answer"),
                             (json.dumps(dict(app=True, passed=False, held=True)), "no usable answer"),
                             (json.dumps(dict(app=True, passed="yes", held=0)), "no usable answer"),
                             (TimeoutError("private"), "could not be run")):
            # The expected words are plain text, brackets and all, not a pattern.
            with self.subTest(reply=reply), self.assertRaisesRegex(SystemExit, re.escape(words)) as stop:
                self.check(reply)
            self.assertNotIn("private", str(stop.exception))
            self.assertNotIn("demonstration accounts checked", self.saved)

        for stage, site in (("test", "closed"), ("production", "reopened"), ("production", "closing")):
            with self.subTest(stage=stage, site=site), self.assertRaisesRegex(SystemExit, "out of place"):
                self.check(json.dumps(dict(app=True, passed=True, held=0)), stage=stage, site=site)
            self.calls.assert_not_called()
