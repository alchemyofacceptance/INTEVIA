"""Exercise TAR-8 admission arithmetic using in-memory fixtures only."""
import hashlib
import json
import unittest

from verification.ci_budget import BudgetError, _ratio, calculate
from verification.ci_budget_decision import decide_ci

A = "test_alpha.Case.test_a"
B = "test_alpha.Case.test_b"
C = "test_beta.Case.test_c"


def _policy():
    return dict(schema="tar8.policy/1", basis="legacy_weight", rulings=["FH", "FI", "FJ"],
                reference_set={"ruling": "FQ", "classes": [
                    "test_alpha.Case", "test_beta.Case", "test_gamma.Case"]},
                hard_ms=950000, target_ms=810000,
                max_parts=12, new_test_rule="same_run_ratio", unmeasured_ms=45000)


def _seed(ms):
    return dict(schema="tar8.timings/1", basis="legacy_weight",
                source_commit="a" * 40, source_run=7, attempt=1, parts=1,
                tests={A: dict(part=1, charge_ms=ms)})


def _price(ms, ids=(A,), times=None):
    return calculate(json.dumps(_policy()), json.dumps(_seed(ms)), ids,
                     {"test_alpha": 1}, 1, measured_us=times)


def _many(parts, price):
    ids = ["test_m%d.Case.test_one" % k for k in range(1, parts + 1)]
    mapping = {name.split(".")[0]: k for k, name in enumerate(ids, 1)}
    policy = dict(_policy(), unmeasured_ms=price)
    return calculate(json.dumps(policy), json.dumps(_seed(1)), ids, mapping, parts)


class BudgetChecks(unittest.TestCase):
    def test_target_equal(self):
        """An exact target needs no redistribution."""
        self.assertFalse(_price(810000)["needs_resplit"], "Equality must fit the target")

    def test_target_plus_one(self):
        """The first millisecond over target calls for re-splitting only."""
        result = _price(810001)
        self.assertEqual((result["target_exceeded"], result["hard_exceeded"]),
                         ([1], []), "Target pressure must stay distinct from a hard breach")

    def test_hard_equal(self):
        """An exact hard limit is still within that limit."""
        self.assertEqual(_price(950000)["hard_exceeded"], [], "Equality is allowed")

    def test_hard_plus_one(self):
        """A hard breach names the part from its summed charges."""
        result = _price(905001, [A, B])
        self.assertEqual(result["hard_exceeded"], [1], "The sum is one millisecond over")

    def test_capacity_equal(self):
        """Twelve full target parts exactly fill the suite allowance."""
        result = _many(12, 810000)
        self.assertEqual((result["suite_ms"], result["capacity_exceeded"]),
                         (9720000, False), "The suite boundary must be inclusive")

    def test_capacity_excess(self):
        """Spare hard margin cannot extend the suite allowance."""
        self.assertTrue(_many(12, 810001)["capacity_exceeded"], "Excess must be visible")

    def test_thirteen(self):
        """A thirteenth part is refused before charging."""
        with self.assertRaisesRegex(BudgetError, "Candidate exceeds"):
            _many(13, 1)

    def test_policy_change(self):
        """A lower approved target takes effect from the policy."""
        policy = dict(_policy(), target_ms=50)
        result = calculate(json.dumps(policy), json.dumps(_seed(51)), [A], {"test_alpha": 1}, 1)
        self.assertTrue(result["needs_resplit"], "The target must come from policy")

    def test_new_retained(self):
        """An unmeasured kept addition costs the fallback even in a known module."""
        self.assertEqual(_price(5, [A, B])["totals_ms"][1], 45005, "Missing new charge")

    def test_rename(self):
        """A same-count rename cannot inherit the removed method's price."""
        result = _price(5, [B])
        self.assertEqual(result["removed_ids"], [A], "The old method must leave")
        self.assertEqual(result["charges"][B]["charge_ms"], 45000,
                         "The renamed method is new")

    def test_ratio(self):
        """All shared controls contribute to one ratio of sums."""
        data = _seed(1000)
        data["tests"][C] = dict(part=1, charge_ms=5000)
        result = calculate(json.dumps(_policy()), json.dumps(data), [A, B, C],
                           {"test_alpha": 1, "test_beta": 1}, 1,
                           measured_us={A: 1000000, C: 2000000, B: 500000})
        self.assertEqual(result["charges"][B]["charge_ms"], 1000,
                         "Use the same run's combined reference weight")

    def test_round_up(self):
        """A fractional converted millisecond rounds upwards once."""
        result = _price(10, [A, B], {A: 3, B: 2})
        self.assertEqual(result["charges"][B]["charge_ms"], 7, "Never round down")

    def test_known_price(self):
        """Local timings cannot discount an existing charge."""
        self.assertEqual(_price(12, [A], {A: 1})["totals_ms"][1], 12,
                         "The inventory price must stand")

    def test_no_control(self):
        """An uncalibrated measurement is not an absent measurement."""
        with self.assertRaisesRegex(BudgetError, "timed reference"):
            _ratio(_seed(5)["tests"], {B: 20}, {B})

    def test_bad_observation(self):
        """Invalid measurements cannot turn into fallback prices."""
        for value in (0, -1, True, 1.5, None):
            with self.subTest(value=value), self.assertRaisesRegex(BudgetError, "positive integer"):
                _price(10, [A, B], {A: 3, B: value})

    def test_assignment_missing(self):
        """An unplaced module cannot enter by hash fallback."""
        with self.assertRaisesRegex(BudgetError, "assignment"):
            calculate(json.dumps(_policy()), json.dumps(_seed(1)), [A], {}, 1)

    def test_wrong_part(self):
        """An assignment outside the candidate denominator is refused."""
        with self.assertRaisesRegex(BudgetError, "Part out of range"):
            calculate(json.dumps(_policy()), json.dumps(_seed(1)), [A], {"test_alpha": 3}, 2)

    def test_reassignment(self):
        """A moved module carries its method prices into the new split."""
        result = calculate(json.dumps(_policy()), json.dumps(_seed(17)), [A, C],
                           {"test_alpha": 2, "test_beta": 1}, 2)
        self.assertEqual(result["totals_ms"], {1: 45000, 2: 17}, "Use current placement")

    def test_source_denominator(self):
        """Every historical part must have timing evidence."""
        data = dict(_seed(1), parts=2)
        with self.assertRaisesRegex(BudgetError, "Missing source part"):
            calculate(json.dumps(_policy()), json.dumps(data), [A], {"test_alpha": 1}, 1)

    def test_source_identity(self):
        """The inventory must name its exact source commit."""
        data = dict(_seed(1), source_commit="")
        with self.assertRaisesRegex(BudgetError, "source commit"):
            calculate(json.dumps(_policy()), json.dumps(data), [A], {"test_alpha": 1}, 1)

    def test_duplicate_key(self):
        """A repeated JSON key cannot overwrite a charge."""
        raw = json.dumps(_seed(1)).replace('"charge_ms": 1', '"charge_ms": 7, "charge_ms": 1')
        with self.assertRaisesRegex(BudgetError, "Duplicate JSON key"):
            calculate(json.dumps(_policy()), raw, [A], {"test_alpha": 1}, 1)

    def test_bad_charge(self):
        """Only positive whole milliseconds can enter the inventory."""
        for value in (True, 0, -1, 1.25, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaisesRegex(BudgetError, "positive integer"):
                _price(value)

    def test_duplicate_method(self):
        """A repeated method is refused instead of silently counted once."""
        with self.assertRaisesRegex(BudgetError, "Duplicate kept"):
            _price(1, [A, A])

    def test_wrong_basis(self):
        """Elapsed data cannot be mixed into the legacy inventory."""
        policy = dict(_policy(), basis="elapsed")
        with self.assertRaisesRegex(BudgetError, "weight basis"):
            calculate(json.dumps(policy), json.dumps(_seed(1)), [A], {"test_alpha": 1}, 1)

    def test_timing_basis(self):
        """Matching policy and inventory cannot legitimise an unknown timing basis."""
        policy = dict(_policy(), basis="elapsed")
        data = dict(_seed(1), basis="elapsed")
        with self.assertRaisesRegex(BudgetError, "Unknown timing schema or weight basis"):
            calculate(json.dumps(policy), json.dumps(data), [A], {"test_alpha": 1}, 1)

    def test_largest(self):
        """Tied contributors sort by ID independently of input order."""
        self.assertEqual(_price(45000, [B, A])["largest_ids"][1], [A, B],
                         "The largest IDs must have a stable order")


_BASE = "b" * 40
_POLICY = "verification/ci_budget_policy.json"
_TIMINGS = "verification/ci_timings.json"


def _reader(seed, policy=None):
    files = {_POLICY: json.dumps(_policy() if policy is None else policy).encode(),
             _TIMINGS: json.dumps(seed).encode()}

    def read(base, path):
        return _BASE, path, files[path]

    return read


def _ci(prices, extra=()):
    names = [f"test_m{k}.Case.test_one" for k in range(1, len(prices) + 1)]
    seed = dict(_seed(1), parts=len(prices), tests={
        name: dict(part=k, charge_ms=price)
        for k, (name, price) in enumerate(zip(names, prices), 1)
    })
    placements = {name.split(".")[0]: k for k, name in enumerate(names, 1)}
    return decide_ci(_BASE, _reader(seed), names + list(extra), placements, len(prices))


class CIDecisionChecks(unittest.TestCase):
    def test_ci_target(self):
        """Only a priced target excess warns and that warning alone cannot fail CI."""
        for price, warning in ((810000, []), (810001, [1])):
            with self.subTest(price=price):
                result = _ci([price])
                self.assertEqual((result["priced"]["target_exceeded"], result["verdict"]),
                                 (warning, "PASS"), "The target is advisory in CI")

    def test_ci_hard(self):
        """One priced part over hard fails CI independently of spare capacity."""
        for price, flags, verdict in ((950000, [], "PASS"), (950001, [1], "FAIL")):
            with self.subTest(price=price):
                result = _ci([price, 1])
                self.assertEqual((result["priced"]["hard_exceeded"], result["verdict"]),
                                 (flags, verdict), "Hard equality fits but one further millisecond fails")

    def test_ci_capacity(self):
        """The priced suite has an inclusive capacity even with no part above hard."""
        for excess in (0, 1):
            with self.subTest(excess=excess):
                result = _ci([810000] * 11 + [810000 + excess])
                priced = result["priced"]
                self.assertEqual((priced["suite_ms"], priced["hard_exceeded"], priced["capacity_exceeded"],
                                  result["verdict"]), (9720000 + excess, [], bool(excess), "FAIL" if excess else "PASS"),
                                 "The suite must decide the one-millisecond excess independently")

    def test_ci_projection(self):
        """Fallback alone can breach all three projected limits without a CI failure."""
        extra = [f"test_m1.Case.test_new{k}" for k in range(4)]
        result = _ci([810000] * 12, extra)
        billed, estimate, gap = result["priced"], result["projected"], result["fallback"]
        self.assertEqual((billed["suite_ms"], billed["target_exceeded"], billed["hard_exceeded"],
                          billed["capacity_exceeded"], result["verdict"]), (9720000, [], [], False, "PASS"),
                         "Fallback may not change priced flags or the verdict")
        self.assertEqual((estimate["target_exceeded"], estimate["hard_exceeded"], estimate["capacity_exceeded"],
                          estimate["suite_ms"]), ([1], [1], True, 9900000), "Report every projected breach")
        self.assertEqual((gap["ids_by_part"][1], gap["count_by_part"][1], gap["totals_ms"][1],
                          gap["count"], gap["suite_ms"]), (extra, 4, 180000, 4, 180000),
                         "Account for every unmeasured method exactly once")

    def test_ci_origin(self):
        """A genuine 45,000 price can cause a hard failure even beside an equal fallback."""
        seed = _seed(905001)
        seed["tests"][B] = dict(part=1, charge_ms=45000)
        new = "test_alpha.Case.test_new"
        result = decide_ci(_BASE, _reader(seed), [A, B, new], {"test_alpha": 1}, 1)
        self.assertEqual((result["priced"]["suite_ms"], result["fallback"]["ids_by_part"],
                          result["projected"]["suite_ms"], result["verdict"]),
                         (950001, {1: [new]}, 995001, "FAIL"), "Origin must decide which 45,000 counts")

    def test_ci_replacement(self):
        """Rename and deletion leave the old prices behind and keep an all-fallback part."""
        seed = _seed(950001)
        seed["tests"][C] = dict(part=1, charge_ms=1)
        result = decide_ci(_BASE, _reader(seed), [B], {"test_alpha": 1}, 1)
        self.assertEqual((result["projected"]["removed_ids"], result["priced"]["totals_ms"],
                          result["priced"]["largest_ids"], result["fallback"]["ids_by_part"],
                          result["projected"]["totals_ms"], result["parts"], result["verdict"]),
                         ([A, C], {1: 0}, {1: []}, {1: [B]}, {1: 45000}, 1, "PASS"),
                         "Preserve the part, drop both old IDs and report the replacement")

    def test_ci_base(self):
        """Both blobs must resolve at the exact event base."""
        read = _reader(_seed(52), dict(_policy(), target_ms=50, hard_ms=51))
        result = decide_ci(_BASE, read, [A], {"test_alpha": 1}, 1)
        self.assertEqual((result["base"], result["policy_sha256"], result["timings_sha256"], result["verdict"]),
                         (_BASE, hashlib.sha256(read(_BASE, _POLICY)[2]).hexdigest(),
                          hashlib.sha256(read(_BASE, _TIMINGS)[2]).hexdigest(), "FAIL"),
                         "Use the identified base prices and limits, even for a different historical source")
        for wrong in (_POLICY, _TIMINGS):
            for field in (0, 1):
                def mixed(base, path):
                    record = list(read(base, path))
                    if path == wrong:
                        record[field] = "c" * 40 if field == 0 else "other"
                    return tuple(record)

                with self.subTest(wrong=wrong, field=field), self.assertRaisesRegex(BudgetError, "Wrong budget base"):
                    decide_ci(_BASE, mixed, [A], {"test_alpha": 1}, 1)
        for invalid in ("0" * 40, "b" * 39):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(BudgetError, "Invalid budget base"):
                decide_ci(invalid, read, [A], {"test_alpha": 1}, 1)

    def test_ci_evidence(self):
        """Malformed or absent evidence may never convert a suite to fallback."""
        for path in (_POLICY, _TIMINGS):
            for bad, reason in (("absent", "Cannot read"), (b"{", "Unreadable"),
                                ("record", "Malformed base"), (b"", "Expected raw")):
                def broken(base, name):
                    if name != path:
                        return _reader(_seed(1))(base, name)
                    if bad == "absent":
                        raise FileNotFoundError(name)
                    return None if bad == "record" else (base, name, bad)

                with self.subTest(path=path, reason=reason), self.assertRaisesRegex(BudgetError, reason):
                    decide_ci(_BASE, broken, [A], {"test_alpha": 1}, 1)

    def test_ci_roster(self):
        """The digest binds raw spellings and discovery order just as each part records them."""
        raw = ["tests." + B, A]
        result = decide_ci(_BASE, _reader(_seed(1)), raw, {"test_alpha": 1}, 1)
        digest = hashlib.sha256(("tests." + B + "\n" + A).encode()).hexdigest()
        self.assertEqual(result["roster"], {"kept_count": 2, "kept_digest": digest},
                         "Sorting, stripping prefixes or adding a final newline changes the part record")

    def test_ci_removed_weight(self):
        """Report lost weight at the old placement even after a rename and consolidation."""
        seed = dict(_seed(950001), parts=2)
        seed["tests"][C] = dict(part=2, charge_ms=17)
        result = decide_ci(_BASE, _reader(seed), [B], {"test_alpha": 1}, 1)
        self.assertEqual((result["removed_ms_by_base_part"], result["verdict"]), ({1: 950001, 2: 17}, "PASS"),
                         "Do not charge the old prices or move them to the new split")
