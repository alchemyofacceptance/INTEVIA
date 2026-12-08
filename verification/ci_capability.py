"""Report one-sided capability from a reviewed, single-placement main series."""
import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import fmean, stdev, linear_regression
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from verification.ci_budget import _read, _require


MIN_RUNS = 5


def uncertainty(cpk, n, df):
    if n < MIN_RUNS:
        return f"not distinguishable at n = {n}"
    if cpk is None or df <= 0:
        return "unavailable: no positive dispersion estimate"
    radius = 1.96 * math.sqrt(1 / (9 * n) + cpk ** 2 / (2 * df))
    return dict(approx_95=[cpk - radius, cpk + radius], df=df)


def metric(values, limit, sigma, df=None):
    mean = fmean(values) if values else None
    upper = mean + 3 * sigma if sigma is not None else None
    cpk = (limit - mean) / (3 * sigma) if sigma else None
    status = "unknown" if cpk is None else "breached" if cpk < 1.33 else "warning" if cpk < 1.67 else "clear"
    if len(values) < MIN_RUNS:
        status = "provisional"
    spread = uncertainty(cpk, len(values), len(values) - 1 if df is None else df)
    return dict(n=len(values), under_30=len(values) < 30, limit_s=limit, mean_s=mean, sigma_s=sigma,
                mean_plus_3sigma_s=upper, maximum_s=max(values, default=None), cpk=cpk, uncertainty=spread, status=status)


def epoch(data, count, scope_hash):
    _require(data["scope_sha256"] == scope_hash and data["parts"] == count and type(count) is int
             and 1 <= count <= 12, "History belongs to another scope or part count")
    seen, rows, whole = set(), [], []
    for row in data["runs"]:
        _require(row["event"] == "push" and row["branch"] == "main", "Only main push runs are comparable")
        run = row["run"]
        _require(type(run) is int and run > 0 and run not in seen, "Missing or repeated main run")
        seen.add(run)
        values, elapsed = row["seconds"], row["attempt_seconds"]
        _require(type(values) is list and len(values) == count and
                 all(type(x) in (float, int) and math.isfinite(x) and x > 0 for x in values),
                 "Incomplete or invalid part clocks")
        if elapsed is not None:
            _require(type(elapsed) in (float, int) and math.isfinite(elapsed) and elapsed >= max(values),
                     "Whole attempt shorter than a job or invalid")
            whole.append(elapsed)
        rows.append(values)
    columns = list(zip(*rows))
    residual = 0.0
    if len(rows) >= 2:
        residual = sum(sum((x - fmean(col)) ** 2 for x in col) for col in columns)
    df = max(0, count * (len(rows) - 1))
    return seen, columns, whole, residual, df


def fit(groups):
    x, y, keys, runs = [], [], [], []
    for group in groups:
        prices = group.get("reference_ms")
        if prices is None or not group["runs"]:
            continue
        _require(type(prices) is list and len(prices) == group["parts"] and
                 all(type(ms) is int and ms > 0 for ms in prices), "Invalid reference prices")
        for row in group["runs"]:
            runs.append(row["run"])
            for i, (ms, seconds) in enumerate(zip(prices, row["seconds"]), 1):
                x.append(ms / 1000)
                y.append(seconds)
                keys.append([row["run"], i])
    if len(set(x)) < 2:
        return None
    ratio, fixed = linear_regression(x, y)
    errors = [t - (fixed + ratio * p) for p, t in zip(x, y)]
    return dict(n=len(runs), runs=runs, under_30=len(runs) < 30, pairs=len(x), fixed_s=fixed, ratio=ratio,
                rmse_s=math.sqrt(fmean(e * e for e in errors)), min_s=min(x), max_s=max(x),
                residuals=[[run, part, e] for (run, part), e in zip(keys, errors)])


def forecast(report, totals):
    model, sigma = report["fit"], report["pooled_sigma_s"]
    if not model or not sigma or model["ratio"] <= 0:
        return None
    result = {}
    for part, ms in totals.items():
        x = ms / 1000
        estimate = model["fixed_s"] + model["ratio"] * x
        if not math.isfinite(estimate) or estimate <= 0:
            return None
        m = metric([estimate], 2100, sigma)
        result[str(part)] = dict(predicted_s=estimate, cpk=m["cpk"], mean_plus_3sigma_s=m["mean_plus_3sigma_s"],
                                 status="provisional", uncertainty="not distinguishable at n = 0 (unobserved proposal)",
                                 extrapolated=not model["min_s"] <= x <= model["max_s"])
    return dict(parts=result, fit_runs=model["runs"], sigma_runs=report["sigma_runs"],
                provisional=True)


def evaluate(data, count, scope_hash):
    seen, columns, whole, residual, df = epoch(data, count, scope_hash)
    current = len(seen)
    previous = data.get("previous", [])
    scopes = {scope_hash}
    used = set(seen) if df else set()
    for old in previous:
        key = old["scope_sha256"]
        _require(isinstance(key, str) and len(key) == 64 and key not in scopes, "Repeated or invalid placement")
        scopes.add(key)
        ids, _, _, ss, degrees = epoch(old, old["parts"], key)
        _require(not ids & seen, "Repeated run across placements")
        seen.update(ids)
        residual += ss
        df += degrees
        if degrees:
            used.update(ids)
    sigma = math.sqrt(residual / df) if df else None
    parts = {str(i): metric(col, 2100, sigma, df) for i, col in enumerate(columns, 1)}
    attempt = metric(whole, 2700, stdev(whole) if len(whole) >= 2 else None)
    measures = dict(parts, L2=attempt)
    return dict(n=current, under_30=current < 30, scope_sha256=scope_hash, parts=parts, attempt=attempt,
                sigma_runs=sorted(used), pooled_sigma_s=sigma, degrees=df, fit=fit([*previous, data]),
                breached=[k for k, v in measures.items() if v["status"] == "breached"],
                warnings=[k for k, v in measures.items() if v["status"] in ("breached", "warning")])


def observe(path, count, scope_hash):
    if path is None:
        print(f"Capability unknown: no accepted history supplied. L1 n=0 L2 n=0 minimum={MIN_RUNS}. Keep for review.")
        return None
    try:
        report = evaluate(_read(path.read_bytes()), count, scope_hash)
        print("Soft capability", json.dumps(report, sort_keys=True, allow_nan=False))
        for label, m in (("L1", report), ("L2", report["attempt"])):
            print(f"{label} n={m['n']} minimum={MIN_RUNS} on current placement")
            if m["under_30"]:
                print(f"{label} n={m['n']} under 30. Small sample.")
        if report["warnings"]:
            print("WARNING Cpk below 1.67", report["warnings"])
        if report["breached"]:
            print("BREACHED Cpk below 1.33", report["breached"], "advisory only")
        return report
    except (ValueError, TypeError, KeyError, OSError, ArithmeticError, AttributeError) as exc:
        print(f"Capability unavailable: {type(exc).__name__}: {exc}. Keep for review.")
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path)
    parser.add_argument("--scope", type=Path, default=Path(__file__).with_name("ci_scope.json"))
    args = parser.parse_args()
    raw = args.scope.read_bytes().replace(b"\r\n", b"\n")
    observe(args.history, _read(raw)["parts"], hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
