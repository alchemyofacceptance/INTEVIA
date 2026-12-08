"""Collect the real S015 roster and enforce the pre-push budget."""
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from verification import ci_scope as selector
from verification.push_kit import commit_push_unit as kit
from verification.push_kit.commit_push_unit import CLEANUP_SECONDS, DISCOVERY_SECONDS, error_tail, run_child
from verification.ci_budget import BudgetError, _policy, _read, _require, calculate
from verification.ci_budget_run import measured

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "verification"


def _collect(command, env, outer_deadline):
    deadline = time.monotonic() + DISCOVERY_SECONDS
    if outer_deadline is not None:
        deadline = min(deadline, outer_deadline - CLEANUP_SECONDS)
    try:
        return run_child(command, deadline, nested=outer_deadline is not None, cwd=ROOT, env=env)
    except subprocess.TimeoutExpired as exc:
        error_tail(exc.stderr or b"", env)
        raise BudgetError("Discovery deadline expired. Nothing pushed. Check the environment and retry.") from None


def discover(outer_deadline=None, scratch=None):
    from verification import route

    nonce = secrets.token_hex(12)
    env = dict(os.environ)
    env.pop(selector.PART_ENV, None)
    env.update(
        DJANGO_SETTINGS_MODULE="intevia.test_settings",
        INTEVIA_S015_TEST_ROUTE=route.ROUTE,
        INTEVIA_DATABASE_ENGINE="postgresql",
        INTEVIA_POSTGRES_DB="postgres",
        INTEVIA_POSTGRES_USER="collection_only",
        INTEVIA_POSTGRES_PASSWORD=secrets.token_hex(24),
        INTEVIA_POSTGRES_HOST="127.0.0.1",
        INTEVIA_POSTGRES_PORT="1",
        INTEVIA_POSTGRES_TEST_DB="test_intevia_living_organism_" + nonce,
        VERIFICATION_RUN_NONCE=nonce,
        INTEVIA_CI_SCOPE="1",
    )
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        output = Path(tmp) / "collection.json"
        child = _collect(
            [sys.executable, "-I", "-B", "-c",
             "import sys, os; sys.path.insert(0, os.path.abspath('tests'))\n" + route.COLLECT,
             "discover", str(output), route.S015_PATTERN],
            env, outer_deadline,
        )
        if child.returncode:
            error_tail(child.stderr, env)
            raise BudgetError("S015 discovery failed")
        record = _read(output.read_bytes())
    _require(record["run_nonce"] == nonce and record["mode"] == "discover"
             and record["args"] == [route.S015_PATTERN], "Wrong collection identity")
    if record["failed_loads"]:
        error_tail(child.stderr, env)
        raise BudgetError("Failed test imports: " + ", ".join(record["failed_loads"][:10]))
    _require(record["count"] == len(record["ids"])
             and record["count"] > 0, "Incomplete discovery")
    for key, value in route.blocking_collection_facts(record["facts"]).items():
        _require(value == [], "Collection guard failed: " + key)
    return record["ci_scope"]["discovered_ids"], record["ids"]


def roster(raw, collected, scope):
    ids = [selector.canonical(name) for name in raw]
    _require(len(set(ids)) == len(ids), "Duplicate canonical ID")
    normal = scope["assign"]
    retained = scope.get("assign_retained", {})
    _require(not normal.keys() & retained.keys(), "Overlapping placement maps")
    _require(set(retained) == {selector.module_of(n) for n in scope["retained"]},
             "Missing or stale retained placement")
    placements = {**normal, **retained}
    env = {selector.SCOPE_ENV: "1"}
    kept, _ = selector.select(raw, env)
    _require(kept == collected, "Discovery and selector disagree")
    modules = {selector.module_of(name) for name in kept}
    _require(modules == placements.keys(), "Missing or stale explicit placement: "
             + ", ".join(sorted(modules ^ placements.keys())))
    parts = scope["parts"]
    for part in range(1, parts + 1):
        env[selector.PART_ENV] = f"{part}/{parts}"
        selected, _ = selector.select(raw, env)
        expected = [n for n in kept if placements[selector.module_of(n)] == part]
        _require(selected == expected, f"Selector mismatch for part {part}")
    return [selector.canonical(name) for name in kept], placements, parts


def matrix(text, parts):
    rows = re.findall(r"^ +part: *\[([0-9, ]+)\] *$", text, re.MULTILINE)
    totals = re.findall(r"^ +INTEVIA_S015_PART: *\$\{\{ matrix\.part \}\}/(\d+) *$", text, re.MULTILINE)
    _require(len(rows) == 1 and [int(k) for k in rows[0].split(",")] == list(range(1, parts + 1)),
             "Workflow matrix differs from scope")
    _require(totals == [str(parts)], "Workflow denominator differs from scope")


def report(result):
    hard = result["hard_exceeded"]
    target = result["target_exceeded"]
    suite = result["capacity_exceeded"]
    print(f"Suite {result['suite_ms']}/{result['capacity_ms']} ms, "
          f"target exceeded {target}, hard exceeded {hard}, suite exceeded {suite}")
    for part, total in result["totals_ms"].items():
        leaders = result["largest_ids"][part]
        detail = ", ".join(f"{n}={result['charges'][n]['charge_ms']}" for n in leaders)
        print(f"Part {part}: {total} ms. Largest (ms): {detail}")
    if target:
        print(f"WARNING target exceeded in parts {target}. Review capability at unit P0.")
    _require(not (hard or suite), f"Budget exceeded. Hard parts {hard}, capacity exceeded {suite}, "
             f"suite {result['suite_ms']}/{result['capacity_ms']} ms. Nothing pushed.")


def report_zeros(count):
    print(f"Calibration: {count} printed zero(s) raised to 1000 microseconds")


def _admission(identity, result, policy, inventory, scope_raw, collected, parts, references, args, raised, times, discovery_seconds):
    overlap = result["ratio"]
    if times is not None and overlap is None:
        # No measured addition needed conversion. Still retain the observed overlap.
        rows = _read(inventory)["tests"]
        controls = sorted(rows.keys() & times.keys())
        overlap = {"controls": controls, "ci_ms": sum(rows[n]["charge_ms"] for n in controls),
                   "local_us": sum(times[n] for n in controls)}
    source = _read(inventory)
    removed = {p: 0 for p in range(1, source["parts"] + 1)}
    for name in result["removed_ids"]:
        row = source["tests"][name]
        removed[row["part"]] += row["charge_ms"]
    if overlap is not None:
        overlap = {"count": len(overlap["controls"]), "ci_ms": overlap["ci_ms"], "local_us": overlap["local_us"]}
    return {
        "discovery_seconds": discovery_seconds,
        "removed_ids": result["removed_ids"], "removed_ms_by_base_part": removed,
        "measured_ms": {n: c["charge_ms"] for n, c in result["charges"].items() if c["origin"] == "same_run_ratio"},
        "schema": "tar8.push/1", "identity": identity,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in (
            ("policy", policy), ("inventory", inventory), ("scope", scope_raw),
            ("gate", Path(__file__).read_bytes()), ("kit", Path(kit.__file__).read_bytes()))},
        "source": result["source"], "parts": parts,
        "roster": {"kept_count": len(collected), "kept_digest": selector.digest(collected)},
        "references": references if args else [],
        "overlap": overlap, "raised_zeros": raised,
        "evidence": {"timings": args[2], "summary": args[4]} if args else None,
        "fallback_ids": [n for n, c in result["charges"].items() if c["origin"] == "unmeasured"],
        "totals_ms": result["totals_ms"], "suite_ms": result["suite_ms"],
        "capacity_ms": result["capacity_ms"], "target_exceeded": result["target_exceeded"],
        "hard_exceeded": result["hard_exceeded"], "capacity_exceeded": result["capacity_exceeded"],
        "result": "REFUSED" if result["hard_exceeded"] or result["capacity_exceeded"] else "PASS",
    }


def main():
    args = sys.argv[1:]
    context = None
    if args[:1] == ["--admission"]:
        context = _read(args[1])
        deadline = time.monotonic() + context["remaining_seconds"]
        args = args[2:]
    scope = selector.load_scope()
    scope_raw = Path(selector.SCOPE_FILE).read_bytes()
    _require(_read(scope_raw) == scope, "Scope changed")
    matrix((ROOT / ".github/workflows/s015-verification.yml").read_text(encoding="utf-8"),
           scope["parts"])
    started = time.monotonic()
    raw, collected = discover(deadline, str(Path(context["output"]).parent)) if context else discover()
    discovery_seconds = time.monotonic() - started
    kept, placements, parts = roster(raw, collected, scope)
    policy = (HERE / "ci_budget_policy.json").read_bytes()
    config = _policy(policy)
    times, raised = measured(args, {selector.canonical(n) for n in raw},
                             config["reference_set"]["classes"])
    if times is not None:
        report_zeros(raised)
    inventory = (HERE / "ci_timings.json").read_bytes()
    result = calculate(policy, inventory, kept, placements, parts,
                       measured_us=times)
    if result["ratio"]:
        ratio = result["ratio"]
        print("Calibration:", ratio["ci_ms"], "CI ms over", ratio["local_us"], "local us",
              "controls", len(ratio["controls"]))
    print("Unmeasured:", sum(c["origin"] == "unmeasured" for c in result["charges"].values()), "at", config["unmeasured_ms"], "ms each. Removed IDs:", result["removed_ids"])
    if context:
        decision = _admission(context["identity"], result, policy, inventory, scope_raw, collected,
                              parts, config["reference_set"]["classes"], args, raised, times, discovery_seconds)
        with Path(context["output"]).open("x", encoding="ascii") as stream:
            json.dump(decision, stream, sort_keys=True)
    report(result)
    print("TAR8_BUDGET_PASS")


if __name__ == "__main__":
    try:
        main()
    # stderr is the sole human-readable budget refusal channel.
    except (BudgetError, selector.ScopeError) as error:
        error_tail(("Budget refusal: " + str(error)).encode(), os.environ)
        sys.exit(1)
    except Exception:
        error_tail(traceback.format_exc().encode(), os.environ)
        sys.exit(1)
