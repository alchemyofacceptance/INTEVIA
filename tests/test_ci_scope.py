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
