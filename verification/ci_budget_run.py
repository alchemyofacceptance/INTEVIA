"""Read one digest-bound box run and convert decimal seconds to microseconds."""
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from verification.ci_budget import BudgetError, _require, _unique

KIT = "VC_ME_BOX_TEST_KIT_v1_7"  # A run on the Human Governor's PC.
SEAT_KIT = "INTEVIA_RUN_TESTS_v1_2"  # Existing seat evidence remains admissible.
SEAT_KIT_V3 = "INTEVIA_RUN_TESTS_v1_3"
JOINED_KIT = "INTEVIA_JOINED_TIMES_v1_0"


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
    _require(summary.get("kit") in (KIT, SEAT_KIT, SEAT_KIT_V3, JOINED_KIT), "Unexpected box kit")
    _require(isinstance(tree, str) and re.fullmatch("[0-9a-f]{40}", tree)
             and tree != "0" * 40, "Invalid verified candidate tree")
    _require(summary.get("candidate_tree") == tree, "Missing or different candidate tree")
    _require(summary.get("timings_sha256") == digest, "Run does not bind these timings")
    if summary.get("kit") == SEAT_KIT_V3:
        _require(summary.get("share") == "1/1", "A split timing share must be joined")
    if summary.get("kit") == JOINED_KIT:
        _joined_shares(summary, tree)


def _joined_shares(summary, tree):
    shares = summary.get("shares")
    _require(isinstance(shares, list) and 4 <= len(shares) <= 8,
             "Joined timing evidence must list four to eight shares")
    expected = {f"{k}/{len(shares)}" for k in range(1, len(shares) + 1)}
    found = set()
    for share in shares:
        _require(isinstance(share, dict) and share.get("verdict") == "PASS",
                 "Every joined share must have verdict PASS")
        _require(share.get("candidate_tree") == tree, "A joined share names a different candidate tree")
        label = share.get("share")
        _require(isinstance(label, str) and label in expected and label not in found,
                 "Joined share numbers are missing or repeated")
        found.add(label)
    _require(found == expected, "Joined share numbers are missing or repeated")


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
    _identity(summary, tree, timing_hash)
    data = _object(_file(timing_path, timing_hash))
    times = _observations(data, summary.get("tests"), discovered)
    positive = {name[6:].rsplit(".", 1)[0] for name, value in data.items() if value > 0}
    missing = sorted(set(references) - positive)
    _require(not missing, "Missing positive FQ observation: " + ", ".join(missing))
    return times, sum(value == 0 for value in data.values())
