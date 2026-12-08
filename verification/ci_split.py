"""Propose a matched scope and workflow from a reviewed timing inventory."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from verification import ci_scope
from verification.ci_budget import BudgetError, _inventory, _policy, _read, _require, calculate

HEADROOM_MS = 60000
FLOW = ".github/workflows/s015-verification.yml"
MATRIX = re.compile(r"^( +part: *)\[([0-9, ]+)\] *$", re.M)
DENOM = re.compile(r"^( +INTEVIA_S015_PART: *\$\{\{ matrix\.part \}\}/)([0-9]+) *$", re.M)


def workflow(text, before, after):
    matrices = MATRIX.findall(text)
    totals = DENOM.findall(text)
    _require(len(matrices) == 1 and [int(k) for k in matrices[0][1].split(",")] == list(range(1, before + 1)),
             "Expected one matrix matching ci_scope.json")
    _require(len(totals) == 1 and totals[0][1] == str(before), "Workflow denominator differs from ci_scope.json")
    if before == after:
        return text
    value = MATRIX.sub(lambda m: m[1] + str(list(range(1, after + 1))), text)
    return DENOM.sub(lambda m: m[1] + str(after), value)


def lpt(weights, previous, count, ceiling, stable):
    loads = {i: 0 for i in range(1, count + 1)}
    placed = {}
    pending = []
    for name in sorted(weights, key=lambda key: (-weights[key], key)):
        old = previous[name]
        if stable and loads[old] + weights[name] <= ceiling:
            placed[name] = old
            loads[old] += weights[name]
        else:
            pending.append(name)
    for name in pending:
        part = min(loads, key=lambda i: (loads[i], i != previous[name], i))
        loads[part] += weights[name]
        placed[name] = part
    return placed, loads


def choose(weights, previous, current, policy, reserve=HEADROOM_MS):
    target, maximum = policy["target_ms"], policy["max_parts"]
    ceiling = max(0, target - reserve)
    heavy = sorted((k, ms) for k, ms in weights.items() if ms > target)
    if heavy:
        raise BudgetError(f"Work inside each oversized module before splitting: {heavy}. "
                          f"Target {target} ms. Hard excess {[k for k, ms in heavy if ms > policy['hard_ms']]}")
    old = {i: 0 for i in range(1, current + 1)}
    for name, ms in weights.items():
        old[previous[name]] += ms
    # Interim trigger until the capability pilot. Reserve guides packing only after a breach.
    if max(old.values()) <= target:
        return previous, old, "keep"
    fallback = None
    best = None
    review = None
    for count in range(current, min(maximum, len(weights)) + 1):
        candidates = []
        for stable in (True, False):
            placed, loads = lpt(weights, previous, count, ceiling, stable)
            if not min(loads.values()):
                continue
            peak = max(loads.values())
            if best is None or peak < best:
                best = peak
                review = dict(parts=count, totals_ms=loads, moves={
                    k: placed[k] for k in sorted(placed) if previous[k] != placed[k]
                })
            method = "seeded LPT" if stable else "full LPT"
            if peak <= target:
                score = (sum(placed[k] != previous[k] for k in placed), peak, sorted(placed.items()))
                candidates.append((score, placed, loads, method))
        # Compare stable and full attempts at this N. Preserve seeded order on a complete tie.
        for score, placed, loads, method in sorted(candidates, key=lambda entry: entry[0]):
            if score[1] <= ceiling:
                return placed, loads, method
            if fallback is None:
                fallback = placed, loads, method + " without full reserve"
    if fallback is not None:
        return fallback
    raise BudgetError(f"No LPT placement at target {target} ms through {maximum} parts. "
                      f"Best peak {best} ms. Hard limit {policy['hard_ms']} ms. "
                      f"Suite {sum(weights.values())} ms of {maximum * target}. "
                      f"Hard excess: {best is not None and best > policy['hard_ms']}. "
                      f"Review packing and capacity. Best trial for manual review only: {review}")


def plan(scope, raw_prices, raw_policy, text):
    policy = _policy(raw_policy)
    source = _inventory(raw_prices)
    rows = source["tests"]
    normal, retained = scope["assign"], scope["assign_retained"]
    _require(not normal.keys() & retained.keys(), "Overlapping placement maps")
    previous = normal | retained
    current = scope["parts"]
    kept = set(scope["retained"])
    _require({k for k in rows if ci_scope.module_of(k) in scope["excluded"]} == kept
             and set(retained) == {ci_scope.module_of(k) for k in kept}, "Retained inventory or map differs")
    calculate(raw_policy, raw_prices, list(rows), previous, current)
    weights = Counter()
    for name, row in rows.items():
        weights[ci_scope.module_of(name)] += row["charge_ms"]
    placed, loads, method = choose(weights, previous, current, policy)
    count = len(loads)
    actual = calculate(raw_policy, raw_prices, list(rows), placed, count)
    _require(actual["totals_ms"] == loads and not actual["target_exceeded"]
             and not actual["hard_exceeded"] and not actual["capacity_exceeded"], "Repriced split failed")
    new = dict(scope, parts=count, assign={k: placed[k] for k in normal},
               assign_retained={k: placed[k] for k in retained})
    moves = {k: [previous[k], placed[k]] for k in sorted(placed) if previous[k] != placed[k]}
    if moves or count != current:
        new["timing_source"] = (f"main {source['source_commit']} run {source['source_run']} attempt "
                                f"{source['attempt']}, legacy_weight ms, {method}, {count} parts")
    report = dict(source=actual["source"], method=method, tests=len(rows), modules=len(placed), parts=count,
                  moved=moves, totals_ms=loads, suite_ms=actual["suite_ms"], peak_ms=max(loads.values()),
                  planned_reserve_ms=HEADROOM_MS, headroom_ms=policy["target_ms"] - max(loads.values()),
                  hard_exceeded=actual["hard_exceeded"], target_exceeded=actual["target_exceeded"])
    return new, workflow(text, current, count), report


def encoded(data):
    return (json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new proposal folder outside the checkout")
    dest = parser.parse_args().output.resolve()
    here = Path(__file__).resolve().parent
    _require(not dest.is_relative_to(here.parent) and not dest.exists(), "Use a fresh folder outside the checkout")
    scope_path = here / "ci_scope.json"
    scope = ci_scope.load_scope(scope_path)
    _require(scope == _read(scope_path.read_bytes()), "Scope changed during read")
    candidate, text, report = plan(scope, (here / "ci_timings.json").read_bytes(),
                                   (here / "ci_budget_policy.json").read_bytes(),
                                   (here.parent / FLOW).read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        root = Path(temp) / "proposal"
        scope_out, flow_out = root / "verification/ci_scope.json", root / FLOW
        scope_out.parent.mkdir(parents=True)
        flow_out.parent.mkdir(parents=True)
        scope_out.write_bytes(encoded(candidate))
        flow_out.write_bytes(text.encode())
        (root / "SPLIT.json").write_bytes(encoded(report))
        _require(ci_scope.load_scope(scope_out) == candidate and flow_out.read_bytes() == text.encode(),
                 "Split read-back differs")
        workflow(text, candidate["parts"], candidate["parts"])
        _require(not dest.exists(), "Proposal destination appeared during generation")
        root.rename(dest)
    print("Proposal only", dest, report["method"], "totals ms", report["totals_ms"],
          "headroom ms", report["headroom_ms"])
    if report["method"].endswith("without full reserve"):
        print("Repacked within target but could not reach the planning reserve. Review before landing.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Split refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
