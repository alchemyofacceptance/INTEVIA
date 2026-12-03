"""Database-free checks for S015 membership and placement at the collection boundary."""

import hashlib
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from verification import ci_scope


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
