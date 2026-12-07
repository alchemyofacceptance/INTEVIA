"""Witness S015 placement and pre-push decisions with offline fixtures."""
import contextlib
import io
import unittest
from unittest.mock import patch

from verification import ci_budget_gate as gate
from verification.ci_budget import BudgetError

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
        """Each budget flag independently blocks push."""
        for key in ("target", "hard", "suite"):
            with self.subTest(key=key), self.assertRaisesRegex(BudgetError, "Budget exceeded"):
                _decision(**{key: True})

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
