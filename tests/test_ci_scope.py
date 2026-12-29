"""Database-free checks for S015 membership and placement at the collection boundary."""

import hashlib
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from verification import ci_scope


LEGACY_MODULES = ci_scope.LEGACY_MODULES  # The real names, before any example replaces them.


class ScopePlacementTests(SimpleTestCase):
    longMessage = False

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ci_scope.json"
        self.retained = "test_economy_retained.Example.test_kept"
        self.module = self.retained.split(".")[0]
        self.scope = {
            "version": 2,
            "rulings": [],
            "groups": {"A": "Walked journeys"},
            "parts": 6,
            "timing_source": "Isolated example",
            "excluded": {self.module: "A", "test_walk_only": "A"},
            "retained": [self.retained],
            "assign": {},
            "assign_retained": {self.module: 1},
        }

    def load_example(self):
        self.path.write_text(json.dumps(self.scope), encoding="utf-8")
        return ci_scope.load_scope(self.path)

    def selected_parts(self, ids):
        scope = self.load_example()
        total = scope["parts"]
        found = {test_id: [] for test_id in ids}
        with patch.object(ci_scope, "load_scope", return_value=scope):
            for part in range(1, total + 1):
                env = {ci_scope.SCOPE_ENV: "1", ci_scope.PART_ENV: f"{part}/{total}"}
                selected, _ = ci_scope.select(ids, env)
                for test_id in selected:
                    found[test_id].append(part)
        return found

    def test_retained_placement(self):
        """Only the retained method of an excluded module follows its named part."""
        kept = "tests." + self.retained
        sibling = kept.rsplit(".", 1)[0] + ".test_walk"
        found = self.selected_parts([kept, sibling])
        expected = [self.scope["assign_retained"][self.module]]
        self.assertEqual(
            found[kept], expected,
            f"Expected the retained method in parts {expected}, observed {found[kept]}. "
            "Ignoring its assignment defeats the planned CI balance.",
        )
        self.assertEqual(
            found[sibling], [],
            f"Expected the unlisted sibling in no part, observed {found[sibling]}. "
            "Placement must preserve the approved CI membership.",
        )

    def test_invalid_retained_placement(self):
        """Refuse invalid retained placements (map, eligible module, integer type and bounds) with the repair reason."""
        parts = self.scope["parts"]
        bad_number = f"Retained module '{self.module}' needs a whole part number from 1 to {parts}."
        cases = [
            ("map", [], "ci_scope.json assign_retained must map excluded modules to part numbers."),
            ("eligible module", {"test_walk_only": 1},
             "Module 'test_walk_only' must be excluded and have a retained test before placement."),
            ("integer type", {self.module: True}, bad_number),
            ("lower bound", {self.module: 0}, bad_number),
            ("upper bound", {self.module: parts + 1}, bad_number),
        ]
        for case, placement, expected in cases:
            with self.subTest(case=case):
                self.scope["assign_retained"] = placement
                try:
                    self.load_example()
                except ci_scope.ScopeError as error:
                    self.assertEqual(
                        str(error), expected,
                        f"Expected {expected!r}, observed {str(error)!r}. "
                        "The maintainer needs the exact reason to repair the placement.",
                    )
                else:
                    self.fail(
                        f"Expected refusal for {case}, observed acceptance. "
                        "An invalid placement could silently defeat the planned CI balance."
                    )

    def test_new_module_hash(self):
        """A new unassigned module is collected once in the part given by its name hash."""
        module = "test_fresh_module"
        test_id = module + ".Example.test_new"
        digest = hashlib.sha256(module.encode("utf-8")).digest()
        expected = [int.from_bytes(digest, "big") % self.scope["parts"] + 1]
        observed = self.selected_parts([test_id, self.retained])[test_id]
        self.assertEqual(
            observed, expected,
            f"Expected the new module in parts {expected}, observed {observed}. "
            "New files need deterministic coverage before anyone assigns them.",
        )


class ScopeArchivedTests(SimpleTestCase):
    """Version 3: a test leaves the landing run only when a list names it."""

    longMessage = False

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ci_scope.json"
        self.kept = "test_two_sets.Example.test_runs_at_every_landing"
        self.archived = "test_two_sets.Example.test_waits_for_the_sweep"
        self.proof = "test_walked_pages.Example.test_was_the_only_proof"
        self.walked = "test_walked_pages.Example.test_walked_by_hand"
        self.ordinary = "test_ordinary.Example.test_ordinary"
        self.scope = {
            "version": 3,
            "rulings": [],
            "groups": {"A": "Walked journeys", "R": "Was the only proof", "S": "Second set"},
            "parts": 3,
            "timing_source": "Isolated example",
            "excluded": {"test_two_sets": "S", "test_walked_pages": "A"},
            "retained": [self.kept],
            "assign": {"test_ordinary": 2},
            "assign_retained": {"test_two_sets": 3},
            "archived": {"R": [self.proof], "S": [self.archived]},
            "open_groups": ["A"],
            "kept_before": [self.proof],
            "departures": {},
        }
        legacy = patch.object(ci_scope, "LEGACY_MODULES", frozenset({"test_walked_pages"}))
        legacy.start()
        self.addCleanup(legacy.stop)
        self.collected = ["tests." + name for name in
                          (self.ordinary, self.kept, self.archived, self.proof, self.walked)]

    def load_example(self):
        self.path.write_text(json.dumps(self.scope), encoding="utf-8")
        return ci_scope.load_scope(self.path)

    def select(self, ids, part=None):
        scope = self.load_example()
        env = {ci_scope.SCOPE_ENV: "1"}
        if part:
            env[ci_scope.PART_ENV] = f"{part}/{scope['parts']}"
        with patch.object(ci_scope, "load_scope", return_value=scope):
            return ci_scope.select(ids, env)

    def refusal(self, action):
        try:
            action()
        except ci_scope.ScopeError as error:
            return str(error)
        self.fail("Expected a refusal, observed acceptance. A test could leave the landing run unnoticed.")

    def test_landing_set_and_second_set(self):
        """Listed tests are accepted: the landing set runs in its parts and the second set in none."""
        selected, record = self.select(self.collected)
        self.assertEqual(selected, ["tests." + self.ordinary, "tests." + self.kept],
                         "The landing run must hold the ordinary and the retained test, and nothing else.")
        self.assertEqual((record["kept_count"], record["excluded_count"], record["archived_count"]), (2, 3, 2),
                         "The record must count the landing set, every left-out test and the second set.")
        by_part = [self.select(self.collected, part)[0] for part in (1, 2, 3)]
        self.assertEqual(by_part, [[], ["tests." + self.ordinary], ["tests." + self.kept]],
                         "Each landing test runs once, in its named part.")
        self.assertEqual(ci_scope.archived_ids(self.load_example()), [self.proof, self.archived],
                         "The second set is read group by group in its listed order.")

    def test_a_test_on_no_list_stops_the_run(self):
        """A new test in a module of the second set is on no list: the run stops and names it."""
        added = "test_two_sets.Example.test_added_later"
        observed = self.refusal(lambda: self.select(self.collected + ["tests." + added]))
        expected = (f"1 test(s) of an excluded module are on no list (first: {added}). Put it on retained to run "
                    "it at every landing, or on archived to run it in the sweeps.")
        self.assertEqual(observed, expected, f"Expected {expected!r}, observed {observed!r}.")
        for part in (1, 2, 3):
            with self.subTest(part=part):
                self.assertEqual(self.refusal(lambda: self.select(self.collected + ["tests." + added], part)),
                                 expected, "Every part must stop, not only the part that would have run the test.")

    def test_an_open_group_keeps_its_old_rule(self):
        """In a module left out whole before version 3, an unlisted test is still left out without a refusal."""
        selected, _ = self.select(self.collected + ["tests.test_walked_pages.Example.test_another_walk"])
        self.assertEqual(selected, ["tests." + self.ordinary, "tests." + self.kept])

    def test_a_listed_name_must_match_a_real_test(self):
        """A renamed or deleted test cannot stay on a list: the run stops and says which list."""
        cases = [
            (self.archived, f"1 archived test(s) match no collected test (first: {self.archived}). "
                            "Correct the archived list."),
            (self.proof, f"1 archived test(s) match no collected test (first: {self.proof}). "
                         "Correct the archived list."),
            (self.kept, f"1 retained test(s) match no collected test (first: {self.kept})"),
        ]
        for missing, expected in cases:
            with self.subTest(missing=missing):
                ids = [name for name in self.collected if name != "tests." + missing]
                observed = self.refusal(lambda: self.select(ids))
                self.assertEqual(observed, expected, f"Expected {expected!r}, observed {observed!r}.")

    def test_invalid_lists_are_refused_on_reading(self):
        """The file itself is refused when a name is on both lists, listed twice, misplaced or in a wrong group."""
        both = f"test {self.kept} is on both lists, retained and archived (group S)."
        outside = "archived test 'test_ordinary.Example.test_ordinary' is not module.Class.method in an excluded module"
        group = "archived group %r must be a declared, closed group with a list of test ids."
        cases = [
            ("both lists", {"archived": {"R": [self.proof], "S": [self.archived, self.kept]}}, both),
            ("twice", {"archived": {"R": [self.proof], "S": [self.archived, self.proof]}},
             f"archived test {self.proof} is listed twice."),
            ("module not excluded", {"archived": {"R": [self.proof], "S": [self.ordinary]}}, outside),
            ("not a method", {"archived": {"S": ["test_two_sets.Example"]}},
             "archived test 'test_two_sets.Example' is not module.Class.method in an excluded module"),
            ("undeclared group", {"archived": {"Z": [self.archived]}}, group % "Z"),
            ("open group", {"archived": {"A": [self.proof]}}, group % "A"),
            ("empty group", {"archived": {"S": []}}, group % "S"),
            ("not a map", {"archived": [self.archived]},
             "ci_scope.json archived must map a declared group to its list of test ids."),
            ("undeclared open group", {"open_groups": ["A", "Z"]},
             "ci_scope.json open_groups must be a list of distinct, declared groups."),
            ("repeated open group", {"open_groups": ["A", "A"]},
             "ci_scope.json open_groups must be a list of distinct, declared groups."),
        ]
        valid = dict(self.scope)
        for case, change, expected in cases:
            with self.subTest(case=case):
                self.scope = {**valid, **change}
                observed = self.refusal(self.load_example)
                self.assertEqual(observed, expected, f"Expected {expected!r}, observed {observed!r}.")

    def test_version_three_needs_both_new_fields(self):
        """Version 3 without its lists, or version 2 with them, is not the declared shape."""
        valid = dict(self.scope)
        for case, scope in (
            ("no archived", {k: v for k, v in valid.items() if k != "archived"}),
            ("no open groups", {k: v for k, v in valid.items() if k != "open_groups"}),
            ("no kept before", {k: v for k, v in valid.items() if k != "kept_before"}),
            ("no departures", {k: v for k, v in valid.items() if k != "departures"}),
        ):
            with self.subTest(case=case):
                self.scope = scope
                self.assertEqual(self.refusal(self.load_example),
                                 "ci_scope.json does not have the declared keys for version 3.")
        self.scope = {**valid, "version": 2}
        self.assertEqual(self.refusal(self.load_example),
                         "ci_scope.json does not have the declared keys for version 2.")

    def test_a_test_kept_before_never_leaves_unseen(self):
        """A test once kept from a walked module, and on neither list now, stops the run unless its reason is written."""
        valid, reason = dict(self.scope), "Its page was removed by ruling X"
        off = {"archived": {"S": [self.archived]}}
        gone = (f"1 test(s) kept before are on neither list (first: {self.proof}). Put it on retained or on archived, or "
                "write why it left under departures.")
        wrong = f"departed test {self.proof} must be on kept_before and on neither list."
        why = "ci_scope.json departures must give a reason in words for each test that left."
        names = "ci_scope.json kept_before must be a list of distinct module.Class.method names."
        cases = [
            ("on neither list", off, gone),
            ("blank reason", {**off, "departures": {self.proof: " "}}, why),
            ("departed and still listed", {"departures": {self.proof: reason}}, wrong),
            ("departed and never kept", {"departures": {self.walked: reason}},
             f"departed test {self.walked} must be on kept_before and on neither list."),
            ("listed later and not held", {"archived": {"R": [self.proof, self.walked], "S": [self.archived]}},
             f"1 listed test(s) of an open module are not on kept_before (first: {self.walked}). Add it there too, so "
             "that it cannot leave unseen."),
            ("named twice", {"kept_before": [self.proof, self.proof]}, names),
            ("not a method", {"kept_before": ["test_walked_pages"]}, names),
        ]
        for case, change, expected in cases:
            with self.subTest(case=case):
                self.scope = {**valid, **change}
                observed = self.refusal(lambda: self.select(self.collected))
                self.assertEqual(observed, expected, f"Expected {expected!r}, observed {observed!r}.")
        landing = ["tests." + self.ordinary, "tests." + self.kept]
        with self.subTest("a written reason lets it go"):
            self.scope = {**valid, **off, "departures": {self.proof: reason}}
            self.assertEqual(self.select(self.collected)[0], landing)
        with self.subTest("its module runs whole again"):
            self.scope = {**valid, **off, "excluded": {"test_two_sets": "S"}}
            self.assertEqual(self.select(self.collected)[0], landing + ["tests." + self.proof, "tests." + self.walked])

    def test_the_older_rule_belongs_to_its_modules_by_name(self):
        """No other module can be put under an open group, by its own label or by opening its group."""
        valid = dict(self.scope)
        expected = ("module test_two_sets was not left out on 1 December 2026, so it cannot be in an open group. Give it "
                    "a closed group and list its tests.")
        for case, change in (
            ("relabelled", {"excluded": {"test_two_sets": "A", "test_walked_pages": "A"}}),
            ("group opened", {"archived": {"R": [self.proof, self.archived]}, "open_groups": ["A", "S"]}),
        ):
            with self.subTest(case=case):
                self.scope = {**valid, **change}
                observed = self.refusal(self.load_example)
                self.assertEqual(observed, expected, f"Expected {expected!r}, observed {observed!r}.")
        self.assertEqual(len(LEGACY_MODULES), 69, "69 modules were left out on 1 December, and no more can be.")


class ScopeFullRunTests(SimpleTestCase):
    """Version 4: the full run takes both sets together, on a map of its own, and only when asked by name."""

    longMessage = False

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ci_scope.json"
        names = ("test_ordinary.Example.test_ordinary", "test_two_sets.Example.test_runs_at_every_landing",
                 "test_two_sets.Example.test_waits_for_the_sweep", "test_two_sets.Heavy.test_waits_too",
                 "test_walked_pages.Example.test_was_the_only_proof", "test_walked_pages.Example.test_walked_by_hand")
        self.ordinary, self.kept, self.archived, self.heavy, self.proof, self.walked = names
        self.scope = {
            "version": 4, "rulings": [], "parts": 2, "timing_source": "Isolated example",
            "groups": {"A": "Walked journeys", "R": "Was the only proof", "S": "Second set"},
            "excluded": {"test_two_sets": "S", "test_walked_pages": "A"},
            "retained": [self.kept], "assign": {"test_ordinary": 2}, "assign_retained": {"test_two_sets": 1},
            "archived": {"R": [self.proof], "S": [self.archived, self.heavy]}, "open_groups": ["A"],
            "kept_before": [self.proof], "departures": {},
            "full": {"parts": 3, "assign": {"test_ordinary": 1, "test_two_sets": 2, "test_two_sets.Heavy": 3,
                                            "test_walked_pages": 3}},
        }
        legacy = patch.object(ci_scope, "LEGACY_MODULES", frozenset({"test_walked_pages"}))
        legacy.start()
        self.addCleanup(legacy.stop)
        self.collected = ["tests." + name for name in names]

    def load_example(self):
        self.path.write_text(json.dumps(self.scope), encoding="utf-8")
        return ci_scope.load_scope(self.path)

    def select(self, ids, part=None, chosen="full"):
        scope = self.load_example()
        env = {ci_scope.SCOPE_ENV: "1"}
        if chosen is not None:
            env[ci_scope.SET_ENV] = chosen
        if part:
            env[ci_scope.PART_ENV] = part
        with patch.object(ci_scope, "load_scope", return_value=scope):
            return ci_scope.select(ids, env)

    def refusal(self, action):
        try:
            action()
        except ci_scope.ScopeError as error:
            return str(error)
        self.fail("Expected a refusal, observed acceptance.")

    def test_full_run_takes_both_sets_on_its_own_map(self):
        """The full run holds the landing set and the archived set, each test once, and leaves the walked test out."""
        full = ["tests." + name for name in (self.ordinary, self.kept, self.archived, self.heavy, self.proof)]
        selected, record = self.select(self.collected)
        self.assertEqual(selected, full, "The full set is every listed test; the unlisted walked test stays out.")
        self.assertEqual((record["set"], record["part"], record["kept_count"], record["excluded_count"]),
                         ("full", None, 5, 1), "The record must name the full set and count what it leaves out.")
        paths = [self.select(self.collected, f"{part}/3") for part in (1, 2, 3)]
        self.assertEqual([ids for ids, _ in paths],
                         [[full[0]], [full[1], full[2]], [full[3], full[4]]],
                         "A class named on the map goes to its own path; the rest of its module stays together.")
        self.assertEqual([r["part"] for _, r in paths], ["1/3", "2/3", "3/3"])
        self.assertTrue(all(r["kept_ids"] == full for _, r in paths), "Every path must see the same full set.")
        fresh = "tests.test_fresh_module.Example.test_new"
        digest = hashlib.sha256(b"test_fresh_module").digest()
        expected = int.from_bytes(digest, "big") % 3 + 1
        found = [part for part in (1, 2, 3) if fresh in self.select(self.collected + [fresh], f"{part}/3")[0]]
        self.assertEqual(found, [expected], "A module that is not on the map yet still runs, on one path.")
        landing, landing_record = self.select(self.collected, chosen=None)
        self.assertEqual(landing, [full[0], full[1]], "Without the variable, the release's landing set is unchanged.")
        self.assertNotIn("set", landing_record, "A release's record must not be marked as a full run.")
        self.assertEqual(self.select(self.collected, "2/2", chosen=None)[0], [full[0]],
                         "A release still uses its own two paths, not the full run's three.")

    def stale(self, name):
        return (f"1 name(s) on the full run's map hold no test of the full run (first: {name}). In "
                "verification/ci_scope.json, under full, then assign: take out a module or class that was removed. "
                "If it was renamed, put its new name there with the same path number.")

    def test_a_landing_checks_the_full_runs_map_too(self):
        """A module or class that was removed or renamed is refused at the landing, with the way to mend it."""
        renamed = [name.replace("test_ordinary.Example", "test_plain.Example") for name in self.collected]
        self.assertEqual(self.refusal(lambda: self.select(renamed, chosen=None)), self.stale("test_ordinary"))
        for part in ("1/2", "2/2"):
            self.assertEqual(self.refusal(lambda: self.select(renamed, part, chosen=None)), self.stale("test_ordinary"),
                             "Every path of a landing refuses, not only the one that held the module.")
        self.scope["full"]["assign"]["test_plain"] = self.scope["full"]["assign"].pop("test_ordinary")
        self.assertEqual(self.select(renamed, chosen=None)[0], [renamed[0], renamed[1]],
                         "Mended as the refusal says, the landing is accepted.")
        self.assertIn(renamed[0], self.select(renamed, "1/3")[0], "The renamed module keeps its path in the full run.")
        self.scope["archived"]["S"].remove(self.heavy)
        without = [name for name in renamed if "Heavy" not in name]
        self.assertEqual(self.refusal(lambda: self.select(without, chosen=None)), self.stale("test_two_sets.Heavy"))

    def test_a_file_that_cannot_load_is_not_taken_for_a_removed_one(self):
        """Only a loader failure excuses an absent map name for a module selected as a whole."""
        failed = "unittest.loader._FailedTest.test_ordinary"
        broken = [failed] + self.collected[1:]
        self.assertIn(failed, self.select(broken, chosen=None)[0], "The route names it from the collection.")
        # A real test class can have the same name as unittest's placeholder.
        ordinary = ["tests.test_other._FailedTest.test_ordinary"] + self.collected[1:]
        for chosen in (None, "full"):
            with self.subTest(chosen=chosen):
                self.assertEqual(self.refusal(lambda: self.select(ordinary, chosen=chosen)), self.stale("test_ordinary"))
        gone = [name for name in broken if "Heavy" not in name]
        self.scope["archived"]["S"].remove(self.heavy)
        self.assertEqual(self.refusal(lambda: self.select(gone, chosen=None)), self.stale("test_two_sets.Heavy"),
                         "A class that was removed is still refused beside it.")

    def test_full_run_refusals(self):
        """Every wrong way to ask for a full run stops before any test starts, with its reason."""
        added = "test_two_sets.Example.test_added_later"
        cases = [
            ("another set", lambda: self.select(self.collected, chosen="all"),
             "INTEVIA_S015_SET must be absent or 'full', got 'all'"),
            ("the release's paths", lambda: self.select(self.collected, "1/2"),
             "INTEVIA_S015_PART=1/2 does not match the declared 3 parts"),
            ("a path that does not exist", lambda: self.select(self.collected, "4/3"),
             "INTEVIA_S015_PART=4/3 does not match the declared 3 parts"),
            ("the full run's paths on a release", lambda: self.select(self.collected, "1/3", chosen=None),
             "INTEVIA_S015_PART=1/3 does not match the declared 2 parts"),
            ("a test on no list", lambda: self.select(self.collected + ["tests." + added]),
             f"1 test(s) of an excluded module are on no list (first: {added}). Put it on retained to run it "
             "at every landing, or on archived to run it in the sweeps."),
            ("a stale name on the map", lambda: self.select([n for n in self.collected if ".Heavy." not in n
                                                             and not n.endswith("waits_too")]),
             "1 archived test(s) match no collected test (first: test_two_sets.Heavy.test_waits_too). "
             "Correct the archived list."),
        ]
        for case, action, expected in cases:
            with self.subTest(case=case):
                observed = self.refusal(action)
                self.assertEqual(observed, expected, f"Expected {expected!r}, observed {observed!r}.")
        self.scope["full"]["assign"]["test_gone"] = 1
        self.assertEqual(self.refusal(lambda: self.select(self.collected)), self.stale("test_gone"))
        del self.scope["full"]["assign"]["test_gone"]
        self.scope = {k: v for k, v in self.scope.items() if k != "full"} | {"version": 3}
        self.assertEqual(self.refusal(lambda: self.select(self.collected)),
                         "INTEVIA_S015_SET=full needs ci_scope.json version 4, which holds the full run's map.")

    def test_a_malformed_full_map_is_refused_on_reading(self):
        """The file is refused when the full run's map is missing, misshapen, out of range or leaves a path empty."""
        valid = dict(self.scope)
        unit = "full run unit %r is malformed or names a path outside 1..3"
        cases = [
            ("missing", None, "ci_scope.json does not have the declared keys for version 4."),
            ("not a map", [], "ci_scope.json full must hold exactly parts and assign."),
            ("extra field", {"parts": 3, "assign": {}, "lanes": 2},
             "ci_scope.json full must hold exactly parts and assign."),
            ("no paths", {"parts": 0, "assign": {}}, "ci_scope.json full parts must be a whole number from 1 to 256."),
            ("true is not a number", {"parts": True, "assign": {}},
             "ci_scope.json full parts must be a whole number from 1 to 256."),
            ("assign not a map", {"parts": 1, "assign": []},
             "ci_scope.json full assign must map test modules or classes to path numbers."),
            ("a method is not a unit", {"parts": 3, "assign": {"test_a.B.test_c": 1}}, unit % "test_a.B.test_c"),
            ("path out of range", {"parts": 3, "assign": {"test_a": 4}}, unit % "test_a"),
            ("an empty path", {"parts": 3, "assign": {"test_a": 1, "test_b": 3}}, "full run path 2 holds nothing."),
        ]
        for case, full, expected in cases:
            with self.subTest(case=case):
                self.scope = {k: v for k, v in valid.items() if k != "full"} | ({} if full is None else {"full": full})
                observed = self.refusal(self.load_example)
                self.assertEqual(observed, expected, f"Expected {expected!r}, observed {observed!r}.")
        self.scope = {**valid, "version": 3}
        self.assertEqual(self.refusal(self.load_example),
                         "ci_scope.json does not have the declared keys for version 3.")


class ScopeKnownOmissionsTests(SimpleTestCase):
    """Version 5: every collected test in an excluded module has a named disposition."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ci_scope.json"
        self.kept = "test_walked_pages.Example.test_kept"
        self.omitted = "test_walked_pages.Example.test_walk"
        self.added = "test_walked_pages.Example.test_new"
        self.sweep = "test_two_sets.Example.test_sweep"
        self.ordinary = "test_ordinary.Example.test_runs"
        self.scope = {
            "version": 5, "rulings": [],
            "groups": {"A": "Walked journeys", "S": "Second set"},
            "parts": 2, "timing_source": "Isolated example",
            "excluded": {"test_walked_pages": "A", "test_two_sets": "S"},
            "retained": [self.kept], "assign": {"test_ordinary": 2},
            "assign_retained": {"test_walked_pages": 1},
            "archived": {"S": [self.sweep]}, "open_groups": ["A"],
            "kept_before": [self.kept], "departures": {},
            "full": {"parts": 2, "assign": {"test_walked_pages": 1,
                                             "test_two_sets": 2, "test_ordinary": 2}},
            "known_omissions": [self.omitted],
        }
        legacy = patch.object(ci_scope, "LEGACY_MODULES", frozenset({"test_walked_pages"}))
        legacy.start()
        self.addCleanup(legacy.stop)
        self.ids = ["tests." + name for name in (self.kept, self.omitted, self.sweep, self.ordinary)]

    def select(self, ids, chosen=None, part=None):
        # Isolate collection from schema reading so these negatives exercise the selector itself.
        env = {ci_scope.SCOPE_ENV: "1"}
        if chosen:
            env[ci_scope.SET_ENV] = chosen
        if part:
            env[ci_scope.PART_ENV] = part
        with patch.object(ci_scope, "load_scope", return_value=self.scope):
            return ci_scope.select(ids, env)[0]

    def load_example(self):
        self.path.write_text(json.dumps(self.scope), encoding="utf-8")
        return ci_scope.load_scope(self.path)

    def test_new_test_in_legacy_module_must_be_named(self):
        """An unseen test in a formerly open module stops every landing and full path."""
        expected = (f"1 test(s) of an excluded module are on no list (first: {self.added}). "
                    "In verification/ci_scope.json, put it on retained to run it at every landing, "
                    "or on archived to run it in the sweeps; name an approved omission under known_omissions.")
        ids = self.ids + ["tests." + self.added]
        for chosen in (None, "full"):
            for part in (None, "1/2", "2/2"):
                with self.subTest(chosen=chosen, part=part):
                    with self.assertRaises(ci_scope.ScopeError) as refused:
                        self.select(ids, chosen, part)
                    self.assertEqual(str(refused.exception), expected)
        self.assertEqual(self.select(self.ids), ["tests." + self.kept, "tests." + self.ordinary])
        self.assertEqual(self.select(self.ids, "full"),
                         ["tests." + n for n in (self.kept, self.sweep, self.ordinary)])
        landing = self.select(self.ids)
        self.scope["known_omissions"].append(self.added)
        self.assertEqual(self.select(ids), landing)

    def test_a_known_omission_must_match_a_real_test(self):
        """A renamed or removed known omission is named and refused before either set runs."""
        ids = [name for name in self.ids if name != "tests." + self.omitted]
        expected = (f"1 known omission(s) match no collected test (first: {self.omitted}). "
                    "Correct known_omissions in verification/ci_scope.json.")
        for chosen in (None, "full"):
            for part in (None, "1/2", "2/2"):
                with self.subTest(chosen=chosen, part=part):
                    with self.assertRaises(ci_scope.ScopeError) as refused:
                        self.select(ids, chosen, part)
                    self.assertEqual(str(refused.exception), expected)
        self.scope["known_omissions"].remove(self.omitted)
        self.assertEqual(self.select(ids), ["tests." + self.kept, "tests." + self.ordinary])

    def test_known_omissions_have_a_strict_shape(self):
        """Only distinct methods of an open module, on neither run list, may be known omissions."""
        self.assertEqual(self.load_example(), self.scope)
        valid = dict(self.scope)
        for invalid in (None, {}, [self.omitted, self.omitted], [self.ordinary],
                        [self.sweep], [self.kept], ["test_walked_pages.Example"]):
            with self.subTest(invalid=invalid):
                self.scope = {**valid, "known_omissions": invalid}
                with self.assertRaises(ci_scope.ScopeError):
                    self.load_example()
        self.scope = {k: v for k, v in valid.items() if k != "known_omissions"}
        with self.assertRaisesRegex(ci_scope.ScopeError, "declared keys for version 5"):
            self.load_example()
