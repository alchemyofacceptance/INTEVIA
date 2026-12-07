"""Offline witnesses for event selection, decision transport and combination."""
from contextlib import redirect_stderr
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from verification import ci_budget_ci as ci
from verification.ci_budget_checks import A, _policy, _seed


class WorkflowChecks(unittest.TestCase):
    def setUp(self):
        self.base, self.head, self.tree = "a" * 40, "b" * 40, "c" * 40
        repo = {"full_name": "example/repository"}
        self.event = {"repository": repo, "pull_request": {
            "base": {"repo": repo, "ref": "topic", "sha": self.base}, "head": {"sha": self.head}}}
        self.env = dict(GITHUB_EVENT_NAME="pull_request", GITHUB_REPOSITORY=repo["full_name"],
                        GITHUB_RUN_ID="91", GITHUB_RUN_ATTEMPT="2", GITHUB_WORKFLOW="S015", GITHUB_SHA="d" * 40)
        self.scope = {"parts": 1, "assign": {"test_alpha": 1}, "excluded": {}, "retained": []}
        self.ids = ["tests." + A]
        self.fingerprint = ci.digest(self.ids[0].encode())
        self.part = {"ids": self.ids, "ci_scope": dict(part="1/1", kept_count=1, selected_count=1,
                     selected_digest=self.fingerprint, kept_digest=self.fingerprint,
                     discovered_ids=self.ids, kept_ids=self.ids)}

    def ident(self, on_main=True):
        return ci.identity(self.env, self.event, self.base, self.head, self.tree, on_main)

    def read(self, commit, path):
        self.assertEqual(commit, self.base, "Only the event base can supply limits")
        return commit, path, ci.packed({"verification/ci_budget_policy.json": _policy(),
                                        "verification/ci_timings.json": _seed(810001)}[path])

    def record(self):
        return ci.make_record(self.ident(), self.read, self.scope, self.ids, self.ids, {})

    def combine(self, record):
        ci.combine(record, self.ident(), self.read, self.scope, {}, [self.part])

    def test_pr_history(self):
        """A topic base must still occur on main."""
        self.assertEqual(self.ident()["head"], self.head, "Ignore the synthetic merge commit")
        with self.assertRaisesRegex(ci.Incomplete, "outside main"):
            self.ident(False)

    def test_push_before(self):
        """A push must use the previous main head."""
        self.env.update(GITHUB_EVENT_NAME="push", GITHUB_SHA=self.head)
        self.event.update(ref="refs/heads/main", after=self.head, before=self.base)
        self.assertEqual(self.ident()["base"], self.base, "Use before on main")
        self.event["before"] = self.tree
        with self.assertRaisesRegex(ci.Incomplete, "predecessor"):
            self.ident()

    def test_blob(self):
        """An absent Git entry cannot supply a working-file substitute."""
        with patch.object(ci, "git", return_value=b""), self.assertRaisesRegex(OSError, "regular Git blob"):
            ci.blob("trusted", self.base, "verification/ci_timings.json")

    def test_required_job(self):
        """Only explicit success qualifies."""
        ci.check_jobs("success", "success")
        for result in (None, "failure", "cancelled", "skipped"):
            with self.subTest(result=result), self.assertRaisesRegex(ci.Incomplete, "required job"):
                ci.check_jobs(result, "success")

    def test_missing_artifact(self):
        """No current file means no decision."""
        with (tempfile.TemporaryDirectory() as folder, patch.object(Path, "open", return_value=io.BytesIO(b"{}")),
              self.assertRaisesRegex(ci.Incomplete, "artifact absent")):
            ci.read_artifact(Path(folder) / "CI_BUDGET.json")

    def test_attempt(self):
        """A repeated head cannot reuse its previous decision."""
        record = self.record()
        record["identity"]["attempt"] = "1"
        with self.assertRaisesRegex(ci.Incomplete, "attempt mismatch.*re-run all jobs, not only the failed ones"):
            self.combine(record)

    def test_roster_digest(self):
        """Every part must repeat the fingerprint of the priced raw names."""
        record = self.record()
        record["decision"]["roster"]["kept_digest"] = "e" * 64
        with self.assertRaisesRegex(ci.Incomplete, "Part roster"):
            self.combine(record)

    def test_selected_ids(self):
        """A correct full roster cannot excuse a different selection."""
        self.part["ids"] = []
        with self.assertRaisesRegex(ci.Incomplete, "Wrong part projection"):
            self.combine(self.record())

    def test_changed_limits(self):
        """A revised hard ceiling needs a new authoritative base."""
        record = self.record()
        self.combine(record)
        record["decision"]["limits"]["hard_ms"] += 1
        with self.assertRaisesRegex(ci.Incomplete, "recomputed"):
            self.combine(record)

    def test_warning(self):
        """A passing target miss keeps the re-split visible."""
        decision = self.record()["decision"]
        self.assertIn("warning: re-split owed", ci.summary(decision), "Report target pressure")

    def test_base_includes(self):
        """The probe installs from a complete mirror of the base's local includes."""
        files = {"requirements-verification.txt": b"-r group/a.txt\n-r other.txt # second\n",
                 "group/a.txt": b"-r nested.txt\n", "group/nested.txt": b"# nested\n", "other.txt": b"# other\n"}
        staged = {}

        def install_or_collect(cmd, **kwargs):
            if "pip" in cmd:
                root = Path(cmd[-1])
                staged.update({name: (root.parent / name).read_bytes() for name in files
                               if (root.parent / name).is_file()})
            else:
                Path(cmd[4]).write_bytes(b"{}")
            return ci.subprocess.CompletedProcess(cmd, 0)

        def read(base, commit, path):
            self.assertEqual((base, commit), ("trusted", self.base), "Never install from the head")
            return files[path]

        with patch.object(ci, "blob", read), patch.object(ci.subprocess, "run", install_or_collect):
            ci.probe("head", "trusted", self.base, [])
        self.assertEqual(staged, files, "Every sibling and nested file must exist before pip")

    def test_include_cause(self):
        """A missing base include is identified before dependency installation."""
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(ci, "blob", side_effect=[b"-r absent.txt\n", OSError()]),
              self.assertRaisesRegex(ci.Incomplete, r"absent\.txt")):
            ci.copy_requirements(Path(folder), "trusted", self.base)

    def test_child_tail(self):
        """Both child failure routes keep the masked tail and the failing name."""
        for status in (1, 2):
            stream = io.StringIO()
            raw = b"discard\n" * 41 + b"token=fixture_marker\nFAIL: test_named\n"
            with self.subTest(status=status), redirect_stderr(stream), self.assertRaises(ci.Incomplete):
                ci.child_status(ci.subprocess.CompletedProcess([], status, stdout=raw))
            lines = stream.getvalue().splitlines()
            self.assertEqual((len(lines), lines[-2:]),
                             (40, ["budget | [sensitive diagnostic withheld]", "budget | FAIL: test_named"]),
                             "Show only the filtered final forty lines")

    def test_driver_cause(self):
        """Unexpected driver failures retain the exception's cause on stderr."""
        with redirect_stderr(io.StringIO()) as stream:
            try:
                raise ValueError("fixture marker")
            except ValueError:
                ci.driver_failure()
        self.assertIn("ValueError: fixture marker", stream.getvalue(), "Keep the last frame and message")

    def test_retired_warning(self):
        """A renamed fixture leaves a named warning and its successor remains due."""
        with patch.object(ci, "publish") as publish:
            ci.report_retired(["Cases.test_old", "Cases.test_kept"], ["Cases.test_new", "Cases.test_kept"])
        publish.assert_called_once_with("warning: reviewed fixture removed or renamed `Cases.test_old`")
