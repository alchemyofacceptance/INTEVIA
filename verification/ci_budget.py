"""Price the kept CI methods against the approved legacy-weight budget."""
import json
import re


class BudgetError(ValueError):
    pass


def _require(condition, reason):
    if not condition:
        raise BudgetError(reason)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate JSON key: " + key)
        result[key] = value
    return result


def _read(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique)
    except (TypeError, ValueError) as exc:
        raise BudgetError("Unreadable budget input: " + str(exc)) from exc


def _shape(value, fields, label):
    _require(type(value) is dict and set(value) == set(fields.split()),
             "Wrong fields in " + label)


def _positive(value, label):
    _require(type(value) is int and value > 0, label + " must be a positive integer")
    return value


def _method(value):
    _require(isinstance(value, str) and re.fullmatch(r"test_[a-z0-9_]+\.\w+\.\w+", value),
             "Expected a canonical test ID: " + str(value))
    return value


def _policy(raw):
    p = _read(raw)
    _shape(p, "schema basis rulings reference_set hard_ms target_ms max_parts new_test_rule unmeasured_ms", "policy")
    _require(p["schema"] == "tar8.policy/1" and p["new_test_rule"] == "same_run_ratio",
             "Unknown budget policy or charging rule")
    for field in ("hard_ms", "target_ms", "max_parts", "unmeasured_ms"):
        _positive(p[field], field)
    _require(p["target_ms"] <= p["hard_ms"], "Target exceeds the hard budget")
    _require(p["max_parts"] <= 17, "Policy exceeds the seventeen-part limit")
    refs = p["reference_set"]
    _shape(refs, "ruling classes", "reference set")
    names = refs["classes"]
    _require(isinstance(refs["ruling"], str) and refs["ruling"].strip()
             and isinstance(names, list) and names
             and all(isinstance(n, str) and re.fullmatch(r"test_[a-z0-9_]+\.[^\W\d]\w*", n) for n in names)
             and len(set(names)) == len(names), "Invalid reference set")
    return p


def _inventory(raw):
    data = _read(raw)
    _shape(data, "schema basis source_commit source_run attempt parts tests", "timings")
    _require(data["schema"] == "tar8.timings/1" and data["basis"] == "legacy_weight",
             "Unknown timing schema or weight basis")
    commit = data["source_commit"]
    _require(isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit)
             and commit != "0" * 40, "Missing or malformed source commit")
    for key in ("source_run", "attempt", "parts"):
        _positive(data[key], key)
    _require(data["parts"] <= 17, "Invalid timing denominator")
    rows = data["tests"]
    _require(type(rows) is dict and rows, "Empty timing inventory")
    modules = {}
    for name, row in rows.items():
        module = _method(name).split(".", 1)[0]
        _shape(row, "part charge_ms", name)
        part = _positive(row["part"], name + " part")
        _require(part <= data["parts"], "Source part out of range: " + name)
        _require(modules.setdefault(module, part) == part, "Split source module: " + module)
        _positive(row["charge_ms"], name + " charge_ms")
    _require(len(set(modules.values())) == data["parts"], "Missing source part")
    return data


def _ratio(rows, times, new_ids):
    _require(type(times) is dict, "Supply one run of per-method microseconds")
    for name, duration in times.items():
        _positive(duration, _method(name) + " measured microseconds")
    controls = sorted(rows.keys() & times.keys())
    if not new_ids.intersection(times):
        return None
    _require(controls, "Measured new test needs a timed reference in the same run")
    return {
        "controls": controls,
        "ci_ms": sum(rows[name]["charge_ms"] for name in controls),
        "local_us": sum(times[name] for name in controls),
    }


def calculate(policy_json, timings_json, kept_ids, placements, parts, *, measured_us=None):
    policy = _policy(policy_json)
    source = _inventory(timings_json)
    _require(policy["basis"] == source["basis"], "Policy and timing weight basis differ")
    rows = source["tests"]
    _require(_positive(parts, "Candidate parts") <= policy["max_parts"],
             "Candidate exceeds the part limit")
    _require(type(kept_ids) in (list, tuple) and kept_ids, "No kept test IDs")
    ids = {_method(name) for name in kept_ids}
    _require(len(ids) == len(kept_ids), "Duplicate kept method")
    _require(type(placements) is dict, "Expected explicit module assignments")
    modules = {name.split(".", 1)[0] for name in ids}
    _require(modules == placements.keys(), "Missing or stale module assignment: "
             + ", ".join(sorted(map(str, modules ^ placements.keys()))))
    for module, part in placements.items():
        _require(_positive(part, module + " part") <= parts, "Part out of range: " + module)
    _require(len(set(placements.values())) == parts, "Empty candidate part")

    times = {} if measured_us is None else measured_us
    ratio = _ratio(rows, times, ids - rows.keys())
    charges = {}
    totals = {part: 0 for part in range(1, parts + 1)}
    by_part = {part: [] for part in totals}
    for name in sorted(ids):
        part = placements[name.split(".", 1)[0]]
        if name in rows:
            price, origin = rows[name]["charge_ms"], "inventory"
        elif name in times:
            denominator = ratio["local_us"]
            price = (times[name] * ratio["ci_ms"] + denominator - 1) // denominator
            origin = "same_run_ratio"
        else:
            price, origin = policy["unmeasured_ms"], "unmeasured"
        charges[name] = {"part": part, "charge_ms": price, "origin": origin}
        totals[part] += price
        by_part[part].append(name)

    hard = [k for k, ms in totals.items() if ms > policy["hard_ms"]]
    target = [k for k, ms in totals.items() if ms > policy["target_ms"]]
    suite_ms = sum(totals.values())
    capacity = policy["max_parts"] * policy["target_ms"]
    largest = {
        k: sorted(names, key=lambda name: -charges[name]["charge_ms"])[:5]
        for k, names in by_part.items()
    }
    return {
        "source": {key: value for key, value in source.items() if key != "tests"},
        "charges": charges, "totals_ms": totals, "largest_ids": largest, "ratio": ratio,
        "hard_exceeded": hard, "target_exceeded": target, "suite_ms": suite_ms,
        "capacity_ms": capacity, "capacity_exceeded": suite_ms > capacity,
        "needs_resplit": bool(target),
        "removed_ids": sorted(rows.keys() - ids),
    }
