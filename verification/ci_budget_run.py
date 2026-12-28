"""Read one digest-bound box run and convert decimal seconds to microseconds."""
import hashlib
import json
import re
import subprocess
from decimal import Decimal, InvalidOperation
from pathlib import Path

from verification.ci_budget import BudgetError, _require, _unique

KIT = "VC_ME_BOX_TEST_KIT_v1_7"
ROOT = Path(__file__).resolve().parents[1]

# Release 6 only, by the Human Governor's approval of 28 Dec 2026 (capture AHS). It replaces landing A's case (YM5 and
# ZP), which ended when main moved. PC run r6c passed on the tree named here, and GitHub then found one test with an old
# expectation. Its timings may price the one landing whose only parent is that main and which differs from the measured
# tree in nothing but the files named here: prices only, never proof that a test passes. Once main moves, no candidate
# has this parent and the case cannot apply. Owed: remove it at the next change to this file.
PRICE_ONLY = {
    "parent": "b3a25d8997806d16cae42baf924fd48715a68048",
    "tree": "5ee177ea9d40070a3b124d0a09eda2a62448979a",
    "summary_sha256": "d88909ba132609def528810a2856713fedbcd77e71bdab35a6b6bae220f82b82",
    "timings_sha256": "a42f09bd8a9cce72b0af0b72a58bbd044728bed6678e49d522a4f52aec2e4c31",
    "paths": ("tests/test_constitution_import_shut.py", "verification/ci_budget_run.py",
              "verification/ci_budget_run_checks.py"),
}


def _file(path, expected):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise BudgetError("Cannot read box evidence") from exc
    _require(hashlib.sha256(raw).hexdigest() == expected, "Box evidence digest mismatch")
    return raw


def _object(raw):
    try:
        value = json.loads(raw, object_pairs_hook=_unique, parse_float=Decimal,
                           parse_int=Decimal, parse_constant=Decimal)
    except (ValueError, InvalidOperation, RecursionError) as exc:
        raise BudgetError("Unreadable or duplicate box JSON") from exc
    _require(isinstance(value, dict) and value, "Expected a nonempty box object")
    return value


def _seconds(value):
    _require(type(value) is Decimal and value.is_finite() and value >= 0,
             "Expected nonnegative finite seconds")
    if value == 0:
        return 1000
    # The producer prints millisecond durations. Reject sub-microsecond
    # precision rather than introducing a second rounding rule.
    _, digits, exponent = value.as_tuple()
    _require(len(digits) + exponent <= 18, "Duration exceeds conversion range")
    scale = exponent + 6
    if scale < 0:
        _require(not any(digits[scale:]), "Fractional microsecond")
        digits = digits[:scale]
        scale = 0
    return int("".join(map(str, digits))) * 10 ** scale


def _identity(summary, tree, digest):
    _require(summary.get("verdict") == "PASS", "Box verdict must be PASS")
    _require(summary.get("kit") == KIT, "Unexpected box kit")
    _require(isinstance(tree, str) and re.fullmatch("[0-9a-f]{40}", tree)
             and tree != "0" * 40, "Invalid verified candidate tree")
    _require(summary.get("candidate_tree") == tree, "Missing or different candidate tree")
    _require(summary.get("timings_sha256") == digest, "Run does not bind these timings")


def _git(*args):
    try:
        return subprocess.run(["git", "--no-replace-objects", "-C", str(ROOT), *args], check=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=60).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
        raise BudgetError("Price-only evidence refused: cannot read the commit from Git") from exc


def _facts():
    """From Git: the priced commit's tree, its parents and every path that differs from the measured tree."""
    return {
        "head_tree": _git("rev-parse", "--verify", "HEAD^{tree}").strip(),
        "parents": _git("rev-list", "--parents", "-n", "1", "HEAD").split()[1:],
        "changed": [name for name in _git("diff-tree", "-r", "--no-renames", "--name-only", "-z", PRICE_ONLY["tree"],
                                          "HEAD^{tree}").split("\0") if name],
    }


def _evidence_tree(summary, tree, timing_hash, summary_hash):
    """The tree the evidence must name: the candidate's own, or the measured one for the one price-only landing."""
    pinned = PRICE_ONLY["tree"]
    if summary.get("candidate_tree") != pinned or tree == pinned:
        return tree
    _require(summary_hash == PRICE_ONLY["summary_sha256"] and timing_hash == PRICE_ONLY["timings_sha256"],
             "Price-only evidence refused: not the two approved evidence files")
    facts = _facts()
    _require(facts["head_tree"] == tree, "Price-only evidence refused: the checkout is not the candidate tree")
    _require(facts["parents"] == [PRICE_ONLY["parent"]],
             "Price-only evidence refused: the candidate's only parent must be main " + PRICE_ONLY["parent"])
    extra = sorted(set(facts["changed"]) - set(PRICE_ONLY["paths"]))
    _require(not extra, "Price-only evidence refused: the candidate also differs in " + ", ".join(extra[:5]))
    print("Price-only evidence: timings measured on tree", pinned, "are used as prices for candidate tree",
          tree + ". They are not proof that any test passes.")
    return pinned


def _observations(data, counts, discovered):
    _require(isinstance(counts, dict) and type(counts.get("ran")) is Decimal
             and type(counts.get("listed")) is Decimal
             and counts["ran"] == counts["listed"] == len(data), "Incomplete box timings")
    times = {}
    for label, seconds in data.items():
        _require(re.fullmatch(r"tests\.test_[a-z0-9_]+\.\w+\.\w+", label), "Bad box test ID")
        name = label[6:]
        _require(name in discovered, "Box ID outside candidate discovery")
        times[name] = _seconds(seconds)
    return times


def measured(arguments, discovered, references):
    if not arguments:
        return None, 0
    _require(len(arguments) == 5 and all(arguments), "Supply both box files and both digests")
    tree, timing_path, timing_hash, summary_path, summary_hash = arguments
    summary = _object(_file(summary_path, summary_hash))
    _require(isinstance(tree, str) and re.fullmatch("[0-9a-f]{40}", tree) and tree != "0" * 40,
             "Invalid verified candidate tree")
    _identity(summary, _evidence_tree(summary, tree, timing_hash, summary_hash), timing_hash)
    data = _object(_file(timing_path, timing_hash))
    times = _observations(data, summary.get("tests"), discovered)
    positive = {name[6:].rsplit(".", 1)[0] for name, value in data.items() if value > 0}
    missing = sorted(set(references) - positive)
    _require(not missing, "Missing positive FQ observation: " + ", ".join(missing))
    return times, sum(value == 0 for value in data.values())
