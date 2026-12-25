"""Prove run identity, conversion and admission with synthetic box evidence."""
import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from verification import ci_budget_run as run
from verification.ci_budget import BudgetError, _policy as read_policy, calculate
from verification.ci_budget_checks import A, B, _policy, _seed

REFS = ["test_alpha.Case", "test_beta.Case", "test_gamma.Case"]
TREE = "a" * 40
HASH = "d" * 64
SUMMARY = {"kit": "VC_ME_BOX_TEST_KIT_v1_7", "verdict": "PASS", "candidate_tree": TREE,
           "timings_sha256": HASH}
COUNTS = {"ran": Decimal(1), "listed": Decimal(1)}
DATA = {"tests." + A: Decimal("1.217")}


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _pair(observations):
    raw = json.dumps({"tests." + k: v for k, v in observations.items()}).encode()
    summary = json.dumps({**SUMMARY, "timings_sha256": _digest(raw),
                          "tests": {"ran": len(observations), "listed": len(observations)}}).encode()
    with patch.object(Path, "read_bytes", side_effect=[summary, raw]):
        return run.measured([TREE, "out", _digest(raw), "summary", _digest(summary)],
                            set(observations), REFS)


def _controls():
    return {label + ".test_a": 1.217 for label in REFS}


class RunChecks(unittest.TestCase):
    def test_absent(self):
        """An omitted pair leaves all new IDs unmeasured."""
        self.assertEqual(run.measured([], {A}, REFS), (None, 0), "No observations were supplied")

    def test_partial(self):
        """A partial pair cannot silently become an unmeasured run."""
        with self.assertRaisesRegex(BudgetError, "both box files"):
            run.measured([TREE, "out", HASH, "summary", ""], {A}, REFS)

    def test_missing_file(self):
        """An unreadable file stops measurement explicitly."""
        with patch.object(Path, "read_bytes", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(BudgetError, "Cannot read box evidence"):
                run._file("missing", HASH)

    def test_digest(self):
        """Either file changing after issue invalidates its digest."""
        with patch.object(Path, "read_bytes", return_value=b"changed"):
            with self.assertRaisesRegex(BudgetError, "digest mismatch"):
                run._file("evidence", HASH)

    def test_invalid_json(self):
        """Malformed evidence cannot be parsed as a usable observation."""
        with self.assertRaisesRegex(BudgetError, "Unreadable"):
            run._object(b'{"id":"a\tb"}')

    def test_duplicate(self):
        """A repeated duration must not overwrite an earlier observation."""
        with self.assertRaisesRegex(BudgetError, "duplicate"):
            run._object(b'{"same":1,"same":2}')

    def test_shape(self):
        """The run requires a nonempty JSON mapping."""
        for raw in (b"{}", b"[]", b"[1]"):
            with self.subTest(raw=raw), self.assertRaisesRegex(BudgetError, "nonempty"):
                run._object(raw)

    def test_positive(self):
        """A duration must be a finite nonnegative JSON number."""
        for value in (None, True, "1", Decimal(-1), Decimal("NaN"), Decimal("Infinity")):
            with self.subTest(value=value), self.assertRaisesRegex(BudgetError, "nonnegative finite"):
                run._seconds(value)

    def test_range(self):
        """An extreme positive exponent cannot expand into an unbounded integer."""
        with self.assertRaisesRegex(BudgetError, "conversion range"):
            run._seconds(Decimal("1e18"))

    def test_precision(self):
        """Sub-microsecond residues cannot disappear during conversion."""
        with self.assertRaisesRegex(BudgetError, "Fractional microsecond"):
            run._seconds(Decimal("1.0000001"))

    def test_verdict(self):
        """A failed run is never measurement evidence."""
        with self.assertRaisesRegex(BudgetError, "verdict"):
            run._identity({**SUMMARY, "verdict": "FAIL"}, TREE, HASH)

    def test_kit(self):
        """Only the named producer version supplies observations."""
        with self.assertRaisesRegex(BudgetError, "Unexpected box kit"):
            run._identity({**SUMMARY, "kit": "VC_ME_BOX_TEST_KIT_v1_5"}, TREE, HASH)

    def test_candidate(self):
        """An abbreviated candidate identity cannot prove a tree match."""
        with self.assertRaisesRegex(BudgetError, "Invalid verified"):
            run._identity({**SUMMARY, "candidate_tree": "abc"}, "abc", HASH)

    def test_tree(self):
        """A scratch commit cannot replace a matching full tree identity."""
        for value in (None, "b" * 40):
            summary = {**SUMMARY, "candidate_tree": value, "candidate_scratch_commit": TREE}
            with self.subTest(value=value), self.assertRaisesRegex(BudgetError, "different candidate"):
                run._identity(summary, TREE, HASH)

    def test_pair(self):
        """Two separately digest-checked files must belong to the same run."""
        with self.assertRaisesRegex(BudgetError, "bind these timings"):
            run._identity(SUMMARY, TREE, "e" * 64)

    def test_count(self):
        """Partial durations cannot undercount a completed run."""
        with self.assertRaisesRegex(BudgetError, "Incomplete box"):
            run._observations(DATA, {"ran": Decimal(2), "listed": Decimal(2)}, {A})

    def test_prefix(self):
        """Only a producer ID with one tests prefix is eligible."""
        with self.assertRaisesRegex(BudgetError, "Bad box test ID"):
            run._observations({"other." + A: Decimal(1)}, COUNTS, {A})

    def test_discovered(self):
        """An ID outside candidate discovery cannot affect calibration."""
        with self.assertRaisesRegex(BudgetError, "outside candidate"):
            run._observations(DATA, COUNTS, {B})

    def test_conversion(self):
        """The verified pair converts decimal seconds to exact canonical microseconds."""
        times, _ = _pair({**_controls(), B: 0.000001})
        self.assertEqual((times[A], times[B]), (1217000, 1), "Conversion or canonical ID differs")

    def test_zero(self):
        """Only a printed zero is raised by one millisecond and counted."""
        times, raised = _pair({**_controls(), B: 0, "test_other.C.test_x": 0.001})
        self.assertEqual((times[B], raised), (1000, 1), "Wrong zero conversion or count")

    def test_reference_policy(self):
        """The issued policy names the three classes approved under FQ."""
        policy = read_policy(Path(__file__).with_name("ci_budget_policy.json").read_bytes())
        self.assertEqual(policy["reference_set"], {"ruling": "FQ", "classes": [
            "test_uc4_organisation_assistance.LimitedMembershipReadTests",
            "test_office_record_services.TreasurerClauseMigrationTests",
            "test_c2_recovery.TimedWorkerTests"]}, "Reference policy differs from FQ")

    def test_reference_ruling(self):
        """Every reference set must name its ruling."""
        policy = _policy()
        for label in ("", "  ", None, 1):
            policy["reference_set"]["ruling"] = label
            with self.subTest(label=label), self.assertRaisesRegex(BudgetError, "Invalid reference"):
                read_policy(json.dumps(policy))

    def test_reference_revision(self):
        """A later named ruling can replace the set without changing the reader."""
        policy = _policy()
        policy["reference_set"] = {"ruling": "NEXT", "classes": REFS[:1]}
        try:
            actual = read_policy(json.dumps(policy))
        except BudgetError:
            self.fail("A valid successor ruling and one class must be accepted")
        self.assertEqual(actual, policy, "The reader must follow the issued set")

    def test_reference_shape(self):
        """A reference set must contain at least one well-formed class."""
        policy = _policy()
        for names in ([], ["bad"], ["test_a.123"], [REFS[0], 1]):
            policy["reference_set"]["classes"] = names
            with self.subTest(names=names), self.assertRaisesRegex(BudgetError, "Invalid reference"):
                read_policy(json.dumps(policy))

    def test_distinct_controls(self):
        """Duplicating a reference class cannot reduce the required set."""
        policy = _policy()
        policy["reference_set"]["classes"][2] = REFS[0]
        with self.assertRaisesRegex(BudgetError, "Invalid reference"):
            read_policy(json.dumps(policy))

    def test_reference_presence(self):
        """Each approved class needs a positive observation in the supplied run."""
        for label in REFS:
            for zero in (False, True):
                data = _controls()
                del data[label + ".test_a"]
                if zero:
                    data[label + ".test_a"] = 0
                with self.subTest(label=label, zero=zero), self.assertRaisesRegex(
                        BudgetError, "Missing positive FQ"):
                    _pair(data)

    def test_charging(self):
        """Only an observed new ID receives the same-run converted charge."""
        times = run._observations({"tests." + A: Decimal("1.25"), "tests." + B: Decimal("0.25")},
                                  {"ran": Decimal(2), "listed": Decimal(2)}, {A, B})
        result = calculate(json.dumps(_policy()), json.dumps(_seed(1000)), [A, B],
                           {"test_alpha": 1}, 1, measured_us=times)
        self.assertEqual(result["charges"][B]["charge_ms"], 200, "Incorrect calibrated charge")


PINS = dict(run.PRICE_ONLY)
MAIN = "1" * 40
MAIN_TREE = "2" * 40
CANDIDATE = "c" * 40


class PriceOnlyChecks(unittest.TestCase):
    """Landing A's one case: timings measured on main's tree price its direct child, and nothing else."""

    def setUp(self):
        self.raw = json.dumps({"tests." + k: v for k, v in _controls().items()}).encode()
        self.summary = self._summary(self.raw)
        self.facts = {"head_tree": CANDIDATE, "parents": [MAIN], "parent_tree": MAIN_TREE,
                      "changed": ["verification/ci_scope.json", "verification/ci_scope.py"]}
        pins = dict(parent=MAIN, tree=MAIN_TREE, summary_sha256=_digest(self.summary),
                    timings_sha256=_digest(self.raw))
        patcher = patch.dict(run.PRICE_ONLY, pins)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _summary(self, raw, tree=MAIN_TREE):
        count = len(json.loads(raw))
        return json.dumps({**SUMMARY, "candidate_tree": tree, "timings_sha256": _digest(raw),
                           "tests": {"ran": count, "listed": count}}).encode()

    def _measure(self, *, summary=None, raw=None, tree=CANDIDATE, digests=None, facts=None):
        summary = self.summary if summary is None else summary
        raw = self.raw if raw is None else raw
        timing_hash, summary_hash = digests or (_digest(raw), _digest(summary))
        with patch.object(Path, "read_bytes", side_effect=[summary, raw]), \
                patch.object(run, "_facts", return_value=self.facts if facts is None else facts), \
                patch("builtins.print"):
            return run.measured([tree, "out", timing_hash, "summary", summary_hash], set(_controls()), REFS)

    def test_accepted(self):
        """Main's own timings price the one direct child that changes only the named files."""
        times, zeros = self._measure()
        self.assertEqual((sorted(times), zeros), (sorted(_controls()), 0), "The approved evidence was not read")

    def test_ordinary_evidence_never_reads_git(self):
        """Evidence for the candidate's own tree follows the ordinary rule and needs no exception."""
        own = self._summary(self.raw, CANDIDATE)
        with patch.object(Path, "read_bytes", side_effect=[own, self.raw]), \
                patch.object(run, "_facts", side_effect=AssertionError("Git was consulted")):
            times, _ = run.measured([CANDIDATE, "out", _digest(self.raw), "summary", _digest(own)],
                                    set(_controls()), REFS)
        self.assertEqual(sorted(times), sorted(_controls()))

    def test_another_parent(self):
        """A later main, a merge or an orphan commit is refused: the allowance ended when main moved."""
        for parents in ([CANDIDATE], [MAIN, CANDIDATE], []):
            with self.subTest(parents=parents), self.assertRaisesRegex(BudgetError, "only parent must be main"):
                self._measure(facts={**self.facts, "parents": parents})

    def test_another_tree(self):
        """Evidence from any other tree, a main with another tree, or a different checkout is refused."""
        with self.subTest("evidence"), self.assertRaisesRegex(BudgetError, "different candidate"):
            self._measure(summary=self._summary(self.raw, "b" * 40))
        with self.subTest("main"), self.assertRaisesRegex(BudgetError, "that main has another tree"):
            self._measure(facts={**self.facts, "parent_tree": "b" * 40})
        with self.subTest("checkout"), self.assertRaisesRegex(BudgetError, "not the candidate tree"):
            self._measure(facts={**self.facts, "head_tree": "b" * 40})

    def test_one_changed_byte(self):
        """One changed byte in either evidence file is refused, whichever digest the operator then supplies."""
        approved = (_digest(self.raw), _digest(self.summary))
        summary = self.summary.replace(b"PASS", b"PASS ")
        raw = self.raw.replace(b"1.217", b"1.218", 1)
        self.assertNotEqual((summary, raw), (self.summary, self.raw))
        cases = (("summary", dict(summary=summary)), ("timings", dict(raw=raw, summary=self._summary(raw))),
                 ("timings alone", dict(raw=raw)))
        for label, files in cases:
            with self.subTest(label, digests="true"), self.assertRaisesRegex(
                    BudgetError, "two approved evidence files|bind these timings"):
                self._measure(**files)
            with self.subTest(label, digests="approved"), self.assertRaisesRegex(BudgetError, "digest mismatch"):
                self._measure(**files, digests=approved)

    def test_one_more_changed_file(self):
        """Any path beyond the named files is refused and named, the timing inventory included."""
        for path in ("core/models.py", "tests/test_added.py", "verification/ci_timings.json",
                     ".github/workflows/s015-verification.yml"):
            with self.subTest(path=path), self.assertRaisesRegex(BudgetError, "also changes " + re.escape(path)):
                self._measure(facts={**self.facts, "changed": self.facts["changed"] + [path]})

    def test_named_files(self):
        """The allowance names the approved main, its tree, the two evidence files and the five files of landing A."""
        self.assertEqual(PINS, {
            "parent": "737e4f43cdbfb3de8c5937b752b314a4fec55af9",
            "tree": "9c2e15d2e64cd1235eee90e9b80e35639c8c5dca",
            "summary_sha256": "36bb279978b3d5ce25f358c2220338496c9ac43ac0c9861b6c89f2d3a5976144",
            "timings_sha256": "7d035e843c20a431807a5edcd4b87733c35967dbc951e734db59d35a365ab86a",
            "paths": ("tests/test_ci_scope.py", "verification/ci_budget_run.py",
                      "verification/ci_budget_run_checks.py", "verification/ci_scope.json",
                      "verification/ci_scope.py")})

    def test_git_facts(self):
        """The facts come from Git itself: tree, sole parent and every changed path of the commit priced."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.run(
                    ["git", "-C", folder, "-c", "user.name=check", "-c", "user.email=check@example.invalid",
                     "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args], check=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()

            git("init", "-q")
            (root / "kept.txt").write_bytes(b"one\n")
            git("add", "-A")
            git("commit", "-q", "-m", "main")
            main = git("rev-parse", "HEAD")
            (root / "sub").mkdir()
            (root / "sub" / "new file.txt").write_bytes(b"two\n")
            (root / "kept.txt").write_bytes(b"three\n")
            git("add", "-A")
            git("commit", "-q", "-m", "candidate")
            with patch.object(run, "ROOT", root), patch.dict(run.PRICE_ONLY, parent=main):
                facts = run._facts()
            self.assertEqual(facts, {"head_tree": git("rev-parse", "HEAD^{tree}"), "parents": [main],
                                     "parent_tree": git("rev-parse", main + "^{tree}"),
                                     "changed": ["kept.txt", "sub/new file.txt"]})
