"""Witness S015 placement and pre-push decisions with offline fixtures."""
import contextlib
import io
import json
import unittest
from unittest.mock import patch

from verification import ci_budget_gate as gate
from verification.ci_budget import BudgetError, calculate
from verification.ci_budget_checks import _policy, _seed
from verification.push_kit import commit_push_unit as issuer

A = "tests.test_a.C.test_one"
B = "tests.test_b.C.test_two"
C = "tests.test_b.C.test_three"


def _roster(normal, retained, raw=(A, B, C)):
    scope = {"parts": 1, "assign": normal, "assign_retained": retained,
             "excluded": {"test_b": "B"}, "retained": [B[6:]]}
    with patch.object(gate.selector, "load_scope", return_value=scope):
        return gate.roster(list(raw), [A, B], scope)


def _decision(target=False, hard=False, suite=False):
    data = {"target_exceeded": [1] if target else [], "hard_exceeded": [1] if hard else [],
            "capacity_exceeded": suite, "suite_ms": 1, "capacity_ms": 1,
            "totals_ms": {1: 1}, "largest_ids": {1: [A]}, "charges": {A: {"charge_ms": 1}}}
    with contextlib.redirect_stdout(io.StringIO()) as log:
        gate.report(data)
    return log.getvalue()


class GateChecks(unittest.TestCase):
    def test_kept(self):
        """Only the named retained method rejoins ordinary discovery."""
        self.assertEqual(_roster({"test_a": 1}, {"test_b": 1}),
                         ([A[6:], B[6:]], {"test_a": 1, "test_b": 1}, 1), "Wrong kept roster")

    def test_collision(self):
        """Two spellings of one discovered ID cannot be counted twice."""
        with self.assertRaisesRegex(BudgetError, "Duplicate canonical"):
            _roster({"test_a": 1}, {"test_b": 1}, (A, A[6:], B))

    def test_overlap(self):
        """A retained assignment cannot overwrite an ordinary assignment."""
        with self.assertRaisesRegex(BudgetError, "Overlapping"):
            _roster({"test_a": 1, "test_b": 1}, {"test_b": 1})

    def test_retained(self):
        """An unplaced retained method cannot enter by fallback."""
        with self.assertRaisesRegex(BudgetError, "stale retained"):
            _roster({"test_a": 1}, {})

    def test_explicit(self):
        """Ordinary assignments must cover exactly the discovered kept modules."""
        for normal in ({}, {"test_a": 1, "test_z": 1}):
            with self.subTest(normal=normal), self.assertRaisesRegex(BudgetError, "stale explicit"):
                _roster(normal, {"test_b": 1})

    def test_projection(self):
        """Each individual part must match the explicit selection."""
        with (patch.object(gate.selector, "part_of", return_value=2),
              self.assertRaisesRegex(BudgetError, "Selector mismatch")):
            _roster({"test_a": 1}, {"test_b": 1})

    def test_denominator(self):
        """A workflow denominator cannot diverge from scope."""
        with self.assertRaisesRegex(BudgetError, "denominator"):
            gate.matrix("  part: [1]\n  INTEVIA_S015_PART: ${{ matrix.part }}/2", 1)

    def test_limits(self):
        """Hard and capacity independently block push."""
        for key in ("hard", "suite"):
            with self.subTest(key=key), self.assertRaisesRegex(BudgetError, "Budget exceeded"):
                _decision(**{key: True})

    def test_target_advisory(self):
        """A target-only excess must be visible and must allow a push."""
        try:
            self.assertIn("WARNING target exceeded in parts [1]", _decision(target=True))
        except BudgetError as exc:
            self.fail(str(exc))

    def test_projected_admission(self):
        """The child admission uses hard and capacity rather than the target for refusal."""
        import json
        for price, verdict in ((810000, "PASS"), (810001, "PASS"), (950000, "PASS"), (950001, "REFUSED")):
            policy = json.dumps(_policy()).encode()
            raw = json.dumps(_seed(price)).encode()
            result = calculate(policy, raw, ["test_alpha.Case.test_a"], {"test_alpha": 1}, 1)
            def record():
                return gate._admission({}, result, policy, raw, b'{"parts":1}', ["tests.test_alpha.Case.test_a"], 1, [], [], 0, None, 0)
            self.assertEqual(record()["result"], verdict)
            result["capacity_exceeded"] = True
            self.assertEqual(record()["result"], "REFUSED")

    def test_pass(self):
        """A clear budget reports the part and leading charge."""
        self.assertIn("Part 1: 1 ms. Largest (ms): " + A + "=1", _decision(), "Missing leader")

    def test_error_tail(self):
        """Mask long sensitive values while preserving diagnostic names and line numbers."""
        raw = b'test_password_reset.py line 11: secrets tokenisation ABCDEFGH\nAPI_KEY=short'
        with contextlib.redirect_stderr(io.StringIO()) as log:
            gate.error_tail(raw, {"AUTH": "1", "TOKEN": "ABCDEFGH"})
        self.assertEqual(log.getvalue().splitlines(), [
            'test_password_reset.py line 11: secrets tokenisation [redacted]',
            '[sensitive diagnostic withheld]'], "Diagnostic lost or value disclosed")

    def test_zero_report(self):
        """The gate reports the number of observations raised by one print step."""
        with contextlib.redirect_stdout(io.StringIO()) as log:
            gate.report_zeros(2)
        self.assertIn("2 printed zero(s) raised to 1000 microseconds", log.getvalue(),
                      "The correction must be visible")

    def test_inner_timeout(self):
        """Discovery has its own ceiling and leaves cleanup time under the outer one."""
        for outer, deadline in ((400, 220), (150, 140)):
            with self.subTest(outer=outer):
                fault = gate.subprocess.TimeoutExpired("discover", 1, stderr=b"blocked")
                with (patch.object(gate.time, "monotonic", return_value=100),
                      patch.object(gate, "run_child", side_effect=fault) as child,
                      contextlib.redirect_stderr(io.StringIO()) as log,
                      self.assertRaisesRegex(BudgetError, "Discovery deadline")):
                    gate._collect([], {}, outer)
                self.assertEqual((child.call_count, child.call_args.args[1], log.getvalue()),
                                 (1, deadline, "blocked\n"), "Refuse once at the earlier deadline with diagnostics")

    def test_admission_wire(self):
        """The measured gate record must survive JSON and the issuer's own identity checks."""
        config = _policy()
        names = [n + ".test_one" for n in config["reference_set"]["classes"]]
        seed = _seed(900)
        seed["tests"] = {n: {"part": 1, "charge_ms": 900} for n in names}
        seed["tests"]["test_old.Case.test_gone"] = dict(part=1, charge_ms=1200)
        policy, inventory, scope = json.dumps(config).encode(), json.dumps(seed).encode(), b'{"parts":1}'
        new, extra = "test_alpha.Case.test_new", "test_alpha.Case.test_unknown"
        kept = names + [new, extra]
        times = {n: 1000 for n in names + [new]}
        result = calculate(policy, inventory, kept, {n.split(".")[0]: 1 for n in names}, 1, measured_us=times)
        args = ["c" * 40, "times", "d" * 64, "summary", "e" * 64]
        identity = {"tree": args[0], "attempt": "f" * 32}
        raw = ["tests." + n for n in kept]
        record = gate._admission(identity, result, policy, inventory, scope, raw, 1,
                                 config["reference_set"]["classes"], args, 1, times, 2.5)
        data = json.loads(json.dumps(record))
        self.assertEqual((data["evidence"], data["references"], data["raised_zeros"], data["fallback_ids"],
                          data["overlap"]["ci_ms"], data["overlap"]["local_us"], data["roster"]["kept_digest"]),
                         ({"timings": args[2], "summary": args[4]}, config["reference_set"]["classes"],
                          1, [extra], 2700, 3000, gate.selector.digest(raw)),
                         "Bind both hashes, references, calibration, correction count, fallback and raw roster")
        self.assertEqual((data["measured_ms"], data["discovery_seconds"], data["overlap"]),
                         ({new: 900}, 2.5, {"count": 3, "ci_ms": 2700, "local_us": 3000}),
                         "Keep the measured price and compact calibration")
        inputs = dict(kit=gate.Path(issuer.__file__).read_bytes(), policy=policy, inventory=inventory, scope=scope, gate=gate.Path(gate.__file__).read_bytes())
        self.assertEqual((data["removed_ids"], data["removed_ms_by_base_part"]),
                         (["test_old.Case.test_gone"], {"1": 1200}), "Preserve every lost price at its old part")
        issuer._check(data, identity, inputs, issuer._pair(args[1:]))

        known = calculate(policy, inventory, names, {n.split(".")[0]: 1 for n in names}, 1,
                          measured_us={n: 1000 for n in names})
        unchanged = gate._admission(identity, known, policy, inventory, scope, names, 1,
                                    config["reference_set"]["classes"], args, 0, {n: 1000 for n in names}, 1.5)
        self.assertEqual(unchanged["overlap"], data["overlap"], "Keep sums even when no new ID needs conversion")
