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

    def test_isolated_driver_startup(self):
        """The five trusted files must start without a checkout or installed packages."""
        import subprocess
        import sys

        files = ("ci_budget.py", "ci_budget_decision.py", "ci_budget_ci.py",
                 "ci_budget_probe.py", "push_kit/commit_push_unit.py")
        # Stop at entry to main, before the first environment, Git or pip operation.
        startup = """
import runpy
import sys

def stop(frame, event, arg):
    if event == "call" and frame.f_code.co_name == "main" and frame.f_globals.get("__name__") == "__main__":
        sys.setprofile(None)
        print("driver reached main")
        raise SystemExit(0)

runpy.run_path("verification/ci_budget_probe.py")
sys.argv = ["verification/ci_budget_ci.py", "decide"]
sys.setprofile(stop)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        with tempfile.TemporaryDirectory() as folder:
            for name in files:
                target = Path(folder, "verification", name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((Path(__file__).parent / name).read_bytes())
            result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", startup],
                                    cwd=folder, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        if result.returncode:
            ci.diagnostic(result.stderr)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, b"driver reached main"),
                         "The isolated driver or probe could not import from the five trusted files")


class RefreshChecks(unittest.TestCase):
    """The trusted driver separates acceptance, proposal and ordinary work."""

    def setUp(self):
        self.parent, self.base, self.head = "a" * 40, "b" * 40, "c" * 40
        self.old = ci.packed(_seed(1))
        self.current = ci.packed(_seed(2))
        self.ident = dict(base=self.base, head=self.head, event="pull_request")
        self.history = self.base + " " + self.parent
        self.trees = {self.parent: b"normal", self.base: b"normal", self.head: b"normal"}

    def git(self, root, op, *args):
        if op == "rev-list":
            return self.history.encode()
        sha = args[-1]
        if op == "cat-file":
            return b"parent " + (self.base if sha == self.head else self.parent).encode() + b"\n\nmessage"
        self.assertEqual(op, "ls-tree")
        return self.trees[sha] + b"\tmodule.py\x00" + sha.encode() + b"\tverification/ci_timings.json\x00"

    def check(self, raw):
        with patch.object(ci, "git", self.git), patch.object(ci, "blob", return_value=self.old):
            return ci.refresh_state("trusted", "head", self.ident, self.current, raw)

    def test_pending_refresh(self):
        """An inventory for a grandparent cannot open the next ordinary PR."""
        self.assertIsNone(self.check(self.current))
        self.history = self.base + " " + "d" * 40
        with self.assertRaisesRegex(ci.Incomplete, "Refresh pending for " + self.base):
            self.check(self.current)

    def test_inventory_only(self):
        """The only route out of pending is a direct inventory-only proposal."""
        self.trees[self.parent] = b"prior"
        proposed = dict(_seed(3), source_commit=self.base)
        self.assertEqual(self.check(ci.packed(proposed)), proposed)
        self.trees[self.head] = b"mixed"
        with self.assertRaisesRegex(ci.Incomplete, "inventory alone"):
            self.check(ci.packed(proposed))

    def test_proposal_source(self):
        """A stale source cannot masquerade as a refresh of this base."""
        self.history = self.base + " " + "d" * 40
        with self.assertRaisesRegex(ci.Incomplete, "inventory alone"):
            self.check(ci.packed(_seed(9)))

    def test_no_refresh_loop(self):
        """Once accepted, a timings-only landing cannot demand another."""
        with self.assertRaisesRegex(ci.Incomplete, "already landed"):
            self.check(ci.packed(dict(_seed(4), source_commit=self.base)))

    def test_drift_due(self):
        """CI names drift while the push kit enforces the planning limit."""
        record = {"decision": {"priced": {"target_exceeded": [1]}}}
        with patch.object(ci, "publish") as publish:
            ci.verify_refresh(record, None)
        publish.assert_called_once_with("Re-split required at next unit. Priced parts over target [1]")


class TimingChecks(unittest.TestCase):
    """Use the real part writer and a tiny synthetic collection."""

    def setUp(self):
        from verification import ci_refresh
        self.r = ci_refresh
        self.head = "b" * 40
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        evidence = self.root / "evidence"
        evidence.mkdir()
        self.name = "tests." + A
        self.digest = ci.digest(self.name.encode())
        (self.root / "QUALIFICATION_DECISION.json").write_bytes(ci.packed(dict(qualifying=True)))
        (evidence / "summary.json").write_bytes(ci.packed(dict(run_id="gh912p1", run_nonce="n", result="PASS",
                                                  identity=dict(commit=self.head, valid=True))))
        (evidence / "S015_collection.json").write_bytes(ci.packed(dict(
            run_nonce="n", ids=[self.name], count=1,
            ci_scope=dict(part="1/1", selected_count=1, selected_digest=self.digest))))
        self.path = evidence / "S015_isolation.jsonl"
        self.row = dict(checkpoint="TIMING", test=self.name, run_nonce="n", phases=dict(
            t_unittest=810, t_check=0.000001, t_gap="not_applicable", t_post=0, t_flush=0))
        self.path.write_bytes(ci.packed(self.row) + b"\n")

    def compact(self):
        return self.r.compact(self.root, self.head, 91, 2, 1, 1)

    def propose(self, data):
        policy = ci.packed(_policy())
        proof = dict(identity=dict(repository=self.r.REPO, workflow="S015 verification", event="push",
                                   head=self.head, run="91", attempt="2"),
                     projections={"1": dict(count=1, digest=self.digest)},
                     decision=dict(verdict="PASS", policy_sha256=ci.digest(policy), parts=1,
                                   roster=dict(kept_count=1), fallback=dict(count=1),
                                   projected=dict(charges={A: dict(part=1, charge_ms=45000, origin="unmeasured")},
                                                  removed_ids=["test_old.Case.test_old"])))
        return self.r.propose(proof, {1: data}, policy, self.head, 91, 2)

    def test_reprice(self):
        """The measured ceiling replaces fallback, with no retired row."""
        raw, report = self.propose(self.compact())
        self.assertEqual(ci._read(raw)["tests"], {A: {"part": 1, "charge_ms": 810001}})
        self.assertEqual(report["target_exceeded"], [1])

    def test_nonce(self):
        """Foreign observations cannot be relabelled as this run."""
        self.path.write_bytes(ci.packed(dict(self.row, run_nonce="other")))
        with self.assertRaisesRegex(ci.BudgetError, "Foreign isolation nonce"):
            self.compact()

    def test_repeat(self):
        """Two rows for one selected method must never overwrite each other."""
        self.path.write_bytes(self.path.read_bytes() * 2)
        with self.assertRaisesRegex(ci.BudgetError, "duplicate TIMING"):
            self.compact()

    def test_absence(self):
        """There is no fallback in a refresh."""
        self.path.write_bytes(b"")
        with self.assertRaisesRegex(ci.BudgetError, "Missing TIMING"):
            self.compact()

    def test_attempt_mix(self):
        """An earlier attempt of this same run must refuse."""
        with self.assertRaisesRegex(ci.BudgetError, "Timing identity"):
            self.propose(dict(self.compact(), attempt=1))

    def test_kept_identity(self):
        """Equal counts do not prove the same kept methods."""
        with self.assertRaisesRegex(ci.BudgetError, "Kept IDs"):
            self.propose(dict(self.compact(), measured_ms={"test_other.Case.test_other": 2}))
