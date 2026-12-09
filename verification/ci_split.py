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

from verification import ci_scope, ci_capability
import hashlib
from verification.ci_budget import BudgetError, _inventory, _policy, _read, _require, calculate

POST_BREACH_AIM_MS = 60000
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
        if stable and old in loads and loads[old] + weights[name] <= ceiling:
            placed[name] = old
            loads[old] += weights[name]
        else:
            pending.append(name)
    for name in pending:
        part = min(loads, key=lambda i: (loads[i], i != previous[name], i))
        loads[part] += weights[name]
        placed[name] = part
    return placed, loads


def hard_fit(weights, previous, current, maximum, hard):
    oversized = sorted(k for k, value in weights.items() if value > hard)
    _require(not oversized, f"Indivisible modules over hard limit {hard} ms: {oversized}")
    limit = min(maximum, len(weights))
    for n in range(current, limit + 1):
        for seeded in (True, False):
            mapping, loads = lpt(weights, previous, n, hard, seeded)
            if min(loads.values()) and max(loads.values()) <= hard:
                return mapping, loads, "hard-limit recovery LPT"
    # An assignment using fewer bins can be split into nonempty bins up to limit.
    # Exhaust distinct load states at that limit. Equivalent bins need only one trial.
    names = sorted(weights, key=lambda k: (-weights[k], k))
    stack = [(0, (0,) * limit, ())]
    visited = set()
    while stack:
        index, bins, chosen = stack.pop()
        key = (index, tuple(sorted(bins)))
        if key in visited:
            continue
        visited.add(key)
        if index == len(names):
            return dict(zip(names, chosen)), dict(enumerate(bins, 1)), "hard-limit recovery exact"
        name = names[index]
        seen = set()
        for j in sorted(range(limit), key=lambda j: (bins[j], j + 1 == previous[name], -j)):
            load = bins[j]
            if load in seen or load + weights[name] > hard:
                continue
            if load and bins.count(0) == len(names) - index:
                continue
            seen.add(load)
            updated = bins[:j] + (load + weights[name],) + bins[j + 1:]
            stack.append((index + 1, updated, chosen + (j + 1,)))
    raise BudgetError(f"No nonempty module placement fits hard limit {hard} ms through {maximum} parts")


def choose(weights, previous, current, policy, reserve=POST_BREACH_AIM_MS, *, breach=False):
    old = Counter()
    for name, value in weights.items():
        old[previous[name]] += value
    total = sum(weights.values())
    capacity = policy["max_parts"] * policy["target_ms"]
    if total > capacity:
        raise BudgetError(f"Pack trigger: suite {total} ms exceeds capacity {capacity} ms. "
                          f"Redistribution through {policy['max_parts']} parts cannot reduce the sum.")
    hard = max(old.values()) > policy["hard_ms"]
    try:
        return ranked(weights, previous, current, policy, reserve, breach=breach or hard)
    except BudgetError:
        if not hard:
            raise
        return hard_fit(weights, previous, current, policy["max_parts"], policy["hard_ms"])


def ranked(weights, previous, current, policy, reserve, *, breach):
    target, maximum = policy["target_ms"], policy["max_parts"]
    ceiling = max(0, target - reserve)
    old = {i: 0 for i in range(1, current + 1)}
    for name, ms in weights.items():
        old[previous[name]] += ms
    previous_peak = max(old.values())
    if not breach:
        return previous, old, "keep"
    ceiling = min(ceiling, previous_peak - 1)
    heavy = sorted((k, ms) for k, ms in weights.items() if ms > target)
    if heavy:
        raise BudgetError(f"Work inside each oversized module before splitting: {heavy}. "
                          f"Target {target} ms. Hard excess {[k for k, ms in heavy if ms > policy['hard_ms']]}")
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
            if peak <= target and peak < previous_peak:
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
    if previous_peak <= target:
        return previous, old, "keep: no tighter LPT placement found, review clocks"
    raise BudgetError(f"No LPT placement at target {target} ms through {maximum} parts. "
                      f"Best peak {best} ms. Hard limit {policy['hard_ms']} ms. "
                      f"Suite {sum(weights.values())} ms of {maximum * target}. "
                      f"Hard excess: {best is not None and best > policy['hard_ms']}. "
                      f"Review packing and capacity. Best trial for manual review only: {review}")


def should_pack(evidence):
    if not evidence:
        return False
    return any((evidence["attempt"]["n"] if key == "L2" else evidence["n"]) >= ci_capability.MIN_RUNS
               for key in evidence["breached"])


def plan(scope, raw_prices, raw_policy, text, *, breach=False, operator=None):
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
    initial = calculate(raw_policy, raw_prices, list(rows), previous, current)
    _require(operator in (None, "VC", "HG"), "Repack operator must be VC or HG")
    reasons = []
    if breach:
        reasons.append("capability")
    if operator:
        reasons.append("operator")
    if initial["hard_exceeded"]:
        reasons.append("hard")
    if initial["capacity_exceeded"]:
        reasons.append("capacity")
    print("Pack triggers", reasons, "requested by", operator, "hard parts", initial["hard_exceeded"],
          "suite", initial["suite_ms"], "capacity", initial["capacity_ms"])
    weights = Counter()
    for name, row in rows.items():
        weights[ci_scope.module_of(name)] += row["charge_ms"]
    try:
        placed, loads, method = choose(weights, previous, current, policy, breach=breach or bool(operator))
    except BudgetError as exc:
        if initial["hard_exceeded"] or initial["capacity_exceeded"]:
            raise
        print("No tighter proposal. Retain placement for review.", exc)
        placed, loads, method = previous, initial["totals_ms"], "keep for manual review"
    count = len(loads)
    actual = calculate(raw_policy, raw_prices, list(rows), placed, count)
    _require(not actual["hard_exceeded"] and not actual["capacity_exceeded"],
             f"Hard excess {actual['hard_exceeded']}, suite {actual['suite_ms']} of {actual['capacity_ms']} ms")
    _require(actual["totals_ms"] == loads and (placed == previous or not actual["target_exceeded"] or bool(initial["hard_exceeded"])), "Repriced split failed")
    new = dict(scope, parts=count, assign={k: placed[k] for k in normal},
               assign_retained={k: placed[k] for k in retained})
    moves = {k: [previous[k], placed[k]] for k in sorted(placed) if previous[k] != placed[k]}
    if moves or count != current:
        new["timing_source"] = (f"main {source['source_commit']} run {source['source_run']} attempt "
                                f"{source['attempt']}, legacy_weight ms, {method}, {count} parts")
    report = dict(source=actual["source"], pack_reasons=reasons, requested_by=operator, method=method, tests=len(rows), modules=len(placed), parts=count,
                  moved=moves, totals_ms=loads, suite_ms=actual["suite_ms"], peak_ms=max(loads.values()),
                  post_breach_aim_ms=POST_BREACH_AIM_MS, target_gap_ms=policy["target_ms"] - max(loads.values()),
                  hard_exceeded=actual["hard_exceeded"], target_exceeded=actual["target_exceeded"])
    return new, workflow(text, current, count), report


def check_count(count, policy):
    _require(type(count) is int and 1 <= count <= policy["max_parts"],
             f"--parts {count} must be from 1 to max_parts {policy['max_parts']}")


def fixed_count(weights, previous, count, policy):
    check_count(count, policy)
    hard = policy["hard_ms"]
    ceiling = max(0, policy["target_ms"] - POST_BREACH_AIM_MS)
    trials = []
    for stable in (True, False):
        placed, loads = lpt(weights, previous, count, ceiling, stable)
        moves = sum(previous[k] != placed[k] for k in placed)
        score = (not min(loads.values()), max(loads.values()), moves, sorted(placed.items()))
        trials.append((score, placed, loads, "seeded LPT" if stable else "full LPT"))
    _, placed, loads, method = min(trials, key=lambda trial: trial[0])
    failure = (f"Need {count} nonempty parts within hard limit {hard} ms. "
               f"Best trial {method}, parts and loads ms: {loads}")
    _require(min(loads.values()) > 0, failure)
    if max(loads.values()) > hard:
        _require(sum(weights.values()) <= count * hard, failure)
        try:
            return hard_fit(weights, previous, count, count, hard)
        except BudgetError as exc:
            raise BudgetError(f"{failure}. {exc}") from exc
    return placed, loads, method


def exact_roster(scope, scope_hash, record, tree):
    if not record:
        from verification import ci_budget_gate as gate
        raw, collected = gate.discover()
        ids, _, _ = gate.roster(raw, collected, scope)
        return ids, {ci_scope.canonical(name) for name in raw}
    path, digest = record
    data = Path(path).read_bytes()
    _require(hashlib.sha256(data).hexdigest() == digest, "Hosted roster digest mismatch")
    proof = _read(data)
    who, decision = proof["identity"], proof["decision"]
    _require(tree and re.fullmatch("[a-f0-9]{40}", tree) and tree != "0" * 40
             and who["tree"] == tree and who["scope_sha256"] == scope_hash,
             "Hosted roster needs the matching --source-tree and scope")
    rows = decision["projected"]["charges"]
    _require(decision["verdict"] == "PASS" and decision["parts"] == scope["parts"]
             and len(rows) == decision["roster"]["kept_count"], "Incomplete hosted roster")
    mapping = scope["assign"] | scope["assign_retained"]
    _require(all(mapping.get(ci_scope.module_of(k)) == row["part"] for k, row in rows.items()),
             "Hosted roster placement differs from scope")
    return sorted(rows), set(rows)


def exact_plan(scope, raw_prices, raw_policy, text, count, ids, discovered, box,
               *, breach=False, operator=None):
    from verification.ci_budget_run import measured

    policy = _policy(raw_policy)
    check_count(count, policy)
    normal, retained = scope["assign"], scope["assign_retained"]
    _require(not normal.keys() & retained.keys(), "Overlapping placement maps")
    previous = normal | retained
    current = scope["parts"]
    _require(set(ids) <= discovered and
             {k for k in ids if ci_scope.module_of(k) in scope["excluded"]} == set(scope["retained"])
             and set(retained) == {ci_scope.module_of(k) for k in scope["retained"]},
             "Kept roster differs from discovery or retained scope")
    missing = sorted(set(ids) - _inventory(raw_prices)["tests"].keys())
    _require(not missing or box, f"Unpriced tests need --timings-out and box evidence: {missing}")
    times, raised = measured(box, discovered, policy["reference_set"]["classes"])
    absent = sorted(set(missing) - (times or {}).keys())
    _require(not absent, f"Unpriced tests missing from box timings: {absent}")
    initial = calculate(raw_policy, raw_prices, ids, previous, current, measured_us=times)
    weights = Counter()
    for name, row in initial["charges"].items():
        _require(row["origin"] != "unmeasured", f"Unpriced test: {name}")
        weights[ci_scope.module_of(name)] += row["charge_ms"]
    placed, loads, method = fixed_count(weights, previous, count, policy)
    actual = calculate(raw_policy, raw_prices, ids, placed, count, measured_us=times)
    _require(actual["totals_ms"] == loads and not actual["hard_exceeded"],
             f"Repriced placement failed for {count} parts: {loads}")
    _require(not actual["capacity_exceeded"],
             f"Suite {actual['suite_ms']} exceeds capacity {actual['capacity_ms']} ms. "
             f"Best trial for {count} parts: {loads}")
    reasons = ["parts"]
    if breach:
        reasons.append("capability")
    if operator:
        reasons.append("operator")
    if initial["hard_exceeded"]:
        reasons.append("hard")
    source = actual["source"]
    new = dict(scope, parts=count, assign={k: placed[k] for k in normal},
               assign_retained={k: placed[k] for k in retained})
    moves = {k: [previous[k], placed[k]] for k in sorted(placed) if previous[k] != placed[k]}
    if moves or count != current:
        detail = f", box {box[2]}" if missing else ""
        new["timing_source"] = (f"main {source['source_commit']} run {source['source_run']} attempt "
                                f"{source['attempt']}{detail}, legacy_weight ms, {method}, {count} parts")
    report = dict(source=source, pack_reasons=reasons, requested_by=operator, method=method,
                  tests=len(ids), modules=len(placed), parts=count, moved=moves, totals_ms=loads,
                  suite_ms=actual["suite_ms"], peak_ms=max(loads.values()),
                  post_breach_aim_ms=POST_BREACH_AIM_MS, target_gap_ms=policy["target_ms"] - max(loads.values()),
                  hard_exceeded=actual["hard_exceeded"], target_exceeded=actual["target_exceeded"],
                  removed_ids=actual["removed_ids"], ratio=actual["ratio"], zeros_raised=raised,
                  measured_ms={k: actual["charges"][k]["charge_ms"] for k in missing})
    if box:
        report.update(source_tree=box[0], timings_sha256=box[2], summary_sha256=box[4])
    return new, workflow(text, current, count), report


def encoded(data):
    return (json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new proposal folder outside the checkout")
    parser.add_argument("--history", type=Path, help="reviewed main clock series for this scope")
    parser.add_argument("--repack", choices=("VC", "HG"), help="explicitly request a tighter placement")
    parser.add_argument("--parts", type=int, help="rebalance into exactly N nonempty parts")
    parser.add_argument("--roster", nargs=2, metavar=("CI_BUDGET", "SHA256"))
    parser.add_argument("--source-tree", help="verified tree of roster and box evidence")
    parser.add_argument("--timings-out", type=Path)
    parser.add_argument("--timings-sha256")
    parser.add_argument("--box-summary", type=Path)
    parser.add_argument("--summary-sha256")
    args = parser.parse_args()
    dest = args.output.resolve()
    here = Path(__file__).resolve().parent
    _require(not dest.is_relative_to(here.parent) and not dest.exists(), "Use a fresh folder outside the checkout")
    scope_path = here / "ci_scope.json"
    scope = ci_scope.load_scope(scope_path)
    _require(scope == _read(scope_path.read_bytes()), "Scope changed during read")
    scope_hash = hashlib.sha256(scope_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    evidence = ci_capability.observe(args.history, scope["parts"], scope_hash)
    breach = should_pack(evidence)
    box_fields = [args.timings_out, args.timings_sha256, args.box_summary, args.summary_sha256]
    if args.parts is None:
        _require(not (args.roster or args.source_tree or any(box_fields)), "Box and roster options need --parts")
        candidate, text, report = plan(scope, (here / "ci_timings.json").read_bytes(),
                                       (here / "ci_budget_policy.json").read_bytes(),
                                       (here.parent / FLOW).read_text(encoding="utf-8"), breach=breach, operator=args.repack)
    else:
        raw_policy = (here / "ci_budget_policy.json").read_bytes()
        check_count(args.parts, _policy(raw_policy))
        box = [args.source_tree, *box_fields] if any(box_fields) else None
        _require(not box or all(box), "Supply --source-tree, both box files and both digests")
        ids, discovered = exact_roster(scope, scope_hash, args.roster, args.source_tree)
        candidate, text, report = exact_plan(
            scope, (here / "ci_timings.json").read_bytes(), raw_policy,
            (here.parent / FLOW).read_text(encoding="utf-8"), args.parts, ids, discovered, box,
            breach=breach, operator=args.repack)
        if args.roster:
            report.update(roster_sha256=args.roster[1], source_tree=args.source_tree)
        print("Same-run prices ms", report["measured_ms"], "removed IDs", report["removed_ids"])
    if evidence:
        prediction = ci_capability.forecast(evidence, report["totals_ms"])
        report["forecast"] = prediction
        print("Advisory L1 forecast", prediction if prediction else "unavailable: need a positive fit and pooled variation")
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
          "target gap ms", report["target_gap_ms"])
    if report.get("target_exceeded"):
        print("Price warning only. Above target:", report["target_exceeded"])
    if report["method"].endswith("without full reserve"):
        print("Repacked within target but could not reach the planning reserve. Review before landing.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Split refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
