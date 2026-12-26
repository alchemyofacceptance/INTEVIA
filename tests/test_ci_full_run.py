"""Database-free checks for the full run: its start, each path's record, and the one verdict (landing B)."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from verification import ci_full_run as full_run
from verification import ci_scope, parse_results

MAIN = ["%040x" % number for number in (5, 4, 3, 2, 1)]  # main's own history, newest first
ROOT = Path(__file__).resolve().parents[1]


class FullRunTests(SimpleTestCase):
    longMessage = False

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        names = ("test_ordinary.Example.test_ordinary", "test_two_sets.Example.test_runs_at_every_landing",
                 "test_two_sets.Example.test_waits_for_the_sweep", "test_walked_pages.Example.test_was_the_only_proof",
                 "test_walked_pages.Example.test_walked_by_hand")
        self.scope = {
            "version": 4, "rulings": [], "parts": 1, "timing_source": "Isolated example",
            "groups": {"A": "Walked journeys", "R": "Was the only proof", "S": "Second set"},
            "excluded": {"test_two_sets": "S", "test_walked_pages": "A"},
            "retained": [names[1]], "assign": {"test_ordinary": 1}, "assign_retained": {"test_two_sets": 1},
            "archived": {"R": [names[3]], "S": [names[2]]}, "open_groups": ["A"],
            "kept_before": [names[3]], "departures": {},
            "full": {"parts": 2, "assign": {"test_ordinary": 1, "test_two_sets": 2, "test_walked_pages": 1}},
        }
        self.collected = ["tests." + name for name in names]
        self.commit, self.tree = MAIN[1], "a" * 40

    def path_root(self, part, *, failing=None, untimed=None, chosen="full", results=None, files=None):
        """Write the three evidence files one path leaves behind, from the real selector."""
        env = {ci_scope.SCOPE_ENV: "1", ci_scope.PART_ENV: f"{part}/2"}
        if chosen:
            env[ci_scope.SET_ENV] = chosen
            env[ci_scope.PART_ENV] = f"{part}/2"
        else:
            env[ci_scope.PART_ENV] = "1/1"
        with patch.object(ci_scope, "load_scope", return_value=self.scope):
            ids, record = ci_scope.select(self.collected, env)
        self.made = getattr(self, "made", 0) + 1
        root = self.folder / f"root{self.made}"
        evidence = root / "evidence"
        evidence.mkdir(parents=True)
        (evidence / "S015_collection.json").write_text(json.dumps({"ids": ids, "ci_scope": record}), encoding="utf-8")
        tests = results or [{"id": name, "result": "FAIL" if name == failing else "ok",
                  "body_exception": "AssertionError: 1 != 2" if name == failing else ""} for name in ids]
        (evidence / "S015_results.json").write_text(json.dumps({"tests": tests}), encoding="utf-8")
        for name, text in (files or {}).items():
            (root / name).write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
        rows = [{"checkpoint": "CP-A", "test": ids[0]}]
        for position, name in enumerate(ids, 1):
            if name != untimed:
                gap = "not_applicable" if position == len(ids) else 0.001
                rows.append({"checkpoint": "TIMING", "test": name, "phases": {
                    "t_check": 0.1, "t_unittest": 1.0 * part, "t_post": 0.1, "t_flush": 0.05, "t_gap": gap}})
        (evidence / "S015_isolation.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8")
        return root

    def record_of(self, part, exit_status="0", gate="0", **evidence):
        if exit_status == "0":
            summary = {"identity": {"commit": self.commit}, "run_id": f"gh771p{part}",
                       "steps": [{"id": "S015", "outcome": "PASS"}]}
            evidence["files"] = {"evidence/summary.json": summary, **(evidence.get("files") or {})}
        root = self.path_root(part, **evidence)
        return full_run.part_record(root, self.commit, "77", "1", part, 2, exit_status, gate)

    def one_log(self, name, phase, error, *, status="ERROR", block="ERROR"):
        """A path's log, as Django's runner writes it, in which one test of path 2 ends as the arguments say."""
        method = name.rsplit(".", 1)[1]
        lines = [f"{method} ({name}) ... {word}" for word in status.split("+")]
        lines[-1:] = [lines[-1].replace(f"({name})", f"({name}) (case='two')")] if phase == "case" else lines[-1:]
        where = method if phase == "case" else phase
        head = f"{block}: {method} ({name})" + (" (case='two')" if phase == "case" else "")
        return "\n".join([
            f"{self.other_test.rsplit('.', 1)[1]} ({self.other_test}) ... ok", *lines, "", "=" * 70, head, "-" * 70,
            "Traceback (most recent call last):", f'  File "/x/test_two_sets.py", line 9, in {where}', "    step()",
            error, "", "Stdout:", "Traceback (most recent call last):", "Printed: by the test, not its error", "",
            "-" * 70, "Ran 2 tests in 1.000s", "", "FAILED (errors=1)", "EXIT_STATUS: 1", ""])

    def from_log(self, *args, exit_status="1", **kwargs):
        """The run in which path 2 left this log, read by the route's own parser."""
        text = self.one_log(*args, **kwargs)
        tests = parse_results.parse(text)["tests"]
        broken = self.record_of(2, exit_status, "1", results=tests, files={"evidence/S015_test_output.log": text})
        return self.combine([self.record_of(1), broken])[0]

    def with_steps(self, steps, exit_status, files=None, **summary):
        summary = {"steps": steps, "exit_status": int(exit_status),
                   "cleanup": {"outcome": "CLEAN", "names": []}} | summary
        broken = self.record_of(2, exit_status, "1", files={"evidence/summary.json": summary, **(files or {})})
        return self.combine([self.record_of(1), broken])[0]

    @property
    def other_test(self):
        return self.collected[1]

    def combine(self, records, **kwargs):
        kwargs.setdefault("github_commit", self.commit)
        return full_run.combine(records, self.commit, self.tree, "77", "1", self.scope, **kwargs)

    def refusal(self, *args):
        try:
            full_run.check_start(*args)
        except full_run.Refusal as refusal:
            return str(refusal)
        self.fail("Expected the start to be refused, observed acceptance.")

    def test_the_join_must_be_able_to_receive_the_commit_list(self):
        """A list of commits too long for the join job is refused at the start, before any path runs."""
        history = ["%040x" % n for n in range(2980, 0, -1)]
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
               "GITHUB_OUTPUT": str(self.folder / "output")}
        with patch.dict("os.environ", env), patch.object(full_run, "_git",
                side_effect=[" ".join(history), history[0], self.tree]):
            with self.assertRaisesRegex(full_run.Refusal, "commit list is too long"):
                full_run.start(history[0], history[-1], "14")

    def test_the_route_summary_must_match_the_path(self):
        """A path needs the route's summary with the expected commit and the exact run ID string for that path."""
        for commit, run in ((MAIN[0], "gh771p2"), (self.commit, "gh771p1"), (self.commit, "gh772p2")):
            with self.subTest(commit=commit, run=run):
                summary = {"steps": [{"id": "S015", "outcome": "PASS"}],
                           "identity": {"commit": commit}, "run_id": run}
                path = self.record_of(2, files={"evidence/summary.json": summary})
                self.assertEqual(self.combine([self.record_of(1), path])[0]["verdict"], "INCOMPLETE")
        root = self.path_root(2)
        self.assertFalse(full_run.part_record(root, self.commit, "77", "1", 2, 2, "0", "0")["passed"])

    def test_a_broken_results_file_cannot_hide_a_logged_failure(self):
        """With a results file cut short, a failure in the log is still RED and named, and a clean log is not a pass."""
        name = self.collected[2]
        path = self.record_of(2, "none", "none", files={
            "evidence/S015_results.json": '{"tests": [',
            "evidence/S015_test_output.log": self.one_log(name, "setUp", "ValueError: failed")})
        record = self.combine([self.record_of(1), path])[0]
        self.assertEqual(record["verdict"], "RED")
        self.assertIn(name, full_run.page(record))
        log = [f"{name.rsplit('.', 1)[1]} ({name}) ... ok" for name in self.collected[1:3]]
        log += ["", "-" * 70, "Ran 2 tests in 1.000s", "", "OK", "EXIT_STATUS: 0", ""]
        for text in ("OK", "\n".join(log)):
            with self.subTest(log=len(text)):
                clean = self.record_of(2, files={"evidence/S015_results.json": "{", "evidence/S015_test_output.log": text})
                self.assertEqual((clean["passed"], clean["not_ok"]), (False, []))

    def test_failed_import_survives_selection(self):
        """A test file that cannot load is RED and named, and is not taken for a name removed from the map."""
        import sys
        from unittest.mock import Mock
        from verification import route

        env = {ci_scope.SCOPE_ENV: "1", ci_scope.SET_ENV: "full", ci_scope.PART_ENV: "1/2"}
        for module in ("test_ordinary", "test_two_sets"):  # one that runs whole, and one whose tests are listed by name
            with self.subTest(module=module):
                output = self.folder / f"{module}.json"
                failed = f"unittest.loader._FailedTest.{module}"
                names = [failed] + [name for name in self.collected if ci_scope.module_of(name) != module]
                cases = [Mock(**{"id.return_value": name}) for name in names]
                with (patch.dict("os.environ", env), patch.object(sys, "path", list(sys.path)),
                      patch.object(sys, "argv", ["-c", "discover", str(output), "test_*.py"]),
                      patch("django.setup"), patch("django.db.connections", {}),
                      patch("django.test.runner.DiscoverRunner.build_suite", return_value=cases),
                      patch.object(ci_scope, "load_scope", return_value=self.scope)):
                    exec(route.COLLECT, {})
                collection = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(collection["failed_loads"], [failed])
                record = self.with_steps([{"id": "S015", "outcome": "INCOMPLETE", "collection": collection}], "2")
                self.assertEqual(record["verdict"], "RED")
                self.assertIn(failed, full_run.page(record))

    def test_the_page_distinguishes_the_target_from_evidence_of_execution(self):
        """The page says what was asked for and what is unknown, and claims no test that no path reported."""
        page = full_run.page(self.combine([], github_commit=MAIN[0])[0])
        self.assertIn(f"The requested commit was `{self.commit}`.", page)
        self.assertNotIn("Only `", page)
        self.assertIn("Tests in the full set: unknown", page)
        self.assertIn("Left out: unknown", page)
        red = self.combine([self.record_of(1), self.record_of(2, "1", "1")])[0]
        self.assertIn("Failures identified by name: 0 test(s) and 0 step(s).", full_run.page(red))

    def test_start_is_by_hand_on_main_for_one_commit_of_main(self):
        """A full run starts only by hand, on main, for a whole commit of main's own history."""
        hand, main = "workflow_dispatch", "refs/heads/main"
        self.assertIsNone(full_run.check_start(MAIN[1], hand, main, MAIN), "A typed main commit must be accepted.")
        self.assertEqual(full_run.check_start(MAIN[0], hand, main, MAIN, MAIN[3]), MAIN[0:3],
                         "The commits since the last green run are listed, newest first, the tested one included.")
        self.assertEqual(full_run.check_start(MAIN[2], hand, main, MAIN, MAIN[2]), [])
        other = "9" * 40
        cases = [
            ((MAIN[1], "push", main, MAIN), "A full run is started by hand only."),
            ((MAIN[1], "pull_request", main, MAIN), "A full run is started by hand only."),
            ((MAIN[1], hand, "refs/heads/unit-9", MAIN), "A full run is started on main, not on refs/heads/unit-9."),
            (("", hand, main, MAIN), "Type the whole main commit: 40 lowercase hexadecimal characters."),
            ((MAIN[1][:12], hand, main, MAIN), "Type the whole main commit: 40 lowercase hexadecimal characters."),
            (("main", hand, main, MAIN), "Type the whole main commit: 40 lowercase hexadecimal characters."),
            ((other, hand, main, MAIN),
             f"Commit {other} is not on main's own history. A full run tests main and nothing else."),
            ((MAIN[2], hand, main, MAIN, "abc"),
             "The last green commit must be 40 lowercase hexadecimal characters, or left empty."),
            ((MAIN[2], hand, main, MAIN, MAIN[0]),
             f"The last green commit {MAIN[0]} is not on main at or before {MAIN[2]}."),
        ]
        for args, expected in cases:
            with self.subTest(args=args[:3]):
                self.assertEqual(self.refusal(*args), expected)

    def test_a_path_records_what_it_ran_what_failed_and_what_each_test_weighed(self):
        """One path's record carries its tests, the full set it saw, each failure and every test's weight."""
        record = self.record_of(2, failing=self.collected[2], exit_status="1")
        self.assertEqual(record["ids"], self.collected[1:3])
        self.assertEqual((record["kept_ids"], record["left_out_count"]), (self.collected[:4], 1))
        self.assertEqual(record["not_ok"], [{"step": "S015", "id": self.collected[2], "result": "FAIL", "failed": True,
                                             "exception": "AssertionError: 1 != 2"}])
        names = [ci_scope.canonical(name) for name in self.collected[1:3]]
        self.assertEqual(record["measured_ms"], {names[0]: 2251, names[1]: 2250},
                         "The weight is the release route's own: every phase summed, the last test without a gap.")
        self.assertEqual((record["passed"], record["reasons"]),
                         (False, ["no readable summary of the route's steps (FileNotFoundError)"]),
                         "A failed route is never a passed path, and a summary it did not leave is named.")
        self.assertTrue(self.record_of(1)["passed"])

    def test_a_path_that_cannot_prove_itself_says_why(self):
        """Missing evidence, a release's selection or a missing timing is a named reason, never a pass."""
        empty = self.folder / "empty"
        empty.mkdir()
        record = full_run.part_record(empty, self.commit, "77", "1", 1, 2, "0", "0")
        self.assertFalse(record["passed"])
        self.assertEqual(record["reasons"], ["no readable collection (FileNotFoundError)",
                                             "no readable test results (FileNotFoundError)",
                                             "no readable summary of the route's steps (FileNotFoundError)",
                                             "timings unreadable (FileNotFoundError)"])
        release = full_run.part_record(self.path_root(1, chosen=None), self.commit, "77", "1", 1, 2, "0", "0")
        self.assertEqual((release["passed"], release["reasons"][0]),
                         (False, "the collection is not path 1/2 of a full run"),
                         "A release's own selection must never be recorded as a path of a full run.")
        untimed = self.record_of(2, untimed=self.collected[1])
        self.assertEqual((untimed["passed"], untimed["reasons"]), (False, ["1 of 2 tests have a timing"]))
        for exit_status, gate in (("0", "1"), ("2", "0"), ("none", "none")):
            with self.subTest(exit_status=exit_status, gate=gate):
                self.assertFalse(self.record_of(2, exit_status, gate)["passed"])

    def test_a_timing_does_not_replace_a_result(self):
        """Each selected test needs one completed result of its own, and a skip counts as one."""
        a, b = self.collected[1:3]
        ok = {"id": a, "result": "ok"}
        for rows in ([ok], [ok, ok], [ok, {"id": b, "result": "NO BODY STATUS REPORTED"}]):
            with self.subTest(rows=rows):
                path = self.record_of(2, results=rows)
                self.assertFalse(path["passed"])
                self.assertEqual(self.combine([self.record_of(1), path])[0]["verdict"], "INCOMPLETE")
        skipped = [{"id": name, "result": "skipped"} for name in (a, b)]
        self.assertTrue(self.record_of(2, results=skipped)["passed"])

    def test_green_needs_every_path_and_every_test_once(self):
        """Green: every path reported and passed, and together they ran the full set exactly once."""
        record, timings = self.combine([self.record_of(2), self.record_of(1)], between=MAIN[1:3], last_green=MAIN[3])
        self.assertEqual((record["verdict"], record["reasons"], record["not_ok"]), ("GREEN", [], []))
        self.assertEqual((record["workflow"], record["check"], record["event"], record["commit"], record["tree"]),
                         ("S015 full run", "full run", "workflow_dispatch", self.commit, self.tree),
                         "The record must say that it is a full run, started by hand, and for which commit.")
        self.assertEqual(record["full_set"] | {"digest": None},
                         {"tests": 4, "landing_set": 2, "archived_set": 2, "digest": None})
        self.assertEqual(record["left_out"]["tests"], 1)
        self.assertIn("groups A", record["left_out"]["why"])
        self.assertEqual((timings["complete"], len(timings["measured_ms"]), timings["commit"]), (True, 4, self.commit))
        text = full_run.page(record)
        self.assertTrue(text.startswith("# Full run: GREEN\n"))
        self.assertIn("It is not a release's check", text)
        self.assertIn(f"As typed at the start, and not checked, the last green full run was on `{MAIN[3]}`. Main "
                      "commits after it, up to this one, newest first (2):", text)
        short = self.record_of(1)
        omitted = short["ids"].pop()
        del short["measured_ms"][ci_scope.canonical(omitted)]
        missing, _ = self.combine([short, self.record_of(2)])
        self.assertEqual(missing["verdict"], "INCOMPLETE")
        self.assertIn("1 test(s) of the full set ran on no path, and 0 ran outside it", missing["reasons"])
        heavy = self.record_of(1)
        heavy["measured_ms"] = dict.fromkeys(heavy["measured_ms"], 202500)
        over, _ = self.combine([heavy, self.record_of(2)])
        self.assertEqual((over["verdict"], over["paths_over_aim"]), ("GREEN", [1]),
                         "A path at or over 405,000 ms is reported for re-placement; it does not make the run red.")

    def test_red_names_the_tests_and_incomplete_names_what_is_missing(self):
        """Not green: the page names each failed test and its path, or exactly what is missing or contradictory."""
        failed = self.record_of(2, failing=self.collected[2], exit_status="1")
        good = self.record_of(1)
        record, timings = self.combine([good, failed])
        self.assertEqual(record["verdict"], "RED")
        self.assertEqual(record["not_ok"], [{"step": "S015", "id": self.collected[2], "result": "FAIL", "failed": True,
                                             "exception": "AssertionError: 1 != 2", "path": 2}])
        text = full_run.page(record)
        self.assertIn(f"| 2 | `{self.collected[2]}` | failed | `AssertionError: 1 != 2` |", text)
        self.assertIn("No last green commit was typed at the start, so none is listed.", text)
        self.assertTrue(timings["complete"], "A red run still gives the timings it measured.")
        foreign = dict(good, commit=MAIN[0])
        twice = dict(good, ids=good["ids"] + failed["ids"][:1])
        other_set = dict(good, kept_ids=good["kept_ids"][:-1])
        unknown = "never started, cancelled, or stopped before the tests. This page cannot tell which"
        cases = [
            ("a path is missing", [good], "no record from path(s) 2: " + unknown),
            ("no path at all", [], "no record from path(s) 1, 2: " + unknown),
            ("another commit", [foreign, self.record_of(2)], "a record is not a path of this run, attempt and commit"),
            ("a path twice", [good, good, self.record_of(2)], "path 1 is reported twice or does not exist"),
            ("an unreadable record", [good, None], "a record is not a path of this run, attempt and commit"),
            ("a test on two paths", [twice, self.record_of(2)],
             f"{self.collected[1]} ran on paths 1 and 2"),
            ("a different full set", [other_set, self.record_of(2)], "path 2 saw a different full set"),
            ("a path that did not finish", [good, self.record_of(2, exit_status="none", gate="none")],
             "path 2 did not pass (route exit none, gate none): it stopped before its end: cancelled, or out of time. "
             "This page cannot tell which"),
        ]
        for case, records, expected in cases:
            with self.subTest(case=case):
                record, _ = self.combine(records)
                self.assertEqual(record["verdict"], "INCOMPLETE",
                                 "Without a failed test the run is incomplete, not red.")
                self.assertIn(expected, record["reasons"], f"Expected {expected!r} among {record['reasons']!r}.")

    def test_a_failure_around_the_test_body_is_red_and_named_with_its_error(self):
        """A failure in a sub-test, setUp or tearDown, or an unexpected success, is RED and named with its error."""
        name = self.collected[2]
        cases = [
            ("case", "FAIL", "FAIL", "AssertionError: 1 != 2", "failed in a sub-test"),
            ("setUp", "ERROR", "ERROR", "app.models.Row.DoesNotExist: no such row", "failed in setUp, before the test"),
            ("tearDown", "ok+ERROR", "ERROR", "KeyError: 'left <behind>'", "failed in tearDown, after the test"),
        ]
        for phase, status, block, error, words in cases:
            with self.subTest(phase=phase):
                record = self.from_log(name, phase, error, status=status, block=block)
                self.assertEqual(record["verdict"], "RED", f"A failure in {phase} is a failure, not something missing.")
                self.assertIn(f"| 2 | `{name}` | {words} | `{error}` |", full_run.page(record))
        surprise = [{"id": name, "result": "NO BODY STATUS REPORTED", "body_exception": "",
                     "status_events": [["main", "unexpected success"]]}]
        record = self.combine([self.record_of(1), self.record_of(2, "2", "1", results=surprise)])[0]
        self.assertEqual(record["verdict"], "RED")
        self.assertIn(f"| 2 | `{name}` | passed, and was expected to fail |", full_run.page(record))

    def test_a_class_that_could_not_be_set_up_is_red_and_named(self):
        """A failure that belongs to no single test, such as setUpClass, is RED and named by the runner's own words."""
        text = self.one_log(self.collected[2], "setUpClass", "ValueError: no template")
        text = text.replace(f"ERROR: test_waits_for_the_sweep ({self.collected[2]})",
                            "ERROR: setUpClass (tests.test_two_sets.Example)")
        ok = [{"id": self.other_test, "result": "ok", "body_exception": ""}]
        broken = self.record_of(2, "2", "1", results=ok, files={"evidence/S015_test_output.log": text})
        record = self.combine([self.record_of(1), broken])[0]
        self.assertEqual(record["verdict"], "RED")
        self.assertIn("| 2 | `setUpClass (tests.test_two_sets.Example)` | stopped with an error | "
                      "`ValueError: no template` |", full_run.page(record))

    def test_every_failed_load_is_named(self):
        """The page names every test file that did not load, however many there are."""
        names = ["tests.test_module_%03d" % n for n in range(40)]
        step = {"id": "S015", "outcome": "INCOMPLETE", "collection": {"failed_loads": names}}
        record = self.with_steps([step], "2")
        self.assertEqual(record["verdict"], "RED")
        page = full_run.page(record)
        for name in names:
            self.assertIn(name, page)

    def test_a_failed_step_is_red_and_named(self):
        """A step of the route that fails is RED: the page names the step, and the self-test behind it."""
        selftest = "verification.selftest_bootstrap.SurfaceTests.test_clean_run"
        offline = {"id": "OFFLINE", "outcome": "FAIL", "reason": "tests did not all pass"}
        files = {"evidence/OFFLINE_results.json": {"tests": [{"id": selftest, "result": "FAIL",
                                                              "body_exception": "AssertionError: 2 != 0"}]},
                 "evidence/OFFLINE_test_output.log": ""}
        record = self.with_steps([offline], "1", files)
        text = full_run.page(record)
        self.assertEqual(record["verdict"], "RED")
        self.assertIn("| 2 | OFFLINE | `tests did not all pass` |", text)
        self.assertIn(f"| 2 | `{selftest}` (step OFFLINE) | failed | `AssertionError: 2 != 0` |", text)
        lock = {"id": "LOCK", "outcome": "FAIL", "reason": "see checks", "checks": {"refused": False, "held": True}}
        self.assertIn("| 2 | LOCK | `see checks; refused` |", full_run.page(self.with_steps([lock], "1")))
        left = {"outcome": "NOT CLEAN", "names": [{"state": "UNRESOLVED - left", "resolved": False}]}
        record = self.with_steps([], "3", cleanup=left)
        self.assertEqual((record["verdict"], [s["step"] for s in record["failed_steps"]]), ("RED", ["CLEANUP"]))
        self.assertEqual(self.combine([self.record_of(1), self.record_of(2, "1", "1")])[0]["verdict"], "RED",
                         "A route that ended with a failure is RED even when nothing it left names the failure.")

    def test_a_failure_stays_red_beside_something_missing(self):
        """A known failure is RED even in a step called incomplete; a mutation's expected failure is not one."""
        mixed = {"id": "S015", "outcome": "INCOMPLETE", "reason": "unpermitted skip(s): x",
                 "tests": {"verdict": "FAILED (failures=1)"}}
        self.assertEqual(self.with_steps([mixed], "2")["verdict"], "RED")
        expected = {"id": "MUT-one", "outcome": "PASS", "expectation": "fails",
                    "tests": {"verdict": "FAILED (failures=1)"}}
        unread = {"id": "S015", "outcome": "INCOMPLETE", "reason": "collection failed (exit 1)"}
        error = {"evidence/S015_collection_error.txt": "Traceback\nScopeError: a name is gone\n"}
        record = self.with_steps([expected, unread], "2", error)
        self.assertEqual((record["verdict"], record["failed_steps"]), ("INCOMPLETE", []))
        self.assertIn("step S015 could not be completed: collection failed (exit 1): ScopeError: a name is gone",
                      record["reasons"][0])

    def test_the_first_lines_say_what_to_do_next(self):
        """Under each verdict stands what to do now, before anything else on the page."""
        good, other = self.record_of(1), self.record_of(2)
        failed = self.record_of(2, "1", "1", failing=self.collected[2])
        cases = [([good, other], "GREEN", f"This proves main commit `{self.commit}`, and no other commit."),
                 ([good, failed], "RED",
                  "Send this page to the Vision Chamber. Nothing goes to Production from this commit."),
                 ([good], "INCOMPLETE", "Nothing is proved. Press Re-run all jobs, not Re-run failed jobs.")]
        for records, verdict, words in cases:
            with self.subTest(verdict=verdict):
                record = self.combine(records)[0]
                self.assertEqual(full_run.page(record).split("\n")[:3], [f"# Full run: {verdict}", "", f"**{words}**"])
                kind = "notice" if verdict == "GREEN" else "error"
                self.assertTrue(full_run.annotation(record).startswith(
                    f"::{kind} title=Full run {verdict}::" + words.replace("`", "")),
                    "GitHub's annotation carries the same verdict and the same next step.")

    def test_green_says_which_tests_were_skipped(self):
        """A permitted skip is not a test that ran: the green sentence counts it and the page names it."""
        skip = [{"id": self.other_test, "result": "skipped"}, {"id": self.collected[2], "result": "ok"}]
        record = self.combine([self.record_of(1), self.record_of(2, results=skip)])[0]
        text = full_run.page(record)
        self.assertEqual(record["verdict"], "GREEN")
        self.assertIn("once, except 1 that a list permits to be skipped, named below.", text)
        self.assertIn(f"| 2 | `{self.other_test}` | skipped |", text)

    def test_the_page_is_not_green_when_github_says_a_path_failed(self):
        """The page and GitHub's check never disagree: a path's job that failed after its record is not green."""
        record = self.combine([self.record_of(1), self.record_of(2)], jobs="failure")[0]
        self.assertEqual((record["verdict"], record["reasons"]), (
            "INCOMPLETE", ["GitHub says 'failure' for the paths' jobs, although every record passed"]))
        workflow = (ROOT / ".github/workflows/s015-full-run.yml").read_text(encoding="utf-8")
        self.assertTrue('"$LAST_GREEN" "$BETWEEN" "$PATHS" ' in workflow,
                        "The join must be told how the paths' jobs ended.")

    def test_the_first_lines_say_when_github_shows_another_commit(self):
        """The record holds both commits, and the page and the annotation say at once when GitHub's was not tested."""
        paths = [self.record_of(1), self.record_of(2)]
        record = self.combine(paths, github_commit=MAIN[0])[0]
        words = f"GitHub shows this run on commit `{MAIN[0]}`. That commit was not tested. Only `{self.commit}` was."
        self.assertEqual((record["verdict"], record["commit"], record["github_commit"]),
                         ("GREEN", self.commit, MAIN[0]))
        self.assertEqual(full_run.page(record).split("\n")[4], f"**{words}**")
        self.assertIn(words.replace("`", ""), full_run.annotation(record))
        same = self.combine(paths)[0]
        self.assertNotIn("GitHub shows this run", full_run.page(same) + full_run.annotation(same))
        unknown = full_run.page(self.combine(paths, github_commit=None)[0])
        self.assertIn("The record does not say which commit GitHub shows this run on.", unknown)
        workflow = (ROOT / ".github/workflows/s015-full-run.yml").read_text(encoding="utf-8")
        self.assertTrue('"$PATHS" "$GITHUB_SHA"\n' in workflow, "The join must be given the commit that GitHub shows.")

    def test_one_full_run_at_a_time(self):
        """A second start waits for the first and never stops it, and the start's own form and name say so."""
        folder = ROOT / ".github" / "workflows"
        full = (folder / "s015-full-run.yml").read_text(encoding="utf-8")
        rule = "\nconcurrency:\n  group: S015 full run, one at a time\n  cancel-in-progress: false\n\njobs:"
        self.assertTrue(rule in full,
                        "The whole run, not one job of it, waits for the full run that is under way.")
        self.assertEqual(full.count("cancel-in-progress"), 1, "Nothing in the workflow may stop a run under way.")
        self.assertTrue("One full run at a time: a second start waits." in full)
        self.assertTrue('(one at a time: a second one waits)"\n' in full, "The name of a waiting run says why it waits.")
        others = [path.name for path in folder.glob("*.yml") if path.name != "s015-full-run.yml"
                  and "S015 full run, one at a time" in path.read_text(encoding="utf-8")]
        self.assertEqual(others, [], "No other workflow may wait for a full run or hold one back.")

    def test_the_full_run_has_a_workflow_of_its_own(self):
        """The full run starts by hand only, under its own names, and runs the route by the release's own steps."""
        folder = ROOT / ".github" / "workflows"
        full = (folder / "s015-full-run.yml").read_text(encoding="utf-8")
        release = (folder / "s015-verification.yml").read_text(encoding="utf-8")
        self.assertTrue("\nname: S015 full run\n" in full, "The workflow is called 'S015 full run'.")
        self.assertTrue("\non:\n  workflow_dispatch:\n    inputs:\n      main_commit:" in full,
                        "A full run is started by hand with the main commit typed in.")
        for trigger in ("\n  push:", "\n  pull_request", "\n  schedule:", "\n  workflow_run:", "\n  workflow_call:"):
            self.assertFalse(trigger in full, "A full run is started by hand and by nothing else.")
        self.assertTrue("\n  full-run:\n    name: full run\n" in full, "The full run's check is called 'full run'.")
        self.assertTrue("\n  s015:\n" in release, "The release's check is the job called s015.")
        self.assertFalse("\n  s015:" in full or "name: s015\n" in full,
                         "The full run must not carry the release's check name.")
        self.assertFalse("INTEVIA_S015_SET" in release, "A release's run must never select the full set.")
        self.assertTrue("      INTEVIA_S015_SET: full\n" in full, "Every path of the full run asks for the full set.")
        self.assertTrue("permissions:\n  contents: read\n" in full, "The full run may read the repository only.")
        start = release.index("    steps:\n", release.index("\n  s015-part:\n")) + len("    steps:\n")
        copied = release[start:release.index("      - name: Build per-test timings from this part's S015 evidence")]
        copied = copied.replace("          ref: ${{ github.event.pull_request.head.sha || github.sha }}\n",
                                "          ref: ${{ needs.start.outputs.commit }}\n", 1)
        self.assertTrue(copied in full, "The steps that run the route on one path must stay the release's own, line "
                                        "for line. When the release workflow changes them, change s015-full-run.yml.")
