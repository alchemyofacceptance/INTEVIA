"""Collect the real S015 roster and enforce the pre-push budget."""
import os
import re
import secrets
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

from verification import ci_scope as selector
from verification.ci_budget import BudgetError, _policy, _read, _require, calculate
from verification.ci_budget_run import measured

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "verification"


def error_tail(raw, env):
    text = raw.decode("utf-8", "replace")
    for key, value in env.items():
        if len(value) >= 8 and re.search(r"PASS|TOKEN|SECRET|CREDENTIAL|KEY|AUTH|COOKIE|DATABASE_URL", key, re.I):
            text = text.replace(value, "[redacted]")
    for line in text.splitlines()[-40:]:
        if re.search(r"(?i)(?:password|passwd|secret|token|api[_-]?key|authorization)\s*=", line):
            line = "[sensitive diagnostic withheld]"
        print(line[:500], file=sys.stderr)


def discover():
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
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "collection.json"
        child = subprocess.run(
            [sys.executable, "-I", "-B", "-c",
             "import sys, os; sys.path.insert(0, os.path.abspath('tests'))\n" + route.COLLECT,
             "discover", str(output), route.S015_PATTERN],
            check=False, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, capture_output=True,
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
    _require(not (target or hard or suite), "Budget exceeded. Review split and suite capacity")


def report_zeros(count):
    print(f"Calibration: {count} printed zero(s) raised to 1000 microseconds")


def main():
    scope = selector.load_scope()
    _require(_read(Path(selector.SCOPE_FILE).read_bytes()) == scope, "Scope changed")
    matrix((ROOT / ".github/workflows/s015-verification.yml").read_text(encoding="utf-8"),
           scope["parts"])
    raw, collected = discover()
    kept, placements, parts = roster(raw, collected, scope)
    policy = (HERE / "ci_budget_policy.json").read_bytes()
    config = _policy(policy)
    times, raised = measured(sys.argv[1:], {selector.canonical(n) for n in raw},
                             config["reference_set"]["classes"])
    if times is not None:
        report_zeros(raised)
    result = calculate(policy, (HERE / "ci_timings.json").read_bytes(), kept, placements, parts,
                       measured_us=times)
    if result["ratio"]:
        ratio = result["ratio"]
        print("Calibration:", ratio["ci_ms"], "CI ms over", ratio["local_us"], "local us",
              "controls", len(ratio["controls"]))
    print("Unmeasured:", sum(c["origin"] == "unmeasured" for c in result["charges"].values()), "at", config["unmeasured_ms"], "ms each. Removed IDs:", result["removed_ids"])
    report(result)
    print("TAR8_BUDGET_PASS")


if __name__ == "__main__":
    try:
        main()
    except (BudgetError, selector.ScopeError) as error:
        error_tail(("Budget refusal: " + str(error)).encode(), os.environ)
        sys.exit(1)
    except Exception:
        error_tail(traceback.format_exc().encode(), os.environ)
        sys.exit(1)
