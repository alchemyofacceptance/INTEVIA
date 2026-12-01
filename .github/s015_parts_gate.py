"""Combine the S015 CI parts into one decision (the Human Governor's ruling of 1 Dec 2026: no CI run over an hour).

Each part job runs the whole route over its share of the S015 step and applies the full qualification decision
(.github/s015_gate.py) to its own run root. This script then checks that the parts together are exactly the kept
suite of verification/ci_scope.json:

  1. one run root per declared part, and no other;
  2. every part qualified, bound the candidate commit, and its route result was PASS;
  3. every part's S015 collection names its own part, and its selected ids are the ids it collected;
  4. every part saw the same kept suite (ids and digest);
  5. the parts are disjoint and their union is exactly that kept suite;
  6. each part's summary records one S015 step at PASS carrying the same collection digest and count.

Missing, malformed or contradictory evidence is a named refusal and never a pass.

Usage: python .github/s015_parts_gate.py PARTS_DIR CANDIDATE_SHA DECISION_JSON
"""
import json
import os
import re
import sys

sys.path.insert(0, os.getcwd())
from verification.ci_scope import digest, load_scope  # noqa: E402

PART_DIR = re.compile(r"s015-verification-evidence-([0-9a-f]{40})-([0-9]+)-part([0-9]+)")


def read_json(path, reasons, what):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception as exc:
        reasons.append("%s could not be read (%s)" % (what, type(exc).__name__))
        return None


def check_part(root, number, total, candidate, reasons):
    label = "part %d" % number
    decision = read_json(os.path.join(root, "QUALIFICATION_DECISION.json"), reasons, label + " QUALIFICATION_DECISION.json")
    if decision is not None and decision.get("qualifying") is not True:
        reasons.append("%s did not qualify" % label)
    summary = read_json(os.path.join(root, "evidence", "summary.json"), reasons, label + " summary.json")
    s015 = None
    if summary is not None:
        identity = summary.get("identity") or {}
        if identity.get("commit") != candidate or identity.get("valid") is not True:
            reasons.append("%s did not bind the candidate commit %s" % (label, candidate))
        if summary.get("result") != "PASS":
            reasons.append("%s route result was %r, not PASS" % (label, summary.get("result")))
        s015 = [step for step in summary.get("steps") or [] if isinstance(step, dict) and step.get("id") == "S015"]
        if len(s015) != 1 or s015[0].get("outcome") != "PASS":
            reasons.append("%s summary does not record exactly one S015 step at PASS" % label)
            s015 = None
        else:
            s015 = s015[0].get("collection") or {}
    collection = read_json(os.path.join(root, "evidence", "S015_collection.json"), reasons, label + " S015_collection.json")
    if collection is None:
        return None
    # Fable's CI1H review S3: the ids partitioned here must be the ones the run that passed collected.
    if summary is not None and s015 is not None and (
            s015.get("digest") != collection.get("digest") or s015.get("count") != collection.get("count")):
        reasons.append("%s S015 step in the summary does not carry this collection's digest and count" % label)
    scope = collection.get("ci_scope")
    ids = collection.get("ids")
    if not isinstance(scope, dict) or not isinstance(ids, list):
        reasons.append("%s S015 collection carries no CI scope record" % label)
        return None
    if scope.get("part") != "%d/%d" % (number, total):
        reasons.append("%s S015 collection names part %r" % (label, scope.get("part")))
    kept = scope.get("kept_ids")
    if not isinstance(kept, list) or scope.get("kept_digest") != digest(kept) or scope.get("kept_count") != len(kept):
        reasons.append("%s kept suite record is not self-consistent" % label)
        return None
    if scope.get("selected_digest") != digest(ids) or scope.get("selected_count") != len(ids) or collection.get("count") != len(ids):
        reasons.append("%s selected ids do not match its collection" % label)
    if len(set(ids)) != len(ids):
        reasons.append("%s collected a test id more than once" % label)
    return {"part": number, "ids": ids, "kept": kept, "kept_digest": scope["kept_digest"], "count": len(ids)}


def decide(parts_dir, candidate):
    reasons = []
    if not re.fullmatch(r"[0-9a-f]{40}", candidate or ""):
        return {"qualifying": False, "reasons": ["the candidate sha is not 40 lowercase hex"], "parts": []}
    total = load_scope()["parts"]
    found = {}
    names = sorted(os.listdir(parts_dir)) if os.path.isdir(parts_dir) else []
    for name in names:
        match = PART_DIR.fullmatch(name)
        if not match or match.group(1) != candidate:
            reasons.append("unexpected entry in the parts folder: %s" % name)
            continue
        number = int(match.group(3))
        if number in found:
            reasons.append("part %d appears more than once" % number)
        found[number] = os.path.join(parts_dir, name)
    if sorted(found) != list(range(1, total + 1)):
        reasons.append("expected parts 1 to %d, found %s" % (total, sorted(found)))
    results = [r for r in (check_part(found[n], n, total, candidate, reasons) for n in sorted(found)) if r]
    if results and len(results) == total:
        kept = results[0]["kept"]
        if any(r["kept_digest"] != results[0]["kept_digest"] for r in results):
            reasons.append("the parts did not see the same kept suite")
        seen = {}
        for r in results:
            for test_id in r["ids"]:
                if test_id in seen:
                    reasons.append("%s ran in parts %d and %d" % (test_id, seen[test_id], r["part"]))
                seen[test_id] = r["part"]
        missing = sorted(set(kept) - set(seen))
        extra = sorted(set(seen) - set(kept))
        if missing:
            reasons.append("%d kept tests ran in no part (first: %s)" % (len(missing), missing[0]))
        if extra:
            reasons.append("%d tests ran outside the kept suite (first: %s)" % (len(extra), extra[0]))
    summary = [{"part": r["part"], "count": r["count"], "kept_digest": r["kept_digest"]} for r in results]
    return {"qualifying": not reasons, "reasons": reasons, "parts": summary, "candidate": candidate, "declared_parts": total}


def main(argv):
    if len(argv) != 4:
        print(__doc__)
        return 2
    try:
        decision = decide(argv[1], argv[2])
    except Exception as exc:
        decision = {"qualifying": False, "reasons": ["the parts check raised %s: %s" % (type(exc).__name__, exc)], "parts": []}
    with open(argv[3], "w", encoding="utf-8") as handle:
        json.dump(decision, handle, indent=1)
    print("qualifying: %s" % decision["qualifying"])
    for reason in decision["reasons"]:
        print("refused: %s" % reason)
    return 0 if decision["qualifying"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
