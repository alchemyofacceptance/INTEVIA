"""Database-free: the guards that keep a test from leaving unseen hold for the scope file as it stands (direction 321).

It has a file of its own on purpose. Landing B was built beside an older landing A: laid over main whole, it would have
taken both guards away together with the tests that prove them. No older edition holds this file, so this one stays and fails.
"""
import copy
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from verification import ci_scope


class TheRealScopeFileKeepsItsGuardsTests(SimpleTestCase):
    longMessage = False

    def test_the_file_on_main_is_not_read_without_the_two_guards(self):
        """The real file, changed in one way at a time, is refused for the landing set and for the full run alike."""
        text = Path(ci_scope.SCOPE_FILE).read_text(encoding="utf-8")
        whole = json.loads(text)
        self.assertGreaterEqual(whole["version"], 4, "The scope file must hold the full run's map.")
        self.assertGreaterEqual(len(whole.get("kept_before", [])), 258, "258 tests were kept before landing A. The list only grows.")
        listed = set(whole["retained"]) | set(ci_scope.archived_ids(whole))
        held = next((name for name in whole["kept_before"] if name in listed),
                    "test_guard_example.Example.test_kept")
        module = ci_scope.module_of(held)
        closed = next((name for name in whole["excluded"] if name not in ci_scope.LEGACY_MODULES),
                      "test_guard_example")

        def without(*fields):
            return lambda scope: [scope.pop(field) for field in fields]

        def off_both_lists(scope):
            # Keep the negative example invalid even after a documented departure or a return to whole-module CI.
            if held not in scope["kept_before"]:
                scope["kept_before"].append(held)
                scope["excluded"][module] = next(iter(scope["groups"]))
            scope["retained"] = [name for name in scope["retained"] if name != held]
            scope["archived"] = {group: [name for name in names if name != held] for group, names in scope["archived"].items()}
            scope["archived"] = {group: names for group, names in scope["archived"].items() if names}
            if module not in {ci_scope.module_of(name) for name in scope["retained"]}:
                scope["assign_retained"].pop(module, None)

        shape = "ci_scope.json does not have the declared keys for version %d." % whole["version"]
        cases = [
            ("the names kept before are gone", without("kept_before"), shape),
            ("the reasons for leaving are gone", without("departures"), shape),
            ("both are gone, as in the older landing B", without("kept_before", "departures"), shape),
            ("a test kept before is on neither list", off_both_lists,
             f"1 test(s) kept before are on neither list (first: {held}). Put it on retained or on archived, or write why "
             "it left under departures."),
            ("another module is put under the older rule", lambda scope: scope["excluded"].update({closed: "A"}),
             f"module {closed} was not left out on 1 December 2026, so it cannot be in an open group. Give it a closed "
             "group and list its tests."),
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ci_scope.json"
            for case, change, expected in cases:
                scope = copy.deepcopy(whole)
                change(scope)
                path.write_text(json.dumps(scope), encoding="utf-8")
                for chosen in (None, "full"):
                    env = {ci_scope.SCOPE_ENV: "1"} | ({"INTEVIA_S015_SET": chosen} if chosen else {})
                    with self.subTest(case=case, set=chosen or "landing"):
                        with patch.object(ci_scope.load_scope, "__defaults__", (str(path),)):
                            with self.assertRaises(ci_scope.ScopeError) as refused:
                                ci_scope.select(["tests." + name for name in whole["retained"]], env)
                        self.assertEqual(str(refused.exception), expected)
        self.assertEqual(ci_scope.load_scope(), whole, "The file as it stands is accepted.")
