"""CI scope for the S015 step: the test modules left out of CI, and the split of the rest into parts.

The Human Governor ruled on 1 Dec 2026 that no CI run may take more than an hour (target under 45 minutes), and
that front-end pages and journeys, which his use-case testing in Alpha covers, leave CI (groups A and B in
ci_scope.json). Excluded modules stay in tests/ because kept modules import helpers from them; they are only left
out of the S015 step's collection and run.

Within an excluded module, the methods listed in "retained" stay in CI: GPT Astra's essential-coverage check of
1 Dec 2026 named them as hidden-risk claims (authority, privacy and disclosure, record integrity, migrations and
database guards, escaping) that no kept test proves.

Membership is decided before placement. "assign" places kept modules. In version 2, "assign_retained" places
only the listed methods of an excluded module together. Unassigned modules use their stable name hash, so new
files are included. Collection and execution share this selection.

The selection applies only when INTEVIA_CI_SCOPE is "1" (set by the route for its S015 step). INTEVIA_S015_PART,
"k/N", picks one part; without it, every kept module runs.
"""
import hashlib
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
SCOPE_FILE = os.path.join(HERE, "ci_scope.json")
SCOPE_ENV = "INTEVIA_CI_SCOPE"
PART_ENV = "INTEVIA_S015_PART"
MODULE_NAME = re.compile(r"test_[a-z0-9_]+")
PART_VALUE = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")


class ScopeError(ValueError):
    pass


def load_scope(path=SCOPE_FILE):
    """Read ci_scope.json and refuse anything that is not exactly the declared shape."""
    with open(path, encoding="utf-8") as handle:
        scope = json.load(handle)
    required = {"version", "rulings", "groups", "parts", "timing_source", "excluded", "retained", "assign"}
    if not isinstance(scope, dict) or type(scope.get("version")) is not int or scope["version"] not in (1, 2):
        raise ScopeError("ci_scope.json must declare version 1 or 2.")
    if scope["version"] == 2:
        required.add("assign_retained")
    if set(scope) != required:
        raise ScopeError("ci_scope.json does not have the declared keys for version %d." % scope["version"])
    parts = scope["parts"]
    if not isinstance(parts, int) or isinstance(parts, bool) or not 1 <= parts <= 12:
        raise ScopeError("ci_scope.json parts must be a whole number from 1 to 12")
    groups = scope["groups"]
    if not isinstance(groups, dict) or not groups:
        raise ScopeError("ci_scope.json groups must name each exclusion group")
    for name, group in scope["excluded"].items():
        if not MODULE_NAME.fullmatch(name) or group not in groups:
            raise ScopeError("excluded module %r is malformed or names an unknown group" % name)
    retained = scope["retained"]
    if not isinstance(retained, list) or len(set(retained)) != len(retained):
        raise ScopeError("ci_scope.json retained must be a list of distinct test ids")
    for test_id in retained:
        if not isinstance(test_id, str) or module_of(test_id) not in scope["excluded"] or test_id.count(".") != 2:
            raise ScopeError("retained test %r is not module.Class.method in an excluded module" % (test_id,))
    for name, part in scope["assign"].items():
        if not MODULE_NAME.fullmatch(name) or not isinstance(part, int) or isinstance(part, bool) or not 1 <= part <= parts:
            raise ScopeError("assigned module %r is malformed or names a part outside 1..%d" % (name, parts))
        if name in scope["excluded"]:
            raise ScopeError("module %r is both excluded and assigned" % name)
    placements = scope.get("assign_retained", {})
    if not isinstance(placements, dict):
        raise ScopeError("ci_scope.json assign_retained must map excluded modules to part numbers.")
    retained_modules = {module_of(test_id) for test_id in retained}
    for name, part in placements.items():
        if name not in retained_modules:
            raise ScopeError("Module %r must be excluded and have a retained test before placement." % name)
        if type(part) is not int or not 1 <= part <= parts:
            raise ScopeError("Retained module %r needs a whole part number from 1 to %d." % (name, parts))
    return scope


def canonical(test_id):
    """A collected id without the tests. prefix, so both spellings of one method compare equal."""
    return test_id[len("tests."):] if test_id.startswith("tests.") else test_id


def in_ci(test_id, scope, retained):
    return module_of(test_id) not in scope["excluded"] or canonical(test_id) in retained


def module_of(test_id):
    """The test module of a collected test id, with or without the tests. prefix."""
    parts = test_id.split(".")
    return parts[1] if parts[0] == "tests" and len(parts) > 1 else parts[0]


def part_of(module, scope):
    assigned = scope["assign"].get(module)
    if assigned is None:
        assigned = scope.get("assign_retained", {}).get(module)
    if assigned is not None:
        return assigned
    return int(hashlib.sha256(module.encode("utf-8")).hexdigest(), 16) % scope["parts"] + 1


def parse_part(value, scope):
    """Read "k/N"; N must equal the declared number of parts."""
    match = PART_VALUE.fullmatch(value or "")
    if not match:
        raise ScopeError("%s must be k/N, got %r" % (PART_ENV, value))
    part, total = int(match.group(1)), int(match.group(2))
    if total != scope["parts"] or not 1 <= part <= total:
        raise ScopeError("%s=%s does not match the declared %d parts" % (PART_ENV, value, scope["parts"]))
    return part


def digest(ids):
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()


def select(ids, environ=None):
    """Return (selected ids, record). Without the scope switch, every id is returned and the record is None."""
    environ = os.environ if environ is None else environ
    if environ.get(SCOPE_ENV) != "1":
        return list(ids), None
    scope = load_scope()
    retained = set(scope["retained"])
    # Fable's CI1H review M1: a retained method that matches no collected test must stop the run, so a renamed or
    # moved method cannot leave CI with a green check.
    missing = sorted(retained - {canonical(test_id) for test_id in ids})
    if missing:
        raise ScopeError("%d retained test(s) match no collected test (first: %s)" % (len(missing), missing[0]))
    kept = [test_id for test_id in ids if in_ci(test_id, scope, retained)]
    raw = environ.get(PART_ENV)
    part = parse_part(raw, scope) if raw else None
    selected = kept if part is None else [t for t in kept if part_of(module_of(t), scope) == part]
    record = {
        "part": "%d/%d" % (part, scope["parts"]) if part else None,
        "excluded_modules": sorted(scope["excluded"]),
        "excluded_count": len(ids) - len(kept),
        "retained_count": sum(1 for t in kept if module_of(t) in scope["excluded"]),
        "discovered_ids": list(ids),
        "kept_count": len(kept),
        "kept_digest": digest(kept),
        "kept_ids": kept,
        "selected_count": len(selected),
        "selected_digest": digest(selected),
    }
    return selected, record
