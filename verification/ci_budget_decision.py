"""Decide the FU 2 CI budget from a verified base and the full kept roster."""
import hashlib
import re

from verification.ci_budget import BudgetError, _inventory, _policy, _require, calculate


def _base_file(read_blob, base, path):
    try:
        record = read_blob(base, path)
    except (OSError, KeyError) as exc:
        raise BudgetError("Cannot read budget evidence: " + path) from exc
    _require(type(record) is tuple and len(record) == 3, "Malformed base record")
    resolved, name, raw = record
    _require(resolved == base and name == path, "Wrong budget base or path")
    _require(type(raw) is bytes and raw, "Expected raw budget bytes: " + path)
    return raw


def decide_ci(expected_base, read_blob, kept_ids, placements, parts):
    """Decide the budget only. Any exception means no PASS.

    The caller proves expected_base is on main and comes from the event:
    the PR base commit or main's previous head on push. PRs can target
    other branches. Load this decision, calculator and policy reader from
    the base outside the candidate import path. read_blob reads regular
    Git blobs at that commit, never working files. Raise OSError or
    KeyError for absence and translate other Git read failures to OSError.

    Supply the candidate's raw kept_ids in discovery order, placements
    and parts. All three are untrusted until bound to this run and checked
    against every part. Only the top-level verdict decides this budget.
    """
    _require(type(expected_base) is str and re.fullmatch("[0-9a-f]{40}", expected_base)
             and expected_base != "0" * 40, "Invalid budget base")
    policy_raw = _base_file(read_blob, expected_base, "verification/ci_budget_policy.json")
    timings_raw = _base_file(read_blob, expected_base, "verification/ci_timings.json")
    policy = _policy(policy_raw)
    _require(type(kept_ids) in (list, tuple) and all(type(n) is str for n in kept_ids),
             "Expected raw kept IDs")
    canonical = [n.removeprefix("tests.") for n in kept_ids]
    projected = calculate(policy_raw, timings_raw, canonical, placements, parts)
    source = _inventory(timings_raw)
    removed = {k: 0 for k in range(1, source["parts"] + 1)}
    for name in projected["removed_ids"]:
        prior = source["tests"][name]
        removed[prior["part"]] += prior["charge_ms"]
    priced = dict.fromkeys(projected["totals_ms"], 0)
    fallback = {part: [] for part in priced}
    leaders = {part: [] for part in priced}
    charges = projected["charges"]
    for name, row in charges.items():
        part = row["part"]
        if row["origin"] == "inventory":
            priced[part] += row["charge_ms"]
            leaders[part].append(name)
        else:
            _require(row["origin"] == "unmeasured", "Unexpected CI charge origin")
            fallback[part].append(name)

    target = [k for k, ms in priced.items() if ms > policy["target_ms"]]
    hard = [k for k, ms in priced.items() if ms > policy["hard_ms"]]
    total = sum(priced.values())
    capacity = projected["capacity_ms"]
    over = total > capacity
    return {
        "schema": "tar8.ci-decision/1",
        "base": expected_base,
        "policy_sha256": hashlib.sha256(policy_raw).hexdigest(),
        "timings_sha256": hashlib.sha256(timings_raw).hexdigest(),
        "parts": parts,
        "roster": {"kept_count": len(kept_ids),
                   "kept_digest": hashlib.sha256("\n".join(kept_ids).encode("utf-8")).hexdigest()},
        "removed_ms_by_base_part": removed,
        "limits": {k: policy[k] for k in ("target_ms", "hard_ms", "max_parts", "unmeasured_ms")},
        "priced": {
            "totals_ms": priced, "suite_ms": total, "capacity_ms": capacity,
            "target_exceeded": target, "hard_exceeded": hard, "capacity_exceeded": over,
            "largest_ids": {
                k: sorted(names, key=lambda n: -charges[n]["charge_ms"])[:5]
                for k, names in leaders.items()
            },
        },
        "fallback": {
            "ids_by_part": fallback,
            "count_by_part": {k: len(names) for k, names in fallback.items()},
            "totals_ms": {k: projected["totals_ms"][k] - priced[k] for k in priced},
            "count": sum(map(len, fallback.values())),
            "suite_ms": projected["suite_ms"] - total,
        },
        "projected": projected,
        "verdict": "FAIL" if hard or over else "PASS",
    }
