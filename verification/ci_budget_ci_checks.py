"""Offline witnesses for event selection, decision transport and combination."""
from contextlib import redirect_stderr, redirect_stdout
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
        """A passing target miss keeps projected pressure visible."""
        decision = self.record()["decision"]
        self.assertIn("warning: projected target exceeded", ci.summary(decision), "Report target pressure")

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

    def test_ordinary_change_between_unit_refreshes(self):
        """An ordinary PR or push may use main's current inventory across intervening landings."""
        for event in ("pull_request", "push"):
            self.ident["event"] = event
            for parent in (self.parent, "d" * 40):
                self.history = self.base + " " + parent
                with self.subTest(event=event, parent=parent), patch("sys.stdout", new_callable=io.StringIO) as output:
                    try:
                        self.assertIsNone(self.check(self.current))
                    except ci.Incomplete as exc:
                        self.fail(f"Ordinary change refused: {exc}")
                    self.assertIn(f"Pricing from main base {self.base} using measurements from commit "
                                  f"{self.parent} run 7 attempt 1.", output.getvalue())

    def test_inventory_only(self):
        """A changed inventory still requires a direct inventory-only proposal."""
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
        """Price drift generates a warning without ordering a split."""
        record = {"decision": {"priced": {"target_exceeded": [1]}}}
        with patch.object(ci, "publish") as publish:
            ci.verify_refresh(record, None)
        publish.assert_called_once_with("Price warning only. Priced parts over target [1]")

    def test_placement_only(self):
        """Move a retained module off an overloaded part without changing main's prices."""
        slow, fast = "test_slow.Case.test_one", "test_fast.Case.test_one"
        prices = _seed(500000)
        prices["parts"] = 2
        prices["tests"][slow] = dict(part=1, charge_ms=320000)
        prices["tests"][fast] = dict(part=2, charge_ms=100000)
        self.current = ci.packed(prices)
        self.trees[self.head] = b"moved"
        ids = ["tests." + name for name in prices["tests"]]
        scope = dict(parts=2, assign={"test_alpha": 1, "test_fast": 2},
                     retained=[slow], excluded={"test_slow": "A"}, assign_retained={"test_slow": 1})

        def read(commit, path):
            self.assertEqual(commit, self.base)
            return commit, path, {ci.TIMINGS: self.current, "verification/ci_budget_policy.json": ci.packed(_policy())}[path]

        original = ci.make_record(self.ident, read, scope, ids, ids, {})["decision"]
        self.assertEqual(original["priced"]["target_exceeded"], [1])
        scope["assign_retained"]["test_slow"] = 2
        def placement_tree(root, op, *args):
            return self.git(root, op, *args).replace(b"\tmodule.py\x00", b"\tverification/ci_scope.json\x00")

        inventory = {("trusted", self.base, ci.TIMINGS): self.current,
                     ("head", self.head, ci.TIMINGS): ci.packed(prices)}
        with patch.object(ci, "git", placement_tree), patch.object(ci, "blob", side_effect=lambda *args: inventory[args]):
            self.assertFalse(ci.only_inventory("trusted", self.base, "head", self.head))
            proposal = ci.refresh_state("trusted", "head", self.ident, ci.blob("trusted", self.base, ci.TIMINGS),
                                        ci.blob("head", self.head, ci.TIMINGS))
        self.assertIsNone(proposal)
        record = ci.make_record(self.ident, read, scope, ids, ids, {})
        decision = record["decision"]
        self.assertEqual(decision["timings_sha256"], ci.digest(self.current))
        self.assertEqual(decision["priced"]["totals_ms"], {"1": 500000, "2": 420000})
        self.assertEqual((decision["verdict"], decision["priced"]["target_exceeded"],
                          decision["fallback"]["count"], record["reasons"]), ("PASS", [], 0, []))
        with patch.object(ci, "publish") as publish:
            ci.verify_refresh(record, proposal)
        publish.assert_not_called()


class SplitChecks(unittest.TestCase):
    def setUp(self):
        from verification import ci_split
        self.split = ci_split
        self.flow = "    part: [1, 2]\n    INTEVIA_S015_PART: ${{ matrix.part }}/2\n"

    def test_split_keep(self):
        prior = {"a": 2, "b": 1}
        for price in (750000, 750001, 810000):
            with self.subTest(price=price):
                self.assertEqual(self.split.choose({"a": price, "b": 1}, prior, 2, _policy()),
                                 (prior, {1: 1, 2: price}, "keep"))

    def test_split_ties(self):
        weights = dict(d=4, c=4, b=5, a=5)
        prior = dict(a=2, b=2, c=1, d=1)
        expected = (dict(a=2, b=1, c=1, d=2), {1: 9, 2: 9})
        for items in (weights, dict(reversed(weights.items()))):
            self.assertEqual(self.split.lpt(items, prior, 2, 10, False), expected)

    def test_split_grow(self):
        slow, fast = "test_slow.Case.test_one", "test_fast.Case.test_one"
        raw = _seed(440000)
        raw["parts"] = 2
        raw["tests"][slow] = dict(part=1, charge_ms=440000)
        raw["tests"][fast] = dict(part=2, charge_ms=440000)
        scope = dict(parts=2, assign={"test_alpha": 1, "test_fast": 2},
                     retained=[slow], excluded={"test_slow": "A"}, assign_retained={"test_slow": 1})
        new, flow, report = self.split.plan(scope, ci.packed(raw), ci.packed(_policy()), self.flow, breach=True)
        self.assertEqual((new["parts"], new["assign"], new["assign_retained"]),
                         (3, scope["assign"], {"test_slow": 3}))
        self.assertEqual(flow, self.flow.replace("1, 2]", "1, 2, 3]").replace("/2", "/3"))
        self.assertEqual(report["totals_ms"], {1: 440000, 2: 440000, 3: 440000})
        self.assertEqual(scope["assign_retained"], {"test_slow": 1})

    def test_split_stale(self):
        for text, cause in ((self.flow.replace("/2", "/3"), "denominator"),
                            (self.flow.replace("1, 2", "2, 1"), "matrix")):
            with self.assertRaisesRegex(self.split.BudgetError, cause):
                self.split.workflow(text, 2, 3)

    def test_split_heavy(self):
        with self.assertRaisesRegex(self.split.BudgetError, "Work inside.*test_alpha.*810001"):
            self.split.choose({"test_alpha": 810001}, {"test_alpha": 1}, 1, _policy(), breach=True)

    def test_split_reserve(self):
        """An indivisible 800,000 ms module can still fit after a breach."""
        weights = dict(a=800000, b=11000, c=20000)
        previous = dict(a=1, b=1, c=2)
        result = self.split.choose(weights, previous, 2, _policy(), breach=True)
        self.assertEqual(result, (dict(a=1, b=2, c=2), {1: 800000, 2: 31000},
                                  "full LPT without full reserve"))

    def test_split_first_excess(self):
        """A floor breach at 810,001 ms starts a tighter packing attempt."""
        weights = dict(a=500000, b=310001, c=100000)
        previous = dict(a=1, b=1, c=2)
        self.assertEqual(self.split.choose(weights, previous, 2, _policy(), breach=True),
                         (dict(a=1, b=2, c=2), {1: 500000, 2: 410001}, "seeded LPT"))

    def test_split_capacity(self):
        weights = {str(i): 410000 for i in range(13)}
        previous = {str(i): 1 + i % 12 for i in range(13)}
        with self.assertRaisesRegex(self.split.BudgetError, "No LPT placement.*12 parts.*Best peak 820000 ms.*Hard excess: False"):
            self.split.choose(weights, previous, 12, _policy(), breach=True)

    def test_split_full_retry(self):
        weights = dict(a=500000, b=390000, c=360000, d=250000)
        previous = dict(a=1, b=1, c=2, d=2)
        placed, loads, method = self.split.choose(weights, previous, 2, _policy(), breach=True)
        self.assertEqual((placed, loads, method),
                         (dict(a=1, b=2, c=2, d=1), {1: 750000, 2: 750000}, "full LPT"))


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

    def stage(self, part):
        """A LAND receipt and its staged small files only; no S015 evidence folder exists (C1-961)."""
        policy = ci.packed(_policy())
        stage = self.root / "refresh_91_attempt_2"
        stage.mkdir()
        ids = [10, 11, 12, 13]
        proof = dict(identity=dict(repository=self.r.REPO, workflow="S015 verification", event="push",
                                   head=self.head, run="91", attempt="2"),
                     projections={"1": dict(count=1, digest=self.digest)},
                     decision=dict(verdict="PASS", policy_sha256=ci.digest(policy), parts=1,
                                   roster=dict(kept_count=1), fallback=dict(count=1),
                                   projected=dict(charges={A: dict(part=1, charge_ms=45000, origin="unmeasured")},
                                                  removed_ids=[])))
        files = {"RUN.json": dict(databaseId=91, attempt=2, headSha=self.head, event="push", status="completed",
                                  conclusion="success", jobs=[dict(databaseId=i) for i in ids]),
                 "JOBS.json": dict(total_count=4, jobs=[dict(id=i, run_id=91, run_attempt=2, head_sha=self.head,
                                                             conclusion="success") for i in ids]),
                 "CI_BUDGET.json": proof, "part1.json": part}
        digests = {}
        for name, value in files.items():
            raw = self.r.encode(value)
            (stage / name).write_bytes(raw)
            digests[name] = self.r.sha(raw)
        receipt = self.r.encode(dict(head=self.head, run=91, attempt=2, parts=1, files=digests))
        (stage / "RECEIPT.json").write_bytes(receipt)
        real = self.r.propose
        return stage, self.r.sha(receipt), patch.object(
            self.r, "propose", lambda proof, files, _policy_bytes, *rest: real(proof, files, policy, *rest))

    def test_refresh_small_files(self):
        """Propose works from the staged receipt and small timings files alone."""
        stage, receipt, policy = self.stage(self.compact())
        out = self.root / "proposal"
        with policy, redirect_stdout(io.StringIO()):
            self.r.refresh(stage, self.head, 91, 2, out, receipt)
        self.assertEqual(ci._read((out / "ci_timings.json").read_bytes())["tests"],
                         {A: {"part": 1, "charge_ms": 810001}})
        self.assertFalse(any(p.name.startswith("artifact_") for p in self.root.iterdir()))

    def test_refresh_staged_bytes(self):
        """A part file changed after LAND staged it is refused before any pricing."""
        stage, receipt, policy = self.stage(self.compact())
        (stage / "part1.json").write_bytes(self.r.encode(dict(self.compact(), measured_ms={A: 1})))
        with policy, self.assertRaisesRegex(ci.BudgetError, "Staged bytes differ for part1.json"):
            self.r.refresh(stage, self.head, 91, 2, self.root / "proposal", receipt)

    def test_refresh_part_identity(self):
        """A part file from another attempt, even with a matching receipt, is refused by its identity."""
        stage, receipt, policy = self.stage(dict(self.compact(), attempt=1))
        with policy, self.assertRaisesRegex(ci.BudgetError, "Timing identity"):
            self.r.refresh(stage, self.head, 91, 2, self.root / "proposal", receipt)


class RepairChecks(unittest.TestCase):
    def setUp(self):
        self.good, self.base, self.head = "a" * 40, "b" * 40, "c" * 40
        self.ident = dict(repository="alchemyofacceptance/INTEVIA", base=self.base, head=self.head,
                          tree="d" * 40, event="pull_request")
        self.current, self.fixed = ci.packed(_seed(1)), ci.packed(_seed(2))
        self.proof = dict(base=self.base, head=self.head, tree=self.ident["tree"], evidence="9" * 64,
                          run=7, attempt=2, kind="GO1", reversible=True, direction="8" * 64, good=self.good)

    def route(self, *, parent=None, origin=None, single=True, raw=None):
        def git(root, op, *args):
            if op == "rev-parse":
                return (("d" if args[0].startswith(self.good) else "f") * 40).encode()
            raise AssertionError(op)

        with (patch.object(ci, "git", git), patch.object(ci, "sole", side_effect=[origin or self.good, parent or self.base]),
              patch.object(ci, "only_inventory", return_value=single), patch.object(ci, "blob", return_value=b"earlier")):
            return ci.repair_route("base", "head", self.ident, self.current, self.fixed,
                                   ci.packed(self.proof).decode() if raw is None else raw)

    def correction(self):
        for key in ("direction", "reversible", "good"):
            del self.proof[key]
        self.proof.update(kind="GO2", source=self.good, attempt=1, rebuilt=ci.digest(self.fixed))
        self.ident["tree"] = self.proof["tree"] = "e" * 40

    def test_revert_authority(self):
        """An exact ordinary revert names the undone commit without granting a repair."""
        self.assertEqual(self.route(), "GO1")
        del self.ident["repair"]
        with patch("sys.stdout", new_callable=io.StringIO) as log:
            try:
                self.assertIsNone(self.route(raw=""))
            except ci.Incomplete as exc:
                self.fail(str(exc))
        self.assertIn("NOTICE exact revert of " + self.base, log.getvalue())
        self.assertNotIn("repair", self.ident)

    def test_blank_marker(self):
        """Whitespace is absent and padding cannot change the approval identity."""
        self.ident["tree"] = "e" * 40
        with patch("sys.stdout", new_callable=io.StringIO) as log:
            try:
                self.assertIsNone(self.route(raw=" \n\t"))
            except ci.Incomplete as exc:
                self.fail(str(exc))
        self.assertNotIn("NOTICE exact revert", log.getvalue())
        self.ident["tree"] = self.proof["tree"]
        raw = ci.packed(self.proof)
        self.route(raw=" " + raw.decode() + "\n")
        self.assertEqual(self.ident["repair"]["authority"], ci.digest(raw))

    def test_marker_root(self):
        """A bad JSON root or duplicate key identifies the variable without echoing its value."""
        for raw, cause in (("bad", "root: invalid JSON"), ("[]", "root: expected"), ("{}", "kind"),
                           ('{"kind":"GO1","kind":"GO1"}', "duplicate field kind")):
            with self.subTest(raw=raw), self.assertRaisesRegex(ci.Incomplete, "TAR8_REPAIR " + cause):
                self.route(raw=raw)

    def test_marker_fields(self):
        """Every missing or mistyped repair field is diagnosed before evidence use."""
        for mode in ("GO1", "GO2"):
            if mode == "GO2":
                self.correction()
            for key in self.proof:
                short = self.proof.copy()
                del short[key]
                for data in (short, dict(self.proof, **{key: []})):
                    with self.subTest(mode=mode, key=key), self.assertRaisesRegex(ci.Incomplete, "TAR8_REPAIR .*" + key):
                        ci.parse_repair(ci.packed(data).decode())
        with self.assertRaisesRegex(ci.Incomplete, "TAR8_REPAIR root: unexpected"):
            ci.parse_repair(ci.packed(dict(self.proof, extra=True)).decode())

    def test_revert_tree(self):
        """An unrelated tree cannot use the exact-revert route."""
        self.ident["tree"] = self.proof["tree"] = "e" * 40
        with self.assertRaisesRegex(ci.Incomplete, "exact preceding"):
            self.route()

    def test_repair_identity(self):
        """A grant for another candidate cannot be replayed."""
        for key in ("head", "base", "tree"):
            with patch.dict(self.proof, {key: "8" * 40}), self.assertRaisesRegex(ci.Incomplete, "does not bind"):
                self.route()

    def test_repair_parent(self):
        """A repair cannot hide another parent."""
        with self.assertRaisesRegex(ci.Incomplete, "exactly the current main"):
            self.route(parent="9" * 40)

    def test_repair_retry(self):
        """The driver requires an actual retry and a reversible grant."""
        for delta in (dict(attempt=1), dict(reversible=False)):
            with patch.dict(self.proof, delta), self.assertRaisesRegex(ci.Incomplete, "failed full retry"):
                self.route()

    def test_correction_source(self):
        """A correction uses the original source commit, run and attempt."""
        self.correction()
        self.assertEqual(self.route(), "GO2")
        for key, wrong in (("source", self.base), ("run", 8), ("attempt", 2)):
            with patch.dict(self.proof, {key: wrong}), self.assertRaisesRegex(ci.Incomplete, "same original"):
                self.route()

    def test_correction_bytes(self):
        """Different prices from the same run do not count as a rebuild."""
        self.correction()
        self.proof["rebuilt"] = "0" * 64
        with self.assertRaisesRegex(ci.Incomplete, "reviewed rebuild"):
            self.route()

    def test_correction_once(self):
        """The original source must be the faulty refresh's immediate parent."""
        self.correction()
        with self.assertRaisesRegex(ci.Incomplete, "original inventory-only"):
            self.route(origin="f" * 40)

    def test_correction_only(self):
        """The correcting child may change only the inventory."""
        self.correction()
        with patch.object(ci, "only_inventory") as check:
            # Exercise the real route with different answers for the two edges.
            check.side_effect = [True, False]
            with (patch.object(ci, "sole", side_effect=[self.good, self.base]),
                  patch.object(ci, "git", return_value=b"f" * 40), patch.object(ci, "blob", return_value=b"old"),
                  self.assertRaisesRegex(ci.Incomplete, "inventory alone")):
                ci.repair_route("base", "head", self.ident, self.current, self.fixed, ci.packed(self.proof).decode())

    def test_correction_followup(self):
        """Relabelling a second correction as a fresh inventory is refused."""
        proposed = ci.packed(dict(_seed(5), source_commit=self.base))
        with (patch.object(ci, "git", return_value=(self.base + " " + "e" * 40).encode()),
              patch.object(ci, "only_inventory", return_value=True), patch.object(ci, "blob", return_value=self.fixed),
              self.assertRaisesRegex(ci.Incomplete, "Corrected inventory")):
            ci.refresh_state("base", "head", self.ident, self.current, proposed)


class CapabilityChecks(unittest.TestCase):
    def setUp(self):
        from verification import ci_capability, ci_split
        self.cap, self.split = ci_capability, ci_split
        self.rows = [dict(run=1, event="push", branch="main", seconds=[10, 30], attempt_seconds=40),
                     dict(run=2, event="push", branch="main", seconds=[12, 34], attempt_seconds=60)]
        self.data = dict(parts=2, scope_sha256="a" * 64, runs=self.rows)

    def evaluate(self):
        return self.cap.evaluate(self.data, 2, "a" * 64)

    def test_age(self):
        """Age counts first-parent edges from the measurement to the event base."""
        history = ("b" * 40 + "\n" + "c" * 40 + "\n" + "a" * 40 + "\n").encode()
        with patch.object(ci, "git", return_value=history) as git, patch("sys.stdout", new_callable=io.StringIO) as log:
            ci.age_notice("trusted", "b" * 40, ci.packed(_seed(1)))
            git.assert_called_once_with("trusted", "rev-list", "--first-parent", "b" * 40)
            self.assertIn("through base=2, strictly between=1", log.getvalue())

    def test_missing_history(self):
        """An unreadable history prints a cause and cannot refuse the budget."""
        with patch.object(ci, "git", side_effect=OSError), patch("sys.stdout", new_callable=io.StringIO) as log:
            ci.age_notice("trusted", "b" * 40, ci.packed(_seed(1)))
            self.assertIn("age unknown", log.getvalue())

    def test_fallback_notice(self):
        """A second new method in the same part uses another full fallback charge."""
        ids = ["tests." + A, "tests.test_alpha.Case.test_new", "tests.test_alpha.Case.test_more"]
        def read(commit, path):
            return commit, path, ci.packed(_seed(750000) if path == ci.TIMINGS else _policy())
        with patch("sys.stdout", new_callable=io.StringIO) as log:
            result = ci.make_record(dict(base="b" * 40, event="push"), read,
                                    dict(assign=dict(test_alpha=1), parts=1, retained=[], excluded={}), ids, ids, {})
        self.assertIn("Unmeasured since inventory: 2 at 45000 ms", log.getvalue())
        self.assertEqual(result["decision"]["projected"]["totals_ms"], {"1": 840000})
        self.assertEqual(result["decision"]["priced"]["totals_ms"], {"1": 750000})

    def test_pooled(self):
        """Pooled residuals remove between-part differences and use within-part degrees of freedom."""
        report = self.evaluate()
        self.assertAlmostEqual(report["parts"]["1"]["sigma_s"], 5 ** 0.5)
        self.assertAlmostEqual(report["parts"]["2"]["mean_plus_3sigma_s"], 32 + 3 * 5 ** 0.5)
        self.assertAlmostEqual(report["parts"]["2"]["cpk"], (2100 - 32) / (3 * 5 ** 0.5))

    def test_attempt_clock(self):
        """L2 has its own sample, mean and dispersion including queue time."""
        clock = self.evaluate()["attempt"]
        self.assertEqual((clock["n"], clock["mean_s"], clock["limit_s"]), (2, 50, 2700))
        self.assertAlmostEqual(clock["mean_plus_3sigma_s"], 50 + 3 * 200 ** 0.5)
        self.rows[1]["attempt_seconds"] = None
        self.assertEqual(self.evaluate()["attempt"]["status"], "provisional")

    def test_warning_level(self):
        """The warning threshold is strict at 1.67."""
        self.assertEqual(self.cap.metric([101] * 5, 602, 100)["status"], "clear")
        self.assertEqual(self.cap.metric([102] * 5, 602, 100)["status"], "warning")

    def test_floor_level(self):
        """Equality at 1.33 warns and a lower value proposes review."""
        self.assertEqual(self.cap.metric([101] * 5, 500, 100)["status"], "warning")
        self.assertEqual(self.cap.metric([102] * 5, 500, 100)["status"], "breached")

    def test_small_sample(self):
        """Count runs, and leave zero dispersion unclassified."""
        self.assertTrue(self.cap.metric([1] * 29, 2100, 0)["under_30"])
        self.assertFalse(self.cap.metric([1] * 30, 2100, 0)["under_30"])
        self.assertEqual(self.cap.metric([1] * 30, 2100, 0)["status"], "unknown")

    def test_main_population(self):
        """PR clocks cannot enter the main estimate."""
        self.rows[0]["event"] = "pull_request"
        with self.assertRaisesRegex(ci.BudgetError, "Only main"):
            self.evaluate()

    def test_repeat_clock(self):
        """A rerun cannot count twice towards sample size."""
        self.rows[1]["run"] = 1
        with self.assertRaisesRegex(ci.BudgetError, "repeated"):
            self.evaluate()

    def test_scope_epoch(self):
        """Do not inherit per-part means from a different placement."""
        self.data["scope_sha256"] = "b" * 64
        with self.assertRaisesRegex(ci.BudgetError, "another scope"):
            self.evaluate()

    def test_soft_error(self):
        """Bad clock evidence produces a notice, never a refusal."""
        with patch.object(Path, "read_bytes", return_value=b"{}"), patch("sys.stdout", new_callable=io.StringIO) as log:
            self.assertIsNone(self.cap.observe(Path("history"), 2, "a" * 64))
            self.assertIn("Capability unavailable", log.getvalue())

    def test_floor_trigger(self):
        """A floor breach can tighten a placement even below the old target."""
        weights = dict(a=450000, b=250000, c=200000)
        prior = dict(a=1, b=1, c=2)
        result = self.split.choose(weights, prior, 2, _policy(), breach=True)
        self.assertLess(max(result[1].values()), 700000)
        self.assertEqual(result[0]["b"], 2)

    def test_price_only(self):
        """Price drift alone no longer moves a part."""
        weights = dict(a=500000, b=320000, c=200000)
        prior = dict(a=1, b=1, c=2)
        self.assertEqual(self.split.choose(weights, prior, 2, _policy()), (prior, {1: 820000, 2: 200000}, "keep"))

    def test_denominator_pricing(self):
        """A three-part candidate is billed from the two-part source under its own assignments."""
        raw = _seed(500000)
        raw.update(parts=2)
        raw["tests"]["test_beta.Case.test_b"] = dict(part=1, charge_ms=320000)
        raw["tests"]["test_gamma.Case.test_c"] = dict(part=2, charge_ms=100000)
        ids = ["tests." + name for name in raw["tests"]]
        scope = dict(parts=3, assign=dict(test_alpha=1, test_beta=3), excluded=dict(test_gamma="A"),
                     retained=["test_gamma.Case.test_c"], assign_retained=dict(test_gamma=2))
        def read(commit, path):
            return commit, path, ci.packed(raw if path == ci.TIMINGS else _policy())
        record = ci.make_record(dict(base="b" * 40, event="pull_request"), read, scope, ids, ids, {})
        self.assertEqual(record["decision"]["priced"]["totals_ms"], {"1": 500000, "2": 100000, "3": 320000})
        self.assertEqual(record["projections"]["3"]["count"], 1)

    def test_unchanged_on_miss(self):
        """An advisory search miss leaves a hard-fitting placement intact."""
        raw = ci.packed(_seed(820000))
        scope = dict(parts=1, assign=dict(test_alpha=1), retained=[], excluded={}, assign_retained={})
        flow = "    part: [1]\n    INTEVIA_S015_PART: ${{ matrix.part }}/1\n"
        with patch("sys.stdout", new_callable=io.StringIO) as log:
            result = self.split.plan(scope, raw, ci.packed(_policy()), flow, breach=True)
        self.assertEqual(result[0], scope)
        self.assertIn("No tighter proposal", log.getvalue())

    def test_advisory_route(self):
        """Only a reported breach opens the proposal search."""
        self.assertFalse(self.split.should_pack(dict(n=5, breached=[], warnings=["1"])))
        self.assertTrue(self.split.should_pack(dict(n=5, attempt={"n": 5}, breached=["L2"], warnings=["L2"])))
        self.assertFalse(self.split.should_pack(None))

    def test_clock_report(self):
        """Soft output names the limiting part and distinguishes warnings from breaches."""
        self.rows[0]["seconds"] = [2096, 30]
        self.rows[1]["seconds"] = [2098, 34]
        self.rows.extend(dict(self.rows[0], run=i) for i in (3, 4, 5))
        for row in self.rows:
            row["attempt_seconds"] = None
        with patch.object(Path, "read_bytes", return_value=ci.packed(self.data)), patch("sys.stdout", new_callable=io.StringIO) as log:
            report = self.cap.observe(Path("clocks"), 2, "a" * 64)
        self.assertEqual(report["breached"], ["1"])
        self.assertIn("BREACHED Cpk below 1.33", log.getvalue())
        self.assertIn("L2 n=0 under 30", log.getvalue())

    def test_empty_trial(self):
        """An empty trial cannot displace the nonempty original bins."""
        weights, prior = dict(a=300000, b=200000), dict(a=1, b=2)
        with patch.object(self.split, "lpt", return_value=(dict(a=1, b=1), {1: 200000, 2: 0})):
            self.assertEqual(self.split.choose(weights, prior, 2, _policy(), breach=True)[0], prior)

    def test_move_preference(self):
        """Within one count, fewer moves precede a smaller peak."""
        weights = dict(a=500000, b=300000, c=200000, d=100000)
        prior = dict(a=1, b=1, c=2, d=1)
        first = (dict(prior, a=2), {1: 400000, 2: 700000})
        second = (dict(prior, b=2, d=2), {1: 500000, 2: 600000})
        with patch.object(self.split, "lpt", side_effect=[first, second]):
            self.assertEqual(self.split.choose(weights, prior, 2, _policy(), breach=True)[0], first[0])

    def test_peak_preference(self):
        """Equal moves favour the smaller peak."""
        weights = dict(a=500000, b=300000, c=200000, d=100000)
        prior = dict(a=1, b=1, c=2, d=1)
        first = (dict(prior, a=2), {1: 400000, 2: 700000})
        second = (dict(prior, b=2), {1: 600000, 2: 500000})
        with patch.object(self.split, "lpt", side_effect=[first, second]):
            self.assertEqual(self.split.choose(weights, prior, 2, _policy(), breach=True)[0], second[0])

    def test_reprice_guard(self):
        """A false proposed total fails independent repricing."""
        scope = dict(parts=1, assign=dict(test_alpha=1), retained=[], excluded={}, assign_retained={})
        flow = "    part: [1]\n    INTEVIA_S015_PART: ${{ matrix.part }}/1\n"
        with patch.object(self.split, "choose", return_value=(scope["assign"], {1: 1}, "keep")), \
                self.assertRaisesRegex(ci.BudgetError, "Repriced split failed"):
            self.split.plan(scope, ci.packed(_seed(2)), ci.packed(_policy()), flow)

    def test_map_overlap(self):
        """Overlap gets its own refusal before retained inventory checks."""
        scope = dict(parts=1, assign=dict(test_alpha=1), retained=[], excluded={}, assign_retained=dict(test_alpha=1))
        with self.assertRaisesRegex(ci.BudgetError, "Overlapping placement"):
            self.split.plan(scope, ci.packed(_seed(2)), ci.packed(_policy()), "")

    def test_inside_destination(self):
        """A new folder inside the checkout must be refused before reading inputs."""
        dest = Path(self.split.__file__).parent / "unissued-proposal"
        with (patch.object(self.split.sys, "argv", ["ci_split.py", str(dest)]),
              patch.object(self.split.ci_scope, "load_scope", side_effect=ci.BudgetError("unexpected read")),
              self.assertRaisesRegex(ci.BudgetError, "outside the checkout")):
            self.split.main()

    def test_reference_fit(self):
        """Seconds are regressed on a common price in seconds, with signed residuals."""
        self.data["reference_ms"] = [1000, 3000]
        model = self.evaluate()["fit"]
        self.assertEqual((model["n"], model["pairs"], model["under_30"]), (2, 4, True))
        self.assertAlmostEqual(model["ratio"], 10.5)
        self.assertAlmostEqual(model["fixed_s"], 0.5)
        self.assertEqual([round(r[2]) for r in model["residuals"]], [-1, -2, 1, 2])

    def test_proposal_clock(self):
        """A proposal gets provisional L1 capability without supplying an observed mean."""
        self.data["reference_ms"] = [1000, 3000]
        report = self.evaluate()
        out = self.cap.forecast(report, {1: 2000, 2: 4000})
        self.assertTrue(out["provisional"])
        self.assertAlmostEqual(out["parts"]["1"]["predicted_s"], 21.5)
        self.assertAlmostEqual(out["parts"]["1"]["cpk"], (2100 - 21.5) / (3 * 5 ** 0.5))
        self.assertTrue(out["parts"]["2"]["extrapolated"])
        self.assertFalse(self.split.should_pack(report))

    def test_sigma_survives(self):
        """The old dispersion remains available without carrying any old part or L2 mean."""
        data = dict(scope_sha256="b" * 64, parts=3, runs=[], previous=[self.data])
        report = self.cap.evaluate(data, 3, data["scope_sha256"])
        self.assertEqual((report["parts"], report["attempt"]["n"], report["n"]), ({}, 0, 0))
        self.assertEqual(report["sigma_runs"], [1, 2])
        self.assertAlmostEqual(report["pooled_sigma_s"], 5 ** 0.5)
        data["runs"] = [dict(self.rows[0], run=3, seconds=[2, 3, 4])]
        self.assertEqual(self.cap.evaluate(data, 3, data["scope_sha256"])["parts"]["1"]["mean_s"], 2)

    def test_maximum_clock(self):
        """The slower tail stays visible beside every part index."""
        self.assertEqual([r["maximum_s"] for r in self.evaluate()["parts"].values()], [12, 34])

    def test_pr_eleven_parts(self):
        """A PR changes both maps and the workflow while charging ten-part main prices."""
        raw = _seed(1)
        raw["parts"] = 10
        raw["tests"] = {f"test_m{i}.Case.test_one": dict(part=min(i, 10), charge_ms=i) for i in range(1, 12)}
        ids = ["tests." + name for name in raw["tests"]]
        prior = dict(parts=10, assign={f"test_m{i}": min(i, 10) for i in range(1, 12) if i != 10},
                     assign_retained={"test_m10": 10}, retained=["test_m10.Case.test_one"], excluded={"test_m10": "A"})
        scope = dict(prior, parts=11, assign=dict(prior["assign"], test_m1=10, test_m11=11),
                     assign_retained={"test_m10": 1})
        flow = "  part: " + str(list(range(1, 11))) + "\n  INTEVIA_S015_PART: ${{ matrix.part }}/10\n"
        candidate = self.split.workflow(flow, 10, 11)
        self.assertIn("9, 10, 11]", candidate)
        self.assertIn("}}/11", candidate)
        ident = dict(base="b" * 40, head="c" * 40, event="pull_request", workflow_sha256=ci.digest(candidate.encode()),
                     scope_sha256=ci.digest(ci.packed(scope)))

        def read(commit, path):
            self.assertEqual(commit, ident["base"])
            return commit, path, ci.packed(raw if path == ci.TIMINGS else _policy())

        record = ci.make_record(ident, read, scope, ids, ids, {})
        self.assertEqual(record["decision"]["priced"]["totals_ms"],
                         {str(k): v for k, v in enumerate([10, 2, 3, 4, 5, 6, 7, 8, 9, 1, 11], 1)})
        self.assertEqual(record["projections"]["11"]["count"], 1)

    def test_minimum_parts(self):
        """Old dispersion cannot open packing before five new main observations."""
        previous = dict(self.data, scope_sha256="c" * 64, runs=list(self.rows))
        self.data["previous"] = [previous]
        self.data["runs"] = [dict(run=i, event="push", branch="main", seconds=[2099, 100], attempt_seconds=None)
                             for i in range(3, 8)]
        last = self.data["runs"].pop()
        report = self.evaluate()
        self.assertEqual(report["parts"]["1"]["status"], "provisional")
        self.assertFalse(self.split.should_pack(report))
        self.assertFalse(self.split.should_pack(dict(report, breached=["1"])))
        self.data["runs"].append(last)
        self.assertEqual(self.evaluate()["breached"], ["1"])
        self.assertTrue(self.split.should_pack(self.evaluate()))

    def test_minimum_whole(self):
        """Five job observations cannot replace a fifth complete attempt clock."""
        self.data["runs"] = [dict(run=i, event="push", branch="main", seconds=[100 + i, 200],
                                  attempt_seconds=2698 + i if i < 5 else None) for i in range(1, 6)]
        report = self.evaluate()
        self.assertEqual(report["attempt"]["status"], "provisional")
        self.assertFalse(self.split.should_pack(dict(report, breached=["L2"])))
        self.data["runs"][-1]["attempt_seconds"] = 2699
        self.assertEqual(self.evaluate()["breached"], ["L2"])
        self.assertTrue(self.split.should_pack(self.evaluate()))

    def test_uncertainty(self):
        """The interval includes mean and pooled scale error, with no category at four."""
        self.assertEqual(self.cap.metric([1] * 4, 4, 1)["uncertainty"], "not distinguishable at n = 4")
        result = self.cap.metric([1] * 5, 4, 1, 40)["uncertainty"]
        radius = 1.96 * (1/45 + 1/80) ** 0.5
        self.assertAlmostEqual(result["approx_95"][0], 1 - radius)
        self.assertAlmostEqual(result["approx_95"][1], 1 + radius)

    def test_sample_notice(self):
        """Each clock prints its own count and minimum even at a different sample size."""
        self.rows[0]["attempt_seconds"] = None
        with patch.object(Path, "read_bytes", return_value=ci.packed(self.data)), patch("sys.stdout", new_callable=io.StringIO) as log:
            self.cap.observe(Path("clocks"), 2, "a" * 64)
        self.assertIn("L1 n=2 minimum=5", log.getvalue())
        self.assertIn("L2 n=1 minimum=5", log.getvalue())

    def packing(self, first, second, third, operator=None):
        raw = _seed(first)
        raw["parts"] = 2
        raw["tests"]["test_beta.Case.test_b"] = dict(part=1, charge_ms=second)
        raw["tests"]["test_gamma.Case.test_c"] = dict(part=2, charge_ms=third)
        scope = dict(parts=2, assign=dict(test_alpha=1, test_beta=1, test_gamma=2),
                     excluded={}, retained=[], assign_retained={})
        flow = "    part: [1, 2]\n    INTEVIA_S015_PART: ${{ matrix.part }}/2\n"
        try:
            return self.split.plan(scope, ci.packed(raw), ci.packed(_policy()), flow, operator=operator)[2]
        except ci.BudgetError as exc:
            self.fail(str(exc))

    def test_operator_pack(self):
        """Either named operator can request a tighter proposal without a measured breach."""
        self.assertEqual(self.packing(500000, 250000, 200000)["method"], "keep")
        for operator in ("HG", "VC"):
            result = self.packing(500000, 250000, 200000, operator)
            self.assertLess(result["peak_ms"], 750000)
            self.assertEqual((result["requested_by"], result["pack_reasons"]), (operator, ["operator"]))

    def test_hard_pack(self):
        """The hard limit itself qualifies and one more millisecond triggers recovery."""
        self.assertEqual(self.packing(600000, 350000, 100000)["method"], "keep")
        result = self.packing(600000, 350001, 100000)
        self.assertEqual(result["pack_reasons"], ["hard"])
        self.assertLessEqual(result["peak_ms"], 810000)

    def test_hard_only_fit(self):
        """A module above target may remain when all parts can fit under hard."""
        result = self.packing(850000, 120000, 90000)
        self.assertEqual(result["peak_ms"], 850000)
        self.assertEqual(len(result["target_exceeded"]), 1)
        self.assertFalse(result["hard_exceeded"])

    def test_capacity_trigger(self):
        """Total charge at capacity fits, but redistribution cannot cure one millisecond over."""
        weights = {str(i): 810000 for i in range(1, 13)}
        previous = {k: int(k) for k in weights}
        try:
            self.assertEqual(self.split.choose(weights, previous, 12, _policy())[2], "keep")
        except ci.BudgetError as exc:
            self.fail(str(exc))
        weights["1"] += 1
        with self.assertRaisesRegex(ci.BudgetError, "Pack trigger: suite 9720001.*capacity 9720000"):
            self.split.choose(weights, previous, 12, _policy())

    def test_exact_fit(self):
        """When both greedy trials miss, two bins of fifteen fit eight plus seven and six plus five plus four."""
        weights = dict(a=8, b=7, c=6, d=5, e=4)
        previous = dict(a=1, b=1, c=1, d=2, e=2)
        bad = (previous, {1: 21, 2: 9})
        with patch.object(self.split, "lpt", return_value=bad):
            try:
                placed, loads, method = self.split.hard_fit(weights, previous, 2, 2, 15)
            except ci.BudgetError as exc:
                self.fail(str(exc))
        self.assertEqual((loads, method), ({1: 15, 2: 15}, "hard-limit recovery exact"))
        self.assertEqual(set(placed), set(weights))
        for part in loads:
            self.assertEqual(sum(weights[k] for k in placed if placed[k] == part), 15)

    def test_no_hard_fit(self):
        """An indivisible excess and a proven shortage of bins have different explanations."""
        with self.assertRaisesRegex(ci.BudgetError, "Indivisible modules.*large"):
            self.split.hard_fit({"large": 16}, {"large": 1}, 1, 2, 15)
        with self.assertRaisesRegex(ci.BudgetError, "No nonempty module placement.*2 parts"):
            self.split.hard_fit(dict(a=8, b=8, c=8), dict(a=1, b=1, c=2), 2, 2, 15)


class ExactCountChecks(unittest.TestCase):
    def setUp(self):
        from verification import ci_split
        self.split = ci_split
        self.flow = "    part: [1]\n    INTEVIA_S015_PART: ${{ matrix.part }}/1\n"
        self.scope = dict(parts=1, assign={"test_alpha": 1}, assign_retained={}, excluded={}, retained=[])
        self.policy = _policy()
        self.policy["reference_set"]["classes"] = ["test_alpha.Case"]
        self.raw = _seed(101)
        self.extra = "test_alpha.Case.test_extra"

    def proposal(self, count=1, ids=(A,), box=None):
        return self.split.exact_plan(self.scope, ci.packed(self.raw), ci.packed(self.policy),
                                     self.flow, count, list(ids), set(ids), box)

    def box(self, folder, include=True):
        from verification.ci_budget_run import KIT
        t, s = Path(folder) / "times", Path(folder) / "summary"
        times = {"tests." + A: 3}
        if include:
            times["tests." + self.extra] = 2
        t.write_bytes(ci.packed(times))
        digest = ci.digest(t.read_bytes())
        s.write_bytes(ci.packed(dict(verdict="PASS", kit=KIT, candidate_tree="b" * 40,
                                     timings_sha256=digest, tests=dict(listed=len(times), ran=len(times)))))
        return ["b" * 40, t, digest, s, ci.digest(s.read_bytes())]

    def test_exact_seventeen(self):
        """A request for seventeen fills all seventeen parts."""
        self.policy["max_parts"] = 17
        for i in range(16):
            module = f"test_m{i}"
            self.scope["assign"][module] = 1
            self.raw["tests"][module + ".Case.test_a"] = dict(part=1, charge_ms=100)
        new, _, report = self.proposal(17, self.raw["tests"])
        self.assertEqual(set(new["assign"].values()), set(range(1, 18)))
        self.assertEqual((report["parts"], report["peak_ms"]), (17, 101))

    def test_exact_policy(self):
        """A smaller policy maximum and the absolute maximum both bind."""
        for limit in (12, 17):
            self.policy["max_parts"] = limit
            with self.assertRaisesRegex(ci.BudgetError, f"max_parts {limit}"):
                self.proposal(limit + 1)

    def test_exact_zero(self):
        """Zero cannot request the automatic path."""
        with self.assertRaisesRegex(ci.BudgetError, "--parts 0"):
            self.proposal(0)

    def test_exact_overload(self):
        """A refusal reports every load in the best trial."""
        self.raw = _seed(950001)
        with self.assertRaisesRegex(ci.BudgetError, r"Best trial.*1: 950001"):
            self.proposal()

    def test_exact_empty(self):
        """A missing module cannot silently create an empty part."""
        with self.assertRaisesRegex(ci.BudgetError, "Best trial.*2: 0"):
            self.proposal(2)

    def test_exact_flow(self):
        """The matrix and denominator grow and shrink together."""
        self.scope["assign"]["test_beta"] = 1
        b = "test_beta.Case.test_b"
        self.raw["tests"][b] = dict(part=1, charge_ms=200)
        new, flow, _ = self.proposal(2, (A, b))
        self.assertEqual(flow, self.flow.replace("[1]", "[1, 2]").replace("/1", "/2"))
        self.scope, self.flow = new, flow
        single, text, _ = self.proposal(1, (A, b))
        self.assertEqual(set(single["assign"].values()), {1})
        self.assertEqual(text, flow.replace("[1, 2]", "[1]").replace("/2", "/1"))

    def test_exact_automatic(self):
        """Without a request the existing plan keeps a sound placement."""
        with patch.object(self.split, "fixed_count", side_effect=AssertionError("unexpected exact mode")):
            new, text, report = self.split.plan(self.scope, ci.packed(self.raw), ci.packed(self.policy), self.flow)
        self.assertEqual((new, text, report["method"]), (self.scope, self.flow, "keep"))

    def test_exact_ratio(self):
        """The shared calculator rounds the new charge up and preserves the old price."""
        with tempfile.TemporaryDirectory() as folder, patch.object(
                self.split, "calculate", wraps=self.split.calculate) as shared:
            _, _, report = self.proposal(ids=(A, self.extra), box=self.box(folder))
        self.assertEqual(shared.call_args.kwargs["measured_us"][self.extra], 2000000)
        self.assertEqual((report["measured_ms"], report["suite_ms"]), ({self.extra: 68}, 169))

    def test_exact_without_box(self):
        """A new method in an existing module needs box evidence."""
        with self.assertRaisesRegex(ci.BudgetError, "Unpriced.*--timings-out.*test_extra"):
            self.proposal(ids=(A, self.extra))

    def test_exact_partial_box(self):
        """Timing the reference alone cannot cover a new method."""
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(ci.BudgetError, "missing.*test_extra"):
            self.proposal(ids=(A, self.extra), box=self.box(folder, False))

    def test_exact_retirement(self):
        """A former retained method contributes no charge after retirement."""
        retired = "test_old.Case.test_was"
        self.raw["tests"][retired] = dict(part=1, charge_ms=930000)
        self.scope["excluded"]["test_old"] = "A"
        _, _, report = self.proposal()
        self.assertEqual((report["removed_ids"], report["suite_ms"]), ([retired], 101))

    def test_exact_warning(self):
        """A load at hard and above target survives with a warning."""
        self.raw = _seed(950000)
        _, _, report = self.proposal()
        self.assertEqual((report["target_exceeded"], report["hard_exceeded"]), ([1], []))

    def test_exact_order(self):
        """A lower peak wins at the current count and equal peaks favour fewer moves."""
        weights = dict(a=8, b=7, c=6, d=5)
        old = dict(a=1, b=1, c=2, d=2)
        placed, loads, _ = self.split.fixed_count(weights, old, 2, self.policy)
        self.assertEqual(max(loads.values()), 13)
        self.assertNotEqual(placed, old)
        prior = dict(a=1, b=1, c=2, d=2)
        placed, _, _ = self.split.fixed_count(dict(a=1, b=1, c=1, d=1), prior, 2, self.policy)
        self.assertEqual(placed, prior)

    def test_exact_record(self):
        """Hosted evidence binds scope and tree and rejects altered bytes."""
        proof = dict(identity=dict(tree="c" * 40, scope_sha256="d" * 64),
                     decision=dict(parts=1, verdict="PASS", roster=dict(kept_count=1),
                                   projected=dict(charges={A: dict(part=1)})))
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "record"
            p.write_bytes(ci.packed(proof))
            args = (self.scope, "d" * 64, [p, ci.digest(p.read_bytes())])
            self.assertEqual(self.split.exact_roster(*args, "c" * 40), ([A], {A}))
            with self.assertRaisesRegex(ci.BudgetError, "source-tree"):
                self.split.exact_roster(*args, "e" * 40)
            p.write_bytes(b"{}")
            with self.assertRaisesRegex(ci.BudgetError, "digest mismatch"):
                self.split.exact_roster(*args, "c" * 40)

    def test_exact_cli(self):
        """The CLI dispatches an exact count and keeps legacy invocation independent."""
        import json
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            here = root / "checkout" / "verification"
            here.mkdir(parents=True)
            flow = here.parent / self.split.FLOW
            flow.parent.mkdir(parents=True)
            flow.write_text(self.flow, encoding="utf-8")
            scope = dict(self.scope, version=2, groups={"A": "example"}, rulings=[], timing_source="example")
            (here / "ci_scope.json").write_bytes(ci.packed(scope))
            (here / "ci_timings.json").write_bytes(ci.packed(self.raw))
            (here / "ci_budget_policy.json").write_bytes(ci.packed(self.policy))
            for name, options in (("old", []), ("chosen", ["--parts", "1"])):
                dest = root / name
                with (patch.object(self.split, "__file__", str(here / "ci_split.py")),
                      patch.object(self.split.sys, "argv", ["ci_split.py", str(dest), *options]),
                      patch.object(self.split, "exact_roster", return_value=([A], {A})) as roster):
                    self.split.main()
                report = json.loads((dest / "SPLIT.json").read_bytes())
                self.assertEqual(roster.call_count, int(bool(options)))
                self.assertEqual(report["pack_reasons"], ["parts"] if options else [])
                self.assertEqual((dest / self.split.FLOW).read_bytes(), self.flow.encode())
