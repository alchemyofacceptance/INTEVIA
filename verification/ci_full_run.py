"""The full run: the landing set and the archived set together, on a workflow of its own (landing B).

The Human Governor ruled on 25 Dec 2026 (captures ZQ and ZR) that every release runs a small set, and that the whole
suite runs outside that road: started by hand when a development unit begins, on as many paths as its prices ask
for, and on the exact commit before Production. This module is the full run's own judge. It never judges a release,
and the release's budget checker (ci_budget_ci.py) never judges a full run.

  start   refuse any start that is not by hand, on main, for one typed commit of main's own history
  part    write one path's small record: what it selected, what failed, what each test weighed
  record  join every path's record into one verdict, one page and one file of timings

A full run is GREEN only when every path of the map reported, each passed, and together they ran every test of the
full set exactly once. It is RED when any path's route ended with a failure: a test that failed anywhere (its body, a
sub-test, setUp, tearDown, a class or a module that did not load) or a step of the route that failed. Each is named.
INCOMPLETE is what is left: something is missing or contradictory, and no failure is known. It is never green.
"""
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from verification import ci_scope, parse_results
from verification.ci_refresh import weight

WORKFLOW = "S015 full run"
CHECK = "full run"
PART_SCHEMA = "intevia.full-run.part/1"
RECORD_SCHEMA = "intevia.full-run.record/1"
TIMINGS_SCHEMA = "intevia.full-run.timings/1"
AIM_MS = 405000
LANES_LIMIT = 20
COMMIT = re.compile("[0-9a-f]{40}")
SUITE = "S015"  # the route's step that runs this path's tests; its other steps are the route's own controls
FAILURE_EVENTS = ("FAIL", "ERROR", "unexpected success")
FAILURE_RESULTS = FAILURE_EVENTS + ("SUBTEST FAILURES", "NOT REACHED (setup error)", "UNCLASSIFIED")
FAILURE_COUNTS = ("setup_errors", "teardown_errors", "subtest_failures", "subtest_errors", "unclassified_entries")
IN_WORDS = {"FAIL": "failed", "ERROR": "stopped with an error", "SUBTEST FAILURES": "failed in a sub-test",
            "NOT REACHED (setup error)": "failed in setUp, before the test",
            "TEARDOWN ERROR": "failed in tearDown, after the test",
            "UNCLASSIFIED": "failed", "unexpected success": "passed, and was expected to fail",
            "NO BODY STATUS REPORTED": "did not finish"}
STOPPED = "it stopped before its end: cancelled, or out of time. This page cannot tell which"
NEXT = {
    "GREEN": "This proves main commit `%s`, and no other commit.",
    "RED": "Send this page to the Vision Chamber. Nothing goes to Production from this commit.",
    "INCOMPLETE": "Nothing is proved. Press Re-run all jobs, not Re-run failed jobs.",
}
AGAIN = "If it says INCOMPLETE a second time, send this page to the Vision Chamber."
LEFT_OUT = ("tests of the modules left out whole on 1 December 2026 (groups %s: front-end pages and journeys, walked "
            "by hand) that are on no list. They have not run on GitHub since then and have no prices.")


class Refusal(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Refusal(reason)


def is_commit(value):
    return isinstance(value, str) and bool(COMMIT.fullmatch(value)) and value != "0" * 40


def check_start(commit, event, ref, history, last_green=""):
    """Return the commits from the last green full run (not included) up to the typed commit (included), newest first.

    history is main's own line of commits, newest first (first parents only), as Git gives it.
    """
    require(event == "workflow_dispatch", "A full run is started by hand only.")
    require(ref == "refs/heads/main", "A full run is started on main, not on %s." % (ref or "an unnamed ref"))
    require(is_commit(commit), "Type the whole main commit: 40 lowercase hexadecimal characters.")
    require(commit in history,
            "Commit %s is not on main's own history. A full run tests main and nothing else." % commit)
    if not last_green:
        return None
    require(is_commit(last_green), "The last green commit must be 40 lowercase hexadecimal characters, or left empty.")
    older = history[history.index(commit):]
    require(last_green in older, "The last green commit %s is not on main at or before %s." % (last_green, commit))
    return older[:older.index(last_green)]


def _git(*args):
    return subprocess.run(["git", "--no-replace-objects", *args], check=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120).stdout.decode("utf-8").strip()


def start(commit, last_green, lanes):
    env = os.environ
    history = _git("rev-list", "--first-parent", "refs/remotes/origin/main").split()
    between = check_start(commit, env.get("GITHUB_EVENT_NAME"), env.get("GITHUB_REF"), history, last_green)
    # One Linux environment string includes BETWEEN= and the trailing NUL.
    require(len(json.dumps(between)) + len("BETWEEN=") + 1 <= 131072,
            "The commit list is too long for the join job. Leave the optional last green commit blank.")
    require(_git("rev-parse", "HEAD") == commit, "The checkout is not the typed commit.")
    require(re.fullmatch("[1-9][0-9]?", lanes or "") and int(lanes) <= LANES_LIMIT,
            "Lanes must be a whole number from 1 to %d." % LANES_LIMIT)
    scope = ci_scope.load_scope()
    require(scope["version"] in (4, 5), "This commit has no map for a full run (ci_scope.json version 4).")
    total = scope["full"]["parts"]
    lines = ["commit=" + commit, "tree=" + _git("rev-parse", commit + "^{tree}"), "total=%d" % total,
             "parts=" + json.dumps(list(range(1, total + 1))), "lanes=%d" % int(lanes),
             "last_green=" + (last_green or ""), "between=" + json.dumps(between)]
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    print("Full run of main %s on %d paths, %d at once." % (commit, total, int(lanes)))


def _json(path):
    with open(path, encoding="utf-8") as stream:
        return json.load(stream, parse_float=Decimal)


def _blocks(text):
    # Every failure block of a unittest log: (test id or the header's own words, kind, first line of the error)
    line, found = "=" * 70, []
    for block in text.split("\n" + "-" * 70 + "\nRan ")[0].split("\n" + line + "\n")[1:]:
        head = re.match(r"(ERROR|FAIL|UNEXPECTED SUCCESS): (.+)", block)
        if not head:
            continue
        name = re.match(r"test\w+ \(([\w.]+)\)", head.group(2))
        trace = re.split(r"(?m)^(?:Stdout|Stderr):$", block)[0].rpartition("Traceback (most recent call last):\n")[2]
        error = next((row for row in trace.splitlines() if row.strip() and not row.startswith(" ")), "")
        found.append((name.group(1) if name else head.group(2).strip(), head.group(1),
                      error if "Traceback (" in block else ""))
    return found


def _not_ok(evidence, step):
    # The tests of one step that did not end "ok", each with whether that is a failure. Raises when nothing is readable.
    log = evidence / (step + "_test_output.log")
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    results = evidence / (step + "_results.json")
    try:
        tests = _json(results)["tests"]
    except (OSError, ValueError, KeyError, TypeError):
        if not text:
            raise
        tests = parse_results.parse(text)["tests"]
        results = None
    blocks, rows = _blocks(text), []
    for test in tests:
        failed = (test["result"] in FAILURE_RESULTS or any(test.get(key) for key in FAILURE_COUNTS)
                  or any(status in FAILURE_EVENTS for _, status in test.get("status_events", [])))
        if test["result"] == "ok" and not failed:
            continue
        result = test["result"]
        if any(status == "unexpected success" for _, status in test.get("status_events", [])):
            result = "unexpected success"
        elif test.get("teardown_errors") and result in ("ok", "NO BODY STATUS REPORTED"):
            result = "TEARDOWN ERROR"
        own = [(kind != result, error) for name, kind, error in blocks if name == test["id"] and error]
        error = (min(own, key=lambda pair: pair[0], default=(0, ""))[1]  # the body's own error before a later one
                 or test.get("body_exception") or test.get("teardown_exception") or "")
        rows.append({"step": step, "id": test["id"], "result": result, "failed": failed, "exception": str(error)[:300]})
    known = {test["id"] for test in tests}
    for name, kind, error in blocks:  # a class or module that could not be set up is in no test's own line
        if name not in known:
            known.add(name)
            rows.append({"step": step, "id": name, "result": kind, "failed": True, "exception": error[:300]})
    return rows, [test["id"] for test in tests] if results is not None else None


def _checks_that_failed(value, name=""):
    if isinstance(value, dict):
        return [found for key, inner in value.items() for found in _checks_that_failed(inner, key)]
    return [name] if value is False else []


def _steps(evidence):
    # The route's own steps: (those that failed, reasons for those that could not be completed)
    summary = _json(evidence / "summary.json")
    failed, unfinished, not_run = [], [], 0
    for step in summary["steps"]:
        tests = step.get("tests") if isinstance(step.get("tests"), dict) else {}
        unloaded = (step.get("collection") or {}).get("failed_loads") or []
        # A mutation step expects its targets to fail, and says so in "expectation"; every other step does not.
        broke = "expectation" not in step and str(tests.get("verdict") or "").startswith("FAILED")
        words = str(step.get("reason") or "no reason given")
        if step["outcome"] == "FAIL" or broke or unloaded:
            words += "; the test runner said " + tests["verdict"] if broke and step["outcome"] != "FAIL" else ""
            for extra in ([str(n) for n in unloaded] and ["did not load: " + ", ".join(map(str, unloaded))],
                          _checks_that_failed(step.get("checks") or {})):
                words += "; " + ", ".join(extra) if extra else ""
            failed.append({"step": step["id"], "reason": words if unloaded else words[:600]})
        elif step["outcome"] != "PASS":
            if words == "not run":
                not_run += 1
                continue
            error = evidence / (step["id"] + "_collection_error.txt")
            if error.is_file():
                rows = [r for r in error.read_text(encoding="utf-8", errors="replace").splitlines() if r.strip()]
                words += ": " + rows[-1].strip() if rows else ""
            unfinished.append("step %s could not be completed: %s" % (step["id"], words[:600]))
    if not_run:
        unfinished.append("%d step(s) were not run" % not_run)
    cleanup = summary.get("cleanup") or {}
    if summary.get("exit_status") == 3:
        left = [str(n.get("state")) for n in cleanup.get("names", []) if not n.get("resolved")]
        failed.append({"step": "CLEANUP", "reason": ("the path did not clean up after itself: "
                                                     + (left[0] if left else str(cleanup.get("outcome"))))[:600]})
    return failed, unfinished, summary


def part_record(root, commit, run, attempt, part, total, route_exit, gate):
    """One path's record. It is written whatever happened; what could not be read is a named reason, never a pass."""
    reasons, ids, scope, not_ok, failed_steps, measured = [], [], {}, [], [], {}
    evidence = Path(root) / "evidence"
    try:
        collection = _json(evidence / "S015_collection.json")
        ids, scope = collection["ids"], collection["ci_scope"]
        if collection.get("failed_loads"):
            reasons.append("test modules did not load during collection")
        elif scope.get("set") != ci_scope.FULL or scope.get("part") != "%d/%d" % (part, total):
            reasons.append("the collection is not path %d/%d of a full run" % (part, total))
        elif (ci_scope.digest(ids) != scope["selected_digest"] or len(ids) != scope["selected_count"]
              or len(set(ids)) != len(ids)):
            reasons.append("the collected tests differ from the selection")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        reasons.append("no readable collection (%s)" % type(exc).__name__)
    try:
        not_ok, reported = _not_ok(evidence, SUITE)
        if reported is None:
            reasons.append("the tests did not run to their end; what the log shows is named")
        elif sorted(reported) != sorted(ids):
            reasons.append("the reported tests differ from the selected tests")
        elif any(not row["failed"] and row["result"] != "skipped" for row in not_ok):
            reasons.append("a selected test has no completed result")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        reasons.append("no readable test results (%s)" % type(exc).__name__)
    try:
        failed_steps, unfinished, summary = _steps(evidence)
        reasons += unfinished
        if str(route_exit) == "0" and (summary["identity"]["commit"] != commit
                                       or summary["run_id"] != f"gh{run}{attempt}p{part}"):
            reasons.append("the route summary belongs to another commit or path run")
        for step in failed_steps:
            if (evidence / (step["step"] + "_test_output.log")).is_file() and step["step"] in ("OFFLINE", "SELF"):
                not_ok += [row for row in _not_ok(evidence, step["step"])[0] if row["failed"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if str(route_exit) != "none":
            reasons.append("no readable summary of the route's steps (%s)" % type(exc).__name__)
    if str(route_exit) == "0" and str(gate) != "0":
        try:
            refused = [str(r) for r in _json(Path(root) / "QUALIFICATION_DECISION.json")["reasons"]]
        except (OSError, ValueError, KeyError, TypeError):
            refused = []
        reasons.append("every step passed, but the evidence was refused (gate %s)%s"
                       % (gate, ": " + refused[0][:300] if refused else ""))
    try:
        with open(evidence / "S015_isolation.jsonl", encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line, parse_float=Decimal) if line.strip() else {}
                if row.get("checkpoint") == "TIMING" and row.get("test") in ids:
                    name = ci_scope.canonical(row["test"])
                    measured[name] = weight(row["phases"], row["test"] == ids[-1])
    except Exception as exc:  # timings are a by-product: an unreadable row leaves the path unmeasured, and says so
        reasons.append("timings unreadable (%s)" % type(exc).__name__)
    if len(measured) != len(ids):
        reasons.append("%d of %d tests have a timing" % (len(measured), len(ids)))
    passed = str(route_exit) == "0" and str(gate) == "0" and not reasons
    passed = passed and not failed_steps and not any(row["failed"] for row in not_ok)
    return {"schema": PART_SCHEMA, "workflow": WORKFLOW, "commit": commit, "run": run, "attempt": attempt,
            "part": part, "parts": total, "route_exit": str(route_exit), "gate": str(gate), "passed": passed,
            "reasons": reasons, "ids": ids, "kept_ids": scope.get("kept_ids", []),
            "kept_digest": scope.get("kept_digest"), "left_out_count": scope.get("excluded_count"),
            "not_ok": not_ok, "failed_steps": failed_steps, "measured_ms": measured}


def combine(records, commit, tree, run, attempt, scope, between=None, last_green="", jobs="success",
            github_commit=None):
    """Join the paths' records. Returns (record, timings). jobs is GitHub's word for the paths' jobs, and github_commit
    the commit that GitHub ties the run to: main's newest at the start, whatever commit was typed."""
    total = scope["full"]["parts"]
    reasons, by_part = [], {}
    for item in records:
        ok = (isinstance(item, dict) and item.get("schema") == PART_SCHEMA and item.get("workflow") == WORKFLOW
              and type(item.get("part")) is int)
        if not ok or tuple(item.get(k) for k in ("commit", "run", "attempt", "parts")) != (commit, run, attempt, total):
            reasons.append("a record is not a path of this run, attempt and commit")
        elif item["part"] in by_part or not 1 <= item["part"] <= total:
            reasons.append("path %s is reported twice or does not exist" % item["part"])
        else:
            by_part[item["part"]] = item
    absent = [k for k in range(1, total + 1) if k not in by_part]
    if absent:
        reasons.append("no record from path(s) %s: never started, cancelled, or stopped before the tests. This page "
                       "cannot tell which" % ", ".join(map(str, absent)))
    kept, left_out, seen, failed, steps, measured, paths = None, None, {}, [], [], {}, []
    for number in sorted(by_part):
        item = by_part[number]
        if kept is None:
            kept, left_out = item["kept_ids"], item["left_out_count"]
        if (item["kept_ids"] != kept or item["kept_digest"] != ci_scope.digest(kept)
                or item["left_out_count"] != left_out):
            reasons.append("path %d saw a different full set" % number)
        for test_id in item["ids"]:
            if test_id in seen:
                reasons.append("%s ran on paths %d and %d" % (test_id, seen[test_id], number))
            seen[test_id] = number
        if not item["passed"]:
            broke = sum(1 for entry in item["not_ok"] if entry["failed"]), len(item["failed_steps"])
            detail = ["%d test(s) and %d step(s) failed" % broke] if any(broke) else []
            detail += [STOPPED] if item["route_exit"] == "none" else []
            detail += item["reasons"] or ([] if detail else ["the route ended with a failure and named nothing"])
            reasons.append("path %d did not pass (route exit %s, gate %s): %s"
                           % (number, item["route_exit"], item["gate"], "; ".join(detail)))
        failed += [dict(entry, path=number) for entry in item["not_ok"]]
        steps += [dict(entry, path=number) for entry in item["failed_steps"]]
        measured.update(item["measured_ms"])
        ms = sum(item["measured_ms"].values())
        paths.append({"path": number, "tests": len(item["ids"]), "measured_ms": ms, "over_aim": ms >= AIM_MS,
                      "passed": item["passed"]})
    kept = kept or []
    if not absent and set(seen) != set(kept):
        reasons.append("%d test(s) of the full set ran on no path, and %d ran outside it"
                       % (len(set(kept) - set(seen)), len(set(seen) - set(kept))))
    archived = set(ci_scope.archived_ids(scope))
    names = [ci_scope.canonical(test_id) for test_id in kept]
    if by_part and not archived <= set(names):
        reasons.append("the full set does not hold every archived test")
    if jobs != "success" and not reasons:
        reasons.append("GitHub says '%s' for the paths' jobs, although every record passed" % (jobs or "nothing"))
    # The route's exit 1 is a failed step, and 3 is a path that did not clean up. Both are failures, named or not.
    broken = (steps or any(entry["failed"] for entry in failed)
              or any(item["route_exit"] in ("1", "3") for item in by_part.values()))
    verdict = "GREEN" if not reasons else "RED" if broken else "INCOMPLETE"
    complete = bool(names) and set(measured) == set(names)
    record = {
        "schema": RECORD_SCHEMA, "workflow": WORKFLOW, "check": CHECK, "event": "workflow_dispatch",
        "verdict": verdict, "commit": commit, "github_commit": github_commit, "tree": tree, "run": run, "attempt": attempt,
        "paths_declared": total,
        "full_set": {"tests": len(names), "digest": ci_scope.digest(kept),
                     "landing_set": sum(1 for name in names if name not in archived),
                     "archived_set": sum(1 for name in names if name in archived)},
        "left_out": {"tests": left_out, "why": LEFT_OUT % " and ".join(scope["open_groups"])},
        "reasons": reasons, "not_ok": failed, "failed_steps": steps, "paths": paths, "aim_ms": AIM_MS,
        "paths_over_aim": [row["path"] for row in paths if row["over_aim"]],
        "timings_complete": complete, "measured_total_ms": sum(measured.values()),
        "last_green": last_green or None, "since_last_green": between,
    }
    timings = {"schema": TIMINGS_SCHEMA, "basis": "legacy_weight", "commit": commit, "run": run, "attempt": attempt,
               "complete": complete, "measured_ms": dict(sorted(measured.items()))}
    return record, timings


def _code(text):
    # In a table cell and shown as written: a "<" would otherwise be read as a tag and vanish from the page
    text = " ".join(str(text).replace("|", "/").replace("`", "'").split())
    return "`%s`" % text if text else ""


def _grouped(entries, keys, total):
    # One row for the same thing on several paths: [(paths in words, entry)]
    groups = {}
    for entry in entries:
        groups.setdefault(tuple(entry[key] for key in keys), []).append(entry)
    for same in groups.values():
        where = sorted({entry["path"] for entry in same})
        yield "all" if len(where) == total > 1 else ", ".join(map(str, where)), same[0]


def next_step(record):
    # What to do now, in the words that stand first on the page and in GitHub's own annotation
    words = NEXT[record["verdict"]]
    return words % record["commit"] if record["verdict"] == "GREEN" else words


def other_commit(record):
    # GitHub puts the run's check on this commit. When it is not the one tested, the reader is told at once
    if record["github_commit"] == record["commit"]:
        return ""
    if record["verdict"] != "GREEN" and record["github_commit"]:
        return "GitHub shows this run on commit `%s`. The requested commit was `%s`." % (
            record["github_commit"], record["commit"])
    if not record["github_commit"]:
        return ("The record does not say which commit GitHub shows this run on. The requested commit was `%s`."
                % record["commit"])
    return "GitHub shows this run on commit `%s`. That commit was not tested. Only `%s` was." % (
        record["github_commit"], record["commit"])


def annotation(record):
    # The line that GitHub turns into an annotation of the run: the verdict, and what to do
    kind, text = "notice" if record["verdict"] == "GREEN" else "error", next_step(record)
    text = " ".join(filter(None, (text, other_commit(record)))).replace("`", "")
    return ("::%s title=Full run %s::%s The whole page is the last section of this run's summary."
            % (kind, record["verdict"], text))


def page(record):
    """The one page a person reads: the verdict and what to do, then what failed, where, and what stands behind it."""
    full, n, total = record["full_set"], "{:,}".format, record["paths_declared"]
    failed = [entry for entry in record["not_ok"] if entry["failed"]]
    others = [entry for entry in record["not_ok"] if not entry["failed"]]
    skipped = len({entry["id"] for entry in others if entry["result"] == "skipped"})
    lines = ["# Full run: %s" % record["verdict"], "", "**%s**" % next_step(record), ""]
    if other_commit(record):
        lines += ["**%s**" % other_commit(record), ""]
    if record["verdict"] == "GREEN":
        lines += ["Every path passed. Together they ran every test of the full set once%s." % (
            ", except %d that a list permits to be skipped, named below" % skipped if skipped else ""), ""]
    elif record["verdict"] == "RED":
        lines += ["Failures identified by name: %d test(s) and %d step(s)." % (
            len({(e["step"], e["id"]) for e in failed}), len({e["step"] for e in record["failed_steps"]})), ""]
    else:
        lines += ["Something is missing, and no failure is known. What is missing is named below. " + AGAIN, ""]
    if failed:
        lines += ["## Tests that failed", "", "| Path | Test | What happened | First line of the error |",
                  "|---|---|---|---|"]
        lines += ["| %s | `%s`%s | %s | %s |" % (
            where, e["id"], "" if e["step"] == SUITE else " (step %s)" % e["step"],
            IN_WORDS.get(e["result"], e["result"]), _code(e["exception"][:160]) or "none in the log")
            for where, e in _grouped(failed, ("step", "id", "result", "exception"), total)] + [""]
    if record["failed_steps"]:
        lines += ["## Steps that failed", "", "| Path | Step | Why |", "|---|---|---|"]
        lines += ["| %s | %s | %s |" % (where, e["step"], _code(e["reason"]))
                  for where, e in _grouped(record["failed_steps"], ("step", "reason"), total)] + [""]
    if record["reasons"]:
        lines += ["## Why it is not green", ""] + ["- " + " ".join(r.split()) for r in record["reasons"]] + [""]
    if others:
        lines += ["## Tests that did not run to their end", "", "| Path | Test | What happened |", "|---|---|---|"]
        lines += ["| %s | `%s` | %s |" % (where, e["id"], IN_WORDS.get(e["result"], e["result"]))
                  for where, e in _grouped(others, ("id", "result"), total)] + [""]
    lines += ["## Run details", "",
              "Main commit `%s`, tree `%s`. Workflow \"%s\", run %s, attempt %s, started by hand."
              % (record["commit"], record["tree"], WORKFLOW, record["run"], record["attempt"]), "",
              "This is the full run. It is not a release's check, and a release's green check is not this one.", "",
              "- Tests in the full set: %s (%s of the landing set, %s of the archived set)."
              % (n(full["tests"]) if full["tests"] else "unknown",
                 n(full["landing_set"]) if full["tests"] else "unknown",
                 n(full["archived_set"]) if full["tests"] else "unknown"),
              "- Left out: %s %s" % (record["left_out"]["tests"] if record["left_out"]["tests"] is not None else "unknown",
                                   record["left_out"]["why"]),
              "- Paths: %d declared, %d reported. Measured weight: %s ms."
              % (total, len(record["paths"]), n(record["measured_total_ms"])), "",
              "## What came after the last green full run", ""]
    if record["since_last_green"] is None:
        lines += ["No last green commit was typed at the start, so none is listed.", ""]
    else:
        lines += ["As typed at the start, and not checked, the last green full run was on `%s`. Main commits after it, "
                  "up to this one, newest first (%d):" % (record["last_green"], len(record["since_last_green"])), ""]
        lines += ["- `%s`" % sha for sha in record["since_last_green"]] + [""]
    lines += ["## The paths", "", "| Path | Tests | Measured ms | Passed |", "|---:|---:|---:|---|"]
    lines += ["| %d | %d | %s%s | %s |" % (row["path"], row["tests"], n(row["measured_ms"]),
                                         " (at or over %s)" % n(record["aim_ms"]) if row["over_aim"] else "",
                                         "yes" if row["passed"] else "NO") for row in record["paths"]]
    lines += ["", "Timings are complete: %s. They are prices for the next placement of both sets; a path over the aim "
              "is re-placed, it does not make the run red." % ("yes" if record["timings_complete"] else "NO"), ""]
    return "\n".join(lines)


def _write(path, text):
    with open(path, "x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def main(argv):
    try:
        if argv[:1] == ["start"] and len(argv) == 4:
            start(argv[1], argv[2], argv[3])
            return 0
        if argv[:1] == ["part"] and len(argv) == 9:
            root, commit, run, attempt, part, total, route_exit, gate = argv[1:]
            require(is_commit(commit) and all(re.fullmatch("[1-9][0-9]*", v) for v in (run, attempt, part, total)),
                    "Malformed path identity.")
            record = part_record(root, commit, run, attempt, int(part), int(total), route_exit, gate)
            _write(os.path.join(root, "FULL_RUN_PART.json"), json.dumps(record, indent=1, default=int) + "\n")
            print("Path %s/%s passed: %s" % (part, total, record["passed"]))
            return 0
        if argv[:1] == ["record"] and len(argv) == 10:
            folder, commit, run, attempt, out, last_green, between, jobs, github_commit = argv[1:]
            require(is_commit(commit) and is_commit(github_commit), "Malformed commit.")
            records = []
            for path in sorted(Path(folder).glob("**/FULL_RUN_PART.json")):
                try:
                    records.append(_json(path))
                except (OSError, ValueError):
                    records.append(None)
            scope = ci_scope.load_scope()
            require(scope["version"] in (4, 5), "This commit has no map for a full run.")
            record, timings = combine(records, commit, _git("rev-parse", commit + "^{tree}"), run, attempt, scope,
                                      json.loads(between), last_green, jobs, github_commit)
            _write(os.path.join(out, "FULL_RUN_RECORD.json"), json.dumps(record, indent=1, default=int) + "\n")
            _write(os.path.join(out, "FULL_RUN_TIMINGS.json"), json.dumps(timings, indent=1, default=int) + "\n")
            _write(os.path.join(out, "FULL_RUN.md"), page(record))
            print("Full run verdict: " + record["verdict"])
            print(annotation(record))
            return 0 if record["verdict"] == "GREEN" else 1
        raise Refusal("Usage: ci_full_run.py start|part|record, as the full-run workflow calls it.")
    except Refusal as refusal:
        print("Full run refusal: %s" % refusal, file=sys.stderr)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write("Full run refusal: %s\n" % refusal)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
