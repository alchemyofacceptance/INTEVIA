"""Exercise v1.7 without a real checkout, child process, network or push."""
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("kit", Path(__file__).with_name("commit_push_unit.py"))
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)
BASE = ["kit", "--unit", "u", "--unit-sha256", "a", "--message", "m", "--carrier", "c"]
PAIR = ["--timings-out", "t", "--timings-sha256", "a", "--box-summary", "s", "--summary-sha256", "b"]


class ArgumentChecks(unittest.TestCase):
    def test_push_only_pair(self):
        """Partial evidence and evidence outside push stop before unit access."""
        for extra in (PAIR[:-2], PAIR + ["--check-only"], PAIR + ["--commit-only"]):
            with self.subTest(extra=extra):
                with (patch.object(sys, "argv", BASE + extra),
                      patch.object(sys, "stderr", io.StringIO()) as error,
                      patch.object(kit, "load_unit", side_effect=kit.Refusal("unexpected unit access")),
                      self.assertRaises(SystemExit) as stop):
                    kit.main()
                self.assertEqual(stop.exception.code, 2, "Parser refusal required")
                self.assertIn("supply both box files", error.getvalue(), "Wrong parser refusal")

    def test_refusal_channel(self):
        """Only the error stream can supply a budget refusal."""
        failed = kit.subprocess.CompletedProcess([], 1, b"Budget refusal: decoy\n", b"Budget refusal: reason\n")
        with (patch.object(sys, "stderr", io.StringIO()) as err, patch.object(sys, "stdout", io.StringIO()) as out,
              self.assertRaisesRegex(kit.Refusal, "candidate budget failed")):
            kit._report(failed)
        self.assertEqual(err.getvalue(), "Budget refusal: reason\n", "Keep the error-stream reason")
        self.assertNotIn("Budget refusal:", out.getvalue(), "Ignore a standard-output imitation")

    def test_verified_tree(self):
        """Forward the kit's verified tree before the complete evidence pair."""
        evidence = ["times", "a" * 64, "summary", "b" * 64]
        with patch.object(kit, "TREE", "c" * 40):
            command = kit._command({"tree": "d" * 40}, evidence)
        self.assertEqual(command[-5:], ["c" * 40, *evidence], "Evidence must not supply its own candidate tree")

    def test_outer_timeout(self):
        """A blocked gate refuses once and never becomes an unmeasured admission."""
        fault = kit.subprocess.TimeoutExpired("gate", 180)
        with (patch.object(kit.time, "monotonic", return_value=100),
              patch.object(kit, "run_child", side_effect=fault) as child,
              self.assertRaisesRegex(kit.Refusal, "gate deadline")):
            kit.check_budget({}, [])
        sent = json.loads(child.call_args.args[0][-1])
        self.assertEqual((child.call_count, child.call_args.args[1]), (1, 280), "Pass one fixed outer deadline")
        self.assertEqual(sent.get("remaining_seconds"), 180, "Send a duration, not the parent clock reading")

    def test_checkout_copy(self):
        """A second kit with different bytes cannot participate in admission."""
        with self.assertRaisesRegex(kit.Refusal, "kits differ"):
            kit._same_kit(b"issued", b"other")

    def test_unexpected_failure(self):
        """Unexpected errors retain a filtered cause and both status lines."""
        with (patch.object(sys, "argv", BASE), patch.object(kit, "load_unit", side_effect=RuntimeError("broken read")),
              patch.object(sys, "stderr", io.StringIO()) as err, patch.object(sys, "stdout", io.StringIO()) as out):
            self.assertEqual(kit.main(), 1, "Unexpected errors must refuse")
        self.assertIn("RuntimeError: broken read", err.getvalue(), "Retain the cause")
        self.assertEqual(out.getvalue().splitlines()[-2:], ["RESULT FAIL", "EXIT_CODE=1"], "Keep the protocol")

    def test_job_limit(self):
        """Set kill-on-close before assigning the blocked child."""
        import ctypes

        api = Mock()
        api.CreateJobObjectW.return_value = 9
        observed = []

        def configure(handle, kind, pointer, size):
            observed.append((handle, kind, pointer._obj.basic.flags))
            return True

        api.SetInformationJobObject.side_effect = configure
        with patch.object(ctypes, "WinDLL", create=True, return_value=api):
            kit._windows_job(Mock(_handle=11))()
        self.assertEqual(observed, [(9, 9, 0x2000)], "Set the extended kill-on-close limit")
        self.assertLess([call[0] for call in api.method_calls].index("SetInformationJobObject"),
                        [call[0] for call in api.method_calls].index("AssignProcessToJobObject"),
                        "Contain the child before release")

    def test_timeout_cleanup(self):
        """The owned tree is stopped and the immediate child reaped on expiry."""
        proc = Mock()
        proc.wait.side_effect = [kit.subprocess.TimeoutExpired("child", 1), 1]
        proc.poll.return_value = None
        stop = Mock()
        with (patch.object(kit.subprocess, "Popen", return_value=proc),
              patch.object(kit, "_windows_job", return_value=stop),
              patch.object(kit.os, "killpg", create=True) as killpg,
              self.assertRaises(kit.subprocess.TimeoutExpired)):
            kit.run_child(["python", "-I", "-B", "-c", "pass"], kit.time.monotonic() + 10)
        self.assertEqual((stop.call_count + killpg.call_count, proc.kill.call_count, proc.wait.call_count),
                         (1, 1, 2), "Stop the tree and finish the second wait")


class RecordChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.record = Path(folder.name) / "record.json"
        self.commit = "d" * 40
        self.inputs = dict(policy=kit._bytes(dict(target_ms=810000, hard_ms=950000, max_parts=12, unmeasured_ms=45000,
                                                  reference_set={"classes": ["test_a.C"]})),
                           scope=b'{"parts":1}', inventory=b'{"tests":{},"source_run":7,"parts":1}', gate=b"gate")
        self.enterContext(patch.multiple(kit, UNIT_ID="U", BRANCH="ops/unit", BASE="a" * 40, TREE="b" * 40))
        self.enterContext(patch.object(kit, "_bound"))
        self.enterContext(patch.object(kit, "_inputs", return_value=self.inputs))

    def decision(self, identity, evidence):
        return dict(schema="tar8.push/1", result="PASS", identity=identity,
                    files={name: kit.sha(raw) for name, raw in self.inputs.items()},
                    removed_ids=[], removed_ms_by_base_part={"1": 0}, measured_ms={}, discovery_seconds=1.5,
                    source={"source_run": 7, "parts": 1}, evidence=None, references=[], raised_zeros=0, overlap=None,
                    roster={"kept_count": 1, "kept_digest": "e" * 64}, fallback_ids=["test_a.C.test_new"],
                    parts=1, totals_ms={"1": 45000}, suite_ms=45000, capacity_ms=9720000,
                    target_exceeded=[], hard_exceeded=[], capacity_exceeded=False)

    def test_numeric_refusal(self):
        """Keep only numeric budget evidence from a rejected child decision."""
        def failed(command, deadline):
            output = Path(json.loads(command[-1])["output"])
            output.write_text(json.dumps({"totals_ms": {"1": 950001}, "target_exceeded": [1],
                                          "capacity_exceeded": False, "message": "private detail"}))
            return kit.subprocess.CompletedProcess([], 1, b"", b"over hard")

        with (patch.object(kit, "run_child", side_effect=failed), patch.object(sys, "stderr", io.StringIO()),
              self.assertRaises(kit.Refusal)):
            kit._admit(self.record, self.commit, None, [])
        path, = self.record.parent.glob("*.refused.json")
        saved = json.loads(path.read_bytes())
        self.assertEqual(saved.get("numbers"), {"totals_ms": {"1": 950001}, "target_exceeded": [1],
                                                "capacity_exceeded": 0}, "Keep numeric flags and totals")
        self.assertNotIn("private detail", path.read_text(), "No raw child error text belongs in the record")

    def test_push_reason(self):
        """An unconfirmed push exposes the masked transport cause."""
        failed = kit.subprocess.CompletedProcess([], 1, b"remote rejected", b"token=example")
        with (patch.object(kit, "check_budget", side_effect=self.decision), patch.object(kit, "_remote", return_value=None),
              patch.object(kit.subprocess, "run", return_value=failed), patch.object(sys, "stderr", io.StringIO()) as log,
              self.assertRaisesRegex(kit.Refusal, "push not confirmed")):
            kit._finish(self.record, self.commit, {}, [])
        self.assertEqual(log.getvalue().splitlines(), ["remote rejected", "[sensitive diagnostic withheld]"],
                         "Show the cause while masking assignments")

    def test_retry(self):
        """An absent remote requires a new decision even with pending evidence."""
        with (patch.object(kit, "check_budget", side_effect=self.decision) as check,
              patch.object(kit, "_utc", side_effect=["2026-12-07T12:00:00Z", "2026-12-07T12:00:01Z"])):
            first = kit._admit(self.record, self.commit, None, [])
            second = kit._admit(self.record, self.commit, None, [])
        self.assertEqual(check.call_count, 2, "Recalculate before every new push")
        self.assertNotEqual(check.call_args_list[0].args[0]["attempt"], check.call_args_list[1].args[0]["attempt"],
                            "Each retry must have a distinct attempt identity")
        self.assertNotEqual(first, second, "Keep the two admission files separate")
        self.assertEqual(kit._side(self.record, "pending").read_text(), second, "Select only the latest attempt")

    def test_failed_retry(self):
        """A refused retry must retire any earlier live pointer before invoking the gate."""
        with patch.object(kit, "check_budget", side_effect=self.decision):
            kit._admit(self.record, self.commit, None, [])
        with patch.object(kit, "check_budget", side_effect=kit.Refusal("blocked")), self.assertRaises(kit.Refusal):
            kit._admit(self.record, self.commit, None, [])
        self.assertFalse(kit._side(self.record, "pending").exists(), "Never recover a stale PASS after refusal")

    def test_recovery(self):
        """Publish proof before push and recover a failed final write without pushing or pricing again."""
        observed = []

        def push(*args, **kwargs):
            observed.append(kit._side(self.record, "pending").read_text())
            return kit.subprocess.CompletedProcess([], 0)

        with (patch.object(kit, "check_budget", side_effect=self.decision) as check,
              patch.object(kit, "_remote", side_effect=[None, None, self.commit, self.commit, self.commit]),
              patch.object(kit.subprocess, "run", side_effect=push) as send):
            with patch.object(kit, "write_record", side_effect=OSError("interrupted")), self.assertRaises(OSError):
                kit._finish(self.record, self.commit, {}, [])
            kit._finish(self.record, self.commit, {}, [])
        self.assertEqual((send.call_count, check.call_count), (1, 1), "No second push or retrospective pricing")
        final = json.loads(self.record.read_bytes())
        self.assertEqual((final.get("tar8_admission_sha256"), final["remote_head"], final["parent"], final["tree"]),
                         (observed[0], self.commit, kit.BASE, kit.TREE), "Bind the proof without losing landing fields")

    def test_recovery_gap(self):
        """Remote success alone is insufficient, and neither wrong heads nor changed bytes qualify."""
        with self.assertRaisesRegex(kit.Refusal, "missing pre-push"):
            kit._admit(self.record, self.commit, self.commit, [])
        with patch.object(kit, "check_budget", side_effect=self.decision):
            digest = kit._admit(self.record, self.commit, None, [])
        with self.assertRaisesRegex(kit.Refusal, "exact remote"):
            kit._admit(self.record, self.commit, "e" * 40, [])
        with kit._side(self.record, digest + ".json").open("ab") as stream:
            stream.write(b" ")
        with self.assertRaisesRegex(kit.Refusal, "digest mismatch"):
            kit._admit(self.record, self.commit, self.commit, [])

    def test_price_causes(self):
        """Invalid prices and hard excess expose distinct causes."""
        identity = kit._identity(self.commit, "f" * 32)
        for value in (False, 0, -1, "1", 950001):
            data = self.decision(identity, [])
            data["totals_ms"] = {"1": value}
            with self.subTest(value=value), self.assertRaises(kit.Refusal) as error:
                kit._check(data, identity, self.inputs, None)
            reason = str(error.exception)
            self.assertEqual("invalid price" in reason, value != 950001)
            self.assertEqual("over hard limit" in reason, value == 950001)

    def test_target_round_trip(self):
        """Twenty fallback charges warn above target and still qualify at 900,000 ms."""
        identity = kit._identity(self.commit, "f" * 32)
        data = self.decision(identity, [])
        data.update(totals_ms={"1": 900000}, suite_ms=900000, target_exceeded=[1],
                    fallback_ids=[f"test_a.C.test_{i:02}" for i in range(20)])
        data["roster"]["kept_count"] = 20
        try:
            kit._check(data, identity, self.inputs, None)
        except kit.Refusal as exc:
            self.fail(str(exc))
        for invalid in ([], [True], [1, 1]):
            with self.assertRaisesRegex(kit.Refusal, "inconsistent target"):
                kit._check(dict(data, target_exceeded=invalid), identity, self.inputs, None)

    def test_suite_guard(self):
        """Every part can fit under hard while their sum exceeds capacity."""
        identity = kit._identity(self.commit, "f" * 32)
        self.inputs["scope"] = b'{"parts":12}'
        data = self.decision(identity, [])
        data.update(parts=12, totals_ms={str(i): 855000 for i in range(1, 13)}, suite_ms=10260000,
                    target_exceeded=list(range(1, 13)),
                    fallback_ids=[f"test_a.C.test_{i:03}" for i in range(228)])
        data["roster"]["kept_count"] = 228
        with self.assertRaisesRegex(kit.Refusal, "suite over capacity"):
            kit._check(data, identity, self.inputs, None)

    def test_warning_console(self):
        """A successful child must not swallow the warning."""
        result = kit.subprocess.CompletedProcess([], 0, b"WARNING target exceeded in parts [1]\nTAR8_BUDGET_PASS\n", b"")
        with patch.object(sys, "stdout", io.StringIO()) as log:
            kit._report(result)
        self.assertIn("WARNING target exceeded", log.getvalue())

    def test_inconsistent_admission(self):
        """A contradictory result cannot authorise a push or leave a pending PASS."""
        for change, reason in (({"result": "REFUSED"}, "refused"), ({"identity": {}}, "identity mismatch"),
                               ({"files": {}}, "file identity"), ({"target_exceeded": [1]}, "inconsistent"),
                               ({"totals_ms": {"1": 950001}, "suite_ms": 950001}, "part over"),
                               ({"evidence": {}}, "evidence mismatch")):
            with self.subTest(reason=reason):
                def altered(identity, evidence):
                    return self.decision(identity, evidence) | change

                with patch.object(kit, "check_budget", side_effect=altered), self.assertRaisesRegex(kit.Refusal, reason):
                    kit._admit(self.record, self.commit, None, [])
                self.assertFalse(kit._side(self.record, "pending").exists(), "A refusal is never pending admission")
        self.assertEqual(len(list(self.record.parent.glob("*.refused.json"))), 6, "Retain each failed attempt")


if __name__ == "__main__":
    unittest.main()
