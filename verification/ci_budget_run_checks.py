"""Prove run identity, conversion and admission with synthetic box evidence."""
import hashlib
import json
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

    def test_seat_kit(self):
        """A test seat's run is admitted under its own name, and must bind the same tree and timings."""
        for seat in ({**SUMMARY, "kit": run.SEAT_KIT},
                     {**SUMMARY, "kit": run.SEAT_KIT_V3, "share": "1/1"}):
            run._identity(seat, TREE, HASH)
            for wrong in ({**seat, "candidate_tree": "b" * 40}, {**seat, "timings_sha256": "e" * 64},
                          {**seat, "verdict": "FAIL"}):
                with self.subTest(wrong=wrong), self.assertRaises(BudgetError):
                    run._identity(wrong, TREE, HASH)
        with self.assertRaisesRegex(BudgetError, "must be joined"):
            run._identity({**SUMMARY, "kit": run.SEAT_KIT_V3, "share": "1/4"}, TREE, HASH)

    def test_joined_requires_shares(self):
        """A joined summary requires its complete set of passing shares on the verified tree."""
        joined = {**SUMMARY, "kit": run.JOINED_KIT}
        shares = [{"share": f"{n}/4", "verdict": "PASS", "candidate_tree": TREE} for n in range(1, 5)]
        for wrong in (joined, {**joined, "shares": shares[:3]},
                      {**joined, "shares": shares[:3] + [shares[0]]},
                      {**joined, "shares": shares[:3] + [{**shares[3], "verdict": "FAIL"}]},
                      {**joined, "shares": shares[:3] + [{**shares[3], "candidate_tree": "b" * 40}]}):
            with self.subTest(wrong=wrong), self.assertRaises(BudgetError):
                run._identity(wrong, TREE, HASH)
        run._identity({**joined, "shares": shares}, TREE, HASH)

    def test_joined_count(self):
        """Eight test seats pass the push check and nine do not."""
        joined = {**SUMMARY, "kit": run.JOINED_KIT}
        eight, nine = ([{"share": f"{k}/{n}", "verdict": "PASS", "candidate_tree": TREE} for k in range(1, n + 1)] for n in (8, 9))
        run._identity({**joined, "shares": eight}, TREE, HASH)
        with self.assertRaisesRegex(BudgetError, "four to eight shares"):
            run._identity({**joined, "shares": nine}, TREE, HASH)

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
