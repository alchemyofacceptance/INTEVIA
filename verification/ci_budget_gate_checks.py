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


class LocalImportChecks(unittest.TestCase):
    def setUp(self):
        temp = gate.tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = gate.Path(temp.name).resolve()
        (root / "tests").mkdir()
        self.path = root / "tests/test_alpha.py"
        self.path.write_bytes(b"same\n")
        self.identity = {"base": "a" * 40, "commit": "b" * 40}
        self.marker = "unittest.loader._FailedTest.test_alpha"
        self.ids = ["test_alpha.Case.test_a", "test_alpha.Case.test_b"]
        self.other = "test_alpha_code.Case.test_c"
        self.scope = dict(parts=2, assign={"test_alpha": 2, "test_alpha_code": 1},
                          assign_retained={}, excluded={}, retained=[])
        self.seed = _seed(17)
        self.seed["tests"][self.ids[1]] = dict(part=1, charge_ms=23)
        self.seed["tests"][self.other] = dict(part=1, charge_ms=29)
        self.candidate = b"same\n"
        self.raw = [self.other, self.marker]
        self.facts = dict(modules_without_tests=["test_alpha"], alias_name_overflow=[])
        self.record = dict(ids=self.raw, failed_loads=[self.marker], facts=self.facts,
                           digest=gate.selector.digest(self.raw), ci_scope=None)
        self.proof = {}
        self.log = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(gate, "ROOT", root))
        stack.enter_context(patch.object(gate.selector, "load_scope", return_value=self.scope))
        stack.enter_context(contextlib.redirect_stdout(self.log))
        self.blobs = stack.enter_context(patch.object(issuer, "_committed_blob", side_effect=self.blob))

    def blob(self, revision, path):
        if path == "verification/ci_timings.json":
            self.assertEqual(revision, self.identity["base"])
            return json.dumps(self.seed).encode()
        if path != "tests/test_alpha.py":
            raise issuer.Refusal(path + " missing, renamed or not a regular file")
        return b"same\n" if revision == self.identity["base"] else self.candidate

    def collect(self):
        return gate._local_collection(self.record, self.identity, self.proof)

    def test_local_only(self):
        """Neither direct probes nor hosted admissions may recover imports."""
        self.assertFalse(gate._local_push(None, {}))
        self.assertFalse(gate._local_push(self.identity, {"GITHUB_ACTIONS": "true"}))
        self.assertTrue(gate._local_push(self.identity, {}))

    def test_local_ids(self):
        """Each exact module contributes every ID once and prints one attributable notice."""
        raw, kept = self.collect()
        self.assertEqual(raw, [self.other, *self.ids])
        self.assertEqual(raw, kept)
        self.assertEqual(self.log.getvalue().splitlines(), [
            "Local discovery: test_alpha unloadable here, unchanged from base " + "a" * 40 + ", 2 IDs"])
        self.assertEqual(self.proof["modules"], ["test_alpha"])

    def test_pair(self):
        """Two failed modules with a shared prefix retain distinct inventories."""
        (self.path.parent / "test_alpha_code.py").write_bytes(b"same\n")
        markers = [self.marker, self.marker + "_code"]
        self.record.update(ids=markers, failed_loads=markers, digest=gate.selector.digest(markers))
        self.facts["modules_without_tests"].append("test_alpha_code")
        self.blobs.side_effect = lambda rev, path: self.blob(rev, path) if path.endswith(".json") else b"same\n"
        self.assertEqual(self.collect()[1], [*self.ids, self.other])
        self.assertEqual(self.proof["modules"], ["test_alpha", "test_alpha_code"])
        self.assertEqual(len(self.log.getvalue().splitlines()), 2)

    def test_changed_import(self):
        """A changed candidate blob fails even when working bytes match the base."""
        self.candidate = b"changed\n"
        with self.assertRaisesRegex(BudgetError, "test_alpha changed from base"):
            self.collect()

    def test_local_bytes(self):
        """Local line-ending conversion cannot count as byte identity."""
        self.path.write_bytes(b"same\r\n")
        with self.assertRaisesRegex(BudgetError, "working file differs"):
            self.collect()

    def test_new_path(self):
        """An absent original path cannot use an equal blob elsewhere."""
        self.blobs.side_effect = issuer.Refusal("tests/test_alpha.py missing, renamed or not a regular file")
        with self.assertRaisesRegex(BudgetError, "Failed test imports: test_alpha: .*missing, renamed"):
            self.collect()

    def test_no_rows(self):
        """A similarly named neighbour cannot stand in for an unpriced module."""
        for name in self.ids:
            del self.seed["tests"][name]
        with self.assertRaisesRegex(BudgetError, "test_alpha unloadable and not in the base inventory"):
            self.collect()

    def test_empty_inventory(self):
        """An empty price list must name the module and the missing inventory cause."""
        self.seed["tests"] = {}
        with self.assertRaisesRegex(BudgetError, "test_alpha unloadable and not in the base inventory"):
            self.collect()

    def test_bad_markers(self):
        """Only unique, complete top-level loader failures can be replaced."""
        for suffix in ("", ".Case", "/other"):
            marker = self.marker + suffix
            with self.subTest(marker=marker), self.assertRaisesRegex(BudgetError, "Failed test imports"):
                gate._restore(dict(ids=[marker, marker], failed_loads=[marker, marker]), self.identity, {})
        with self.assertRaisesRegex(BudgetError, "partially loaded"):
            gate._restore(dict(ids=[self.marker, self.ids[0]], failed_loads=[self.marker]), self.identity, {})
        with self.assertRaisesRegex(BudgetError, "inconsistent discovery"):
            gate._restore(dict(ids=[self.marker], failed_loads=[]), self.identity, {})

    def test_other_guards(self):
        """An unrelated missing module or alias overflow still vetoes discovery."""
        for key, cause in (("modules_without_tests", "G2"), ("alias_name_overflow", "G4")):
            with self.subTest(key=key), patch.dict(self.facts, {key: ["test_missing"]}):
                with self.assertRaisesRegex(BudgetError, cause):
                    self.collect()

    def test_recheck_files(self):
        """A missing module omitted from the first facts must still stop recovery."""
        (self.path.parent / "test_unseen.py").write_bytes(b"")
        with self.assertRaisesRegex(BudgetError, "G2"):
            self.collect()

    def test_retention(self):
        """A recovered excluded module still supplies only its retained methods."""
        del self.scope["assign"]["test_alpha"]
        self.scope.update(excluded={"test_alpha": "A"}, retained=self.ids[:1], assign_retained={"test_alpha": 2})
        raw, kept = self.collect()
        self.assertEqual(kept, [self.other, self.ids[0]])
        self.assertEqual(gate.roster(raw, kept, self.scope)[0], kept)

    def test_price_binding(self):
        """The issuer verifies the base charges, candidate placement and independent checkout pin."""
        raw, kept = self.collect()
        ids, placement, parts = gate.roster(raw, kept, self.scope)
        source = _seed(1)
        source["tests"][self.other] = dict(part=1, charge_ms=37)
        checkout = json.dumps(source).encode()
        inventory = gate._prices(checkout, self.identity, self.proof)
        self.assertEqual(json.loads(inventory)["tests"][self.ids[1]], dict(part=1, charge_ms=23))
        policy, scope = json.dumps(_policy()).encode(), json.dumps(self.scope).encode()
        result = calculate(policy, inventory, ids, placement, parts)
        self.assertEqual(result["totals_ms"], {1: 37, 2: 40})
        data = gate._admission(self.identity, result, policy, inventory, scope, kept, parts, [], [], 0, None, 1,
                               restored=self.proof, checkout=checkout)
        self.assertEqual(data.get("restored"), self.proof)
        self.assertEqual(data["files"]["inventory"], issuer.sha(checkout))
        inputs = dict(policy=policy, inventory=checkout, scope=scope,
                      kit=gate.Path(issuer.__file__).read_bytes(), gate=gate.Path(gate.__file__).read_bytes())
        saved = json.loads(json.dumps(data))
        try:
            issuer._check(saved, self.identity, inputs, None)
        except issuer.Refusal as exc:
            self.fail(str(exc))
        saved["restored"]["inventory_sha256"] = "0" * 64
        with self.assertRaisesRegex(issuer.Refusal, "restored inventory digest mismatch"):
            issuer._check(saved, self.identity, inputs, None)

    def test_notice_forwarded(self):
        """An accepted discovery line reaches the person running the issued script."""
        line = "Local discovery: test_alpha unloadable here, unchanged from base " + "a" * 40 + ", 2 IDs"
        issuer._report(gate.subprocess.CompletedProcess([], 0, (line + "\nTAR8_BUDGET_PASS\n").encode(), b""))
        self.assertEqual(self.log.getvalue().splitlines(), [line])

    def test_discovery_boundary(self):
        """Only the push recovers a loader marker before applying the retained list."""
        def child(command, env, deadline):
            report = dict(self.record, run_nonce=env["VERIFICATION_RUN_NONCE"], mode="discover",
                          args=[command[-1]], count=len(self.raw))
            gate.Path(command[-2]).write_text(json.dumps(report), encoding="ascii")
            scopes.append(env.get(gate.selector.SCOPE_ENV))
            return gate.subprocess.CompletedProcess(command, 0, b"", b"")
        scopes = []
        with (patch.object(gate, "_collect", side_effect=child),
              patch.dict(gate.os.environ, {gate.selector.SCOPE_ENV: "1"})):
            gate.os.environ.pop("GITHUB_ACTIONS", None)
            with self.assertRaisesRegex(BudgetError, "Failed test imports"):
                gate.discover()
            try:
                raw, kept = gate.discover(identity=self.identity, restored=self.proof)
            except BudgetError as exc:
                self.fail(str(exc))
            self.assertEqual((raw, kept), ([self.other, *self.ids], [self.other, *self.ids]))
            gate.os.environ["GITHUB_ACTIONS"] = "true"
            with self.assertRaisesRegex(BudgetError, "Failed test imports"):
                gate.discover(identity=self.identity, restored={})
        self.assertEqual(scopes, ["1", None, "1"])


class BlobChecks(unittest.TestCase):
    def test_tree_entry(self):
        """Blob reads require a regular file with the exact requested path at a pinned commit."""
        oid, rev, path = "c" * 40, "a" * 40, "tests/test_a.py"
        def result(data):
            return issuer.subprocess.CompletedProcess([], 0, data, b"")
        for mode, name in (("120000", path), ("100644", "tests/test_b.py"), ("100644", path)):
            row = f"{mode} blob {oid}\t{name}\0".encode()
            with self.subTest(mode=mode, name=name), patch.object(issuer.subprocess, "run",
                    side_effect=[result(row), result(b"source\r\n")]) as call:
                if mode == "100644" and name == path:
                    self.assertEqual(issuer._committed_blob(rev, path), b"source\r\n")
                    self.assertEqual(call.call_args_list[0].args[0],
                                     ["git", "--no-replace-objects", "ls-tree", "-z", rev, "--", path])
                    self.assertEqual(call.call_args.args[0][-3:], ["cat-file", "blob", oid])
                else:
                    with self.assertRaisesRegex(issuer.Refusal, "not a regular file"):
                        issuer._committed_blob(rev, path)
