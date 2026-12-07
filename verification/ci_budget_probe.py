"""Collect untrusted candidate data and run each offline fixture once in a child."""
import json
from pathlib import Path
import sys
import unittest


def main():
    root = Path.cwd()
    sys.path.insert(0, str(root))
    from verification import ci_budget_gate as gate

    output, *modules = sys.argv[1:]
    scope = gate.selector.load_scope()
    gate.matrix((root / ".github/workflows/s015-verification.yml").read_text(encoding="utf-8"), scope["parts"])
    raw, kept = gate.discover()
    gate.roster(raw, kept, scope)
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(modules)
    if loader.errors:
        print(loader.errors[-1], file=sys.stderr)
        raise SystemExit(2)

    class Result(unittest.TextTestResult):
        def startTest(self, test):
            seen.append(test.id())
            super().startTest(test)

    seen = []
    result = unittest.TextTestRunner(verbosity=1, resultclass=Result).run(suite)
    if not result.wasSuccessful() or result.skipped or result.expectedFailures or result.unexpectedSuccesses:
        for test, _ in result.failures + result.errors + result.skipped + result.expectedFailures:
            print("Fixture did not pass:", test.id(), file=sys.stderr)
        for test in result.unexpectedSuccesses:
            print("Unexpected success:", test.id(), file=sys.stderr)
        raise SystemExit(2)
    with Path(output).open("x", encoding="utf-8") as stream:
        json.dump({"raw": raw, "kept": kept, "fixtures": sorted(seen)}, stream)


if __name__ == "__main__":
    main()
