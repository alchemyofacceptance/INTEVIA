"""Write one compact S015 weight file, or propose an inventory outside Git from the small staged files."""
import argparse
from decimal import Decimal, ROUND_HALF_EVEN
import hashlib
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from verification.ci_budget import _inventory, _method, _positive, _read, _require, _unique, calculate

PHASES = {"t_check", "t_unittest", "t_post", "t_flush", "t_gap"}
REPO = "alchemyofacceptance/INTEVIA"


def encode(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False, indent=1) + "\n").encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def weight(phases, final):
    """Legacy v2 sum in seconds, rounded once to microseconds, then ceiling ms."""
    _require(isinstance(phases, dict) and set(phases) == PHASES, "Wrong TIMING phase keys")
    total = Decimal(0)
    for key, value in phases.items():
        if value == "incomplete" or (final and key == "t_gap" and value == "not_applicable"):
            continue
        _require(type(value) in (int, Decimal) and Decimal(value).is_finite() and value >= 0,
                 "Invalid TIMING component " + key)
        total += value
    micros = int((total * 1000000).to_integral_value(rounding=ROUND_HALF_EVEN))
    _require(micros > 0, "Non-positive TIMING weight")
    return (micros + 999) // 1000


def compact(root, head, run, attempt, part, parts):
    _require(re.fullmatch("[0-9a-f]{40}", head) and head != "0" * 40, "Invalid timing head")
    for item in (run, attempt, part, parts):
        _positive(item, "Timing identity")
    _require(part <= parts <= 17, "Timing part out of range")
    evidence = root / "evidence"
    summary = _read((evidence / "summary.json").read_bytes())
    collection = _read((evidence / "S015_collection.json").read_bytes())
    nonce = summary["run_nonce"]
    _require(summary["run_id"] == f"gh{run}{attempt}p{part}" and summary["identity"]["commit"] == head
             and summary["identity"]["valid"] is True and summary["result"] == "PASS"
             and _read((root / "QUALIFICATION_DECISION.json").read_bytes())["qualifying"] is True,
             "Wrong run, head or unsuccessful S015 evidence")
    ids = collection["ids"]
    scope = collection["ci_scope"]
    _require(nonce and collection["run_nonce"] == nonce and scope["part"] == f"{part}/{parts}"
             and ids and len(ids) == len(set(ids)) == collection["count"] == scope["selected_count"]
             and sha("\n".join(ids).encode()) == scope["selected_digest"], "Wrong collection or part")
    rows = {}
    with (evidence / "S015_isolation.jsonl").open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line, parse_float=Decimal, object_pairs_hook=_unique)
            _require(row["run_nonce"] == nonce, f"Foreign isolation nonce at line {number}")
            if row["checkpoint"] != "TIMING":
                continue
            raw = row["test"]
            name = _method(raw.removeprefix("tests."))
            _require(raw in ids and name not in rows, f"Unexpected or duplicate TIMING at line {number}")
            rows[name] = weight(row["phases"], len(rows) + 1 == len(ids))
    _require(len(rows) == len(ids), f"Missing TIMING in part {part}, expected {len(ids)}, got {len(rows)}")
    return dict(schema="tar8.part/1", basis="legacy_weight", head=head, run=run, attempt=attempt,
                part=part, parts=parts, selected_digest=scope["selected_digest"], measured_ms=rows)


def propose(proof, files, policy, head, run, attempt):
    who, decision = proof["identity"], proof["decision"]
    _require((who["repository"], who["workflow"], who["event"], who["head"], who["run"], who["attempt"])
             == (REPO, "S015 verification", "push", head, str(run), str(attempt))
             and decision["verdict"] == "PASS" and decision["policy_sha256"] == sha(policy),
             "Expected the successful main budget proof and matching policy")
    parts = decision["parts"]
    _require(set(files) == set(range(1, parts + 1)), "Missing or extra timing part")
    rows = {}
    expected = decision["projected"]["charges"]
    for part, data in sorted(files.items()):
        projection = proof["projections"][str(part)]
        measures = data["measured_ms"]
        _require(encode({k: v for k, v in data.items() if k != "measured_ms"}) == encode(dict(
            schema="tar8.part/1", basis="legacy_weight", head=head, run=run, attempt=attempt,
            part=part, parts=parts, selected_digest=projection["digest"])), f"Timing identity differs in part {part}")
        _require(set(measures) == {k for k, v in expected.items() if v["part"] == part}
                 and len(measures) == projection["count"], f"Kept IDs or placement differ in part {part}")
        for name, ms in measures.items():
            rows[name] = dict(part=part, charge_ms=_positive(ms, "Measured price"))
    _require(rows.keys() == expected.keys() and len(rows) == decision["roster"]["kept_count"],
             "Timing union differs from kept suite")
    raw = encode(dict(schema="tar8.timings/1", basis="legacy_weight", source_commit=head,
                      source_run=run, attempt=attempt, parts=parts, tests=rows))
    _inventory(raw)
    placement = {name.split(".", 1)[0]: row["part"] for name, row in rows.items()}
    result = calculate(policy, raw, list(rows), placement, parts)
    report = {k: result[k] for k in ("source", "totals_ms", "largest_ids", "target_exceeded", "needs_resplit",
                                     "hard_exceeded", "suite_ms", "capacity_ms", "capacity_exceeded")}
    report.update(inventory_sha256=sha(raw), fallback_repriced=decision["fallback"]["count"],
                  removed=decision["projected"]["removed_ids"], rule="one main attempt, proposed")
    return raw, report


def refresh(stage, head, run, attempt, output, expected_receipt):
    _require(re.fullmatch("[0-9a-f]{40}", head) and run > 0 and attempt > 0, "Invalid expected source")
    receipt_bytes = (stage / "RECEIPT.json").read_bytes()
    _require(sha(receipt_bytes) == expected_receipt, "Refresh receipt differs from LAND")
    receipt = _read(receipt_bytes)
    _require(_positive(receipt["parts"], "Receipt denominator") <= 17, "Invalid receipt denominator")
    _require((receipt["head"], receipt["run"], receipt["attempt"]) == (head, run, attempt),
             "Stale staging receipt for requested main")
    names = {"RUN.json", "JOBS.json", "CI_BUDGET.json"} | {
        f"part{i}.json" for i in range(1, receipt["parts"] + 1)}
    _require(set(receipt["files"]) == names and {p.name for p in stage.iterdir()} == names | {"RECEIPT.json"},
             "Unexpected refresh staging roster")
    data = {}
    for name in sorted(names):
        path = stage / name
        _require(not path.is_symlink() and path.is_file(), "Invalid staged file " + name)
        payload = path.read_bytes()
        _require(sha(payload) == receipt["files"][name], "Staged bytes differ for " + name)
        data[name] = _read(payload)
    view = data["RUN.json"]
    _require((view["databaseId"], view["attempt"], view["headSha"], view["event"], view["status"],
              view["conclusion"]) == (run, attempt, head, "push", "completed", "success"),
             "Staged run does not match successful main")
    jobs = data["JOBS.json"]
    _require(jobs["total_count"] == len(jobs["jobs"]) == len(view["jobs"]) == receipt["parts"] + 3
             and {j["id"] for j in jobs["jobs"]} == {j["databaseId"] for j in view["jobs"]}
             and all((j["run_id"], j["run_attempt"], j["head_sha"], j["conclusion"]) ==
                     (run, attempt, head, "success") for j in jobs["jobs"]), "Wrong attempt jobs")
    # Each partN.json is the small timings artifact CI wrote on that part from its own S015 evidence
    # (`part` mode, inside the run). The receipt binds its bytes, and propose() checks its identity,
    # selected digest and kept IDs against the budget proof. The large evidence stays on GitHub
    # (owed row C1-961, practice item 347).
    files = {i: data[f"part{i}.json"] for i in range(1, receipt["parts"] + 1)}
    policy = Path(__file__).with_name("ci_budget_policy.json").read_bytes().replace(b"\r\n", b"\n")
    raw, report = propose(data["CI_BUDGET.json"], files, policy, head, run, attempt)
    report["receipt_sha256"] = sha(receipt_bytes)
    output.mkdir()
    (output / "ci_timings.json").write_bytes(raw)
    (output / "REFRESH.json").write_bytes(encode(report))
    print("PROPOSAL ONLY", report["inventory_sha256"], "part totals ms", report["totals_ms"])
    if report["needs_resplit"]:
        print("PRICE WARNING above target, review capability at P0, parts", report["target_exceeded"], "largest", report["largest_ids"])
    if report["hard_exceeded"] or report["capacity_exceeded"]:
        print("HOLD for hard or suite excess", report["hard_exceeded"], report["suite_ms"], report["capacity_ms"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("part", "propose"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("head")
    parser.add_argument("run", type=int)
    parser.add_argument("attempt", type=int)
    parser.add_argument("destination", help="part/total or fresh proposal directory")
    parser.add_argument("--receipt-sha256", help="required for propose, from the LAND transcript")
    args = parser.parse_args()
    if args.mode == "part":
        part, parts = map(int, args.destination.split("/"))
        data = compact(args.folder, args.head, args.run, args.attempt, part, parts)
        with (args.folder / "CI_TIMINGS.json").open("xb") as stream:
            stream.write(encode(data))
        print("S015 timings written for", args.destination, len(data["measured_ms"]), "methods")
    else:
        refresh(args.folder, args.head, args.run, args.attempt, Path(args.destination), args.receipt_sha256)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        detail = str(error) if isinstance(error, (KeyError, ValueError, OSError, ArithmeticError)) else type(error).__name__
        print("Timing refusal:", detail, file=sys.stderr)
        sys.exit(1)
