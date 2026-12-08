"""Price the candidate with main's code and bind the result to every S015 part."""
import ast
from contextlib import redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from verification.ci_budget import BudgetError, _inventory, _read
from verification.ci_budget_decision import decide_ci
from verification.push_kit.commit_push_unit import error_tail

MODULES = ("verification.ci_budget_checks", "verification.ci_budget_gate_checks",
           "verification.ci_budget_run_checks", "verification.ci_budget_ci_checks",
           "verification.push_kit.KIT_CHECKS")
RETRY = "re-run all jobs, not only the failed ones"
FLOW = ".github/workflows/s015-verification.yml"


class Incomplete(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Incomplete(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def packed(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()


def wire(value):
    return json.loads(packed(value))


def git(root, *args):
    try:
        return subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError("Git object read failed") from error


def blob(root, commit, path, *, optional=False):
    entry = git(root, "ls-tree", "-z", commit, "--", path)
    if optional and not entry:
        return None
    match = re.fullmatch(rb"100(?:644|755) blob ([a-f0-9]{40})\t" + re.escape(path.encode()) + rb"\x00", entry)
    if not match:
        raise OSError("Expected one regular Git blob")
    return git(root, "cat-file", "blob", match[1].decode())


def oid(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{40}", value) and value != "0" * 40


def identity(env, event, base, head, tree, on_main):
    kind = env["GITHUB_EVENT_NAME"]
    repo = env["GITHUB_REPOSITORY"]
    require(event["repository"]["full_name"] == repo, "Different event repository")
    require(all(oid(v) for v in (base, head, tree, env["GITHUB_SHA"])), "Missing or malformed commit or tree")
    require(on_main, "Budget base is outside main history")
    if kind == "pull_request":
        pr = event["pull_request"]
        require(pr["base"]["repo"]["full_name"] == repo and pr["base"]["sha"] == base
                and pr["head"]["sha"] == head, "Pull request base or head mismatch")
    elif kind == "push":
        require(event["ref"] == "refs/heads/main" and event["before"] == base
                and event["after"] == head == env["GITHUB_SHA"], "Main predecessor or head mismatch")
    elif kind == "workflow_dispatch":
        require(head == env["GITHUB_SHA"], "Dispatch head mismatch")
    else:
        raise Incomplete("Unsupported event")
    for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
        require(re.fullmatch("[1-9][0-9]*", env[key]), "Invalid run or attempt")
    return dict(repository=repo, event=kind, base=base, head=head, tree=tree,
                run=env["GITHUB_RUN_ID"], attempt=env["GITHUB_RUN_ATTEMPT"],
                workflow=env["GITHUB_WORKFLOW"], event_sha=env["GITHUB_SHA"])


def expected_tests(read):
    names, present = [], []
    for module in MODULES:
        data = read(module.replace(".", "/") + ".py")
        if data is None:
            continue
        present.append(module)
        tree = ast.parse(data)
        found = [f"{module}.{cls.name}.{fn.name}" for cls in tree.body if isinstance(cls, ast.ClassDef)
                 for fn in cls.body if isinstance(fn, ast.FunctionDef) and fn.name.startswith("test_")]
        names.extend(found)
    require(len(names) == len(set(names)), "Duplicate fixture definition")
    return sorted(names), present


def report_retired(required, tests):
    for name in sorted(set(required) - set(tests)):
        publish("warning: reviewed fixture removed or renamed `" + name + "`")


def assignments(scope, raw, kept):
    normal, retained = scope["assign"], scope.get("assign_retained", {})
    require(not normal.keys() & retained.keys(), "Overlapping placement maps")
    names = [n.removeprefix("tests.") for n in raw]
    require(len(names) == len(set(names)), "Duplicate discovery ID")
    exceptions = set(scope["retained"])
    require(exceptions <= set(names) and {n.split(".")[0] for n in exceptions} == retained.keys(),
            "Missing retained method or placement")
    expected = [n for n, name in zip(raw, names) if name.split(".")[0] not in scope["excluded"] or name in exceptions]
    require(expected == kept, "Kept roster differs from candidate scope")
    return normal | retained


def make_record(ident, read, scope, raw, kept, fixtures):
    placements = assignments(scope, raw, kept)
    try:
        decision = decide_ci(ident["base"], read, kept, placements, scope["parts"])
    except BudgetError as exc:
        raise Incomplete("Invalid base prices, policy or candidate placement") from exc
    projections = {}
    for part in range(1, scope["parts"] + 1):
        ids = [n for n in kept if placements[n.removeprefix("tests.").split(".")[0]] == part]
        projections[str(part)] = {"count": len(ids), "digest": digest("\n".join(ids).encode())}
    reasons = []
    if decision["priced"]["hard_exceeded"]:
        reasons.append("Priced part above hard limit")
    if decision["priced"]["capacity_exceeded"]:
        reasons.append("Priced suite above capacity")
    if ident["event"] == "workflow_dispatch":
        reasons.append("Manual dispatch is diagnostic only")
    print("Unmeasured since inventory:", decision["fallback"]["count"], "at",
          decision["limits"]["unmeasured_ms"], "ms each. By part", decision["fallback"]["count_by_part"])
    return wire({"schema": "tar8.run/1", "identity": ident, "fixtures": fixtures,
                 "projections": projections, "decision": decision, "reasons": reasons})


def check_jobs(budget, parts):
    require(budget == "success" and parts == "success", "A required job did not pass")


def read_artifact(path):
    require(path.is_file() and not path.is_symlink(), "Budget artifact absent")
    with path.open("rb") as stream:
        return _read(stream.read())


def combine(record, ident, read, scope, fixtures, collections):
    require(record["identity"] == ident, "Budget identity or attempt mismatch. " + RETRY)
    decision = record["decision"]
    require(decision["verdict"] == "PASS", "Budget verdict did not pass")
    total = scope["parts"]
    require(len(collections) == total and total > 0, "Missing part evidence")
    for number, collection in enumerate(collections, 1):
        evidence = collection["ci_scope"]
        kept = evidence["kept_ids"]
        fingerprint = digest("\n".join(kept).encode())
        require(evidence["part"] == f"{number}/{total}" and evidence["kept_count"] == len(kept)
                and fingerprint == evidence["kept_digest"] == decision["roster"]["kept_digest"]
                and len(kept) == decision["roster"]["kept_count"], "Part roster differs from budget")
        placements = assignments(scope, evidence["discovered_ids"], kept)
        selected = [n for n in kept if placements[n.removeprefix("tests.").split(".")[0]] == number]
        require(collection["ids"] == selected and evidence["selected_count"] == len(selected)
                and evidence["selected_digest"] == digest("\n".join(selected).encode()), "Wrong part projection")
    actual = make_record(ident, read, scope, evidence["discovered_ids"], kept, fixtures)
    require(packed(record) == packed(actual), "Budget decision differs from recomputed evidence")


def summary(decision):
    priced = decision["priced"]
    lines = ["### CI budget " + decision["verdict"],
             "Fallback count " + str(decision["fallback"]["count"]),
             "Removed ms by base part " + json.dumps(decision["removed_ms_by_base_part"]),
             f"Priced {priced['suite_ms']} ms of {priced['capacity_ms']} ms",
             f"Projected {decision['projected']['suite_ms']} ms including fallback",
             "Priced hard excess " + str(priced["hard_exceeded"]),
             "Priced suite excess " + str(priced["capacity_exceeded"])]
    if decision["verdict"] == "PASS" and decision["projected"]["target_exceeded"]:
        lines.append("warning: projected target exceeded " + str(decision["projected"]["target_exceeded"]))
    return "\n\n".join(lines)


def publish(message, failure=False):
    print(message, file=sys.stderr if failure else sys.stdout)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(message, file=stream)


def copy_requirements(temp, base, commit):
    """Mirror the local include graph using only regular files from the event base."""
    done, active = set(), set()

    def copy(path):
        if path in done:
            return
        require(path not in active, "Recursive requirements include " + path)
        active.add(path)
        try:
            data = blob(base, commit, path)
        except OSError as exc:
            raise Incomplete("Cannot read base requirements file " + path) from exc
        target = temp / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        for line in data.decode("utf-8-sig").splitlines():
            line = re.split(r"\s+#", line.strip(), maxsplit=1)[0].strip()
            if not line.startswith(("-r", "--requirement")):
                continue
            match = re.fullmatch(r"(?:-r\s*|--requirement(?:\s+|=))([\w./-]+)", line)
            require(match, "Invalid local requirements include in " + path)
            name = Path(match[1])
            require(not name.is_absolute() and ".." not in name.parts and name.parts,
                    "Unsafe requirements include in " + path)
            copy((Path(path).parent / name).as_posix())
        active.remove(path)
        done.add(path)

    root = "requirements-verification.txt"
    copy(root)
    return temp / root


def diagnostic(raw):
    """Use the kit filter before printing child text as inert console lines."""
    with redirect_stderr(io.StringIO()) as safe:
        error_tail(raw, os.environ)
    for line in safe.getvalue().splitlines():
        print("budget | " + "".join(c for c in line if c.isprintable()).replace("##[", "# ["),
              file=sys.stderr)


def driver_failure():
    diagnostic(traceback.format_exc(limit=-6).encode("utf-8", "replace"))


def child_status(result):
    if result.returncode:
        diagnostic(result.stdout or b"")
        require(result.returncode != 2, "Offline fixture import, roster or assertion failure")
        raise Incomplete("Candidate discovery, matrix or selector failed")


def probe(head, base, commit, modules):
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LD_LIBRARY_PATH", "HOME") if k in os.environ}
    with tempfile.TemporaryDirectory() as folder:
        temp = Path(folder)
        requirements = copy_requirements(temp, base, commit)
        subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--disable-pip-version-check",
                        "--no-cache-dir", "--require-hashes", "-r", str(requirements)],
                       cwd=temp, env=env, check=True, timeout=360)
        path = temp / "observations.json"
        child = Path(__file__).with_name("ci_budget_probe.py")
        try:
            result = subprocess.run([sys.executable, "-I", "-B", str(child), str(path), *modules],
                                    cwd=head, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=240)
        except subprocess.TimeoutExpired as exc:
            diagnostic(exc.output or b"")
            raise
        child_status(result)
        return read_artifact(path)


TIMINGS = "verification/ci_timings.json"


def only_inventory(parent_root, parent, root, commit):
    """Compare raw trees even when the head checkout is shallow."""
    header = git(root, "cat-file", "commit", commit).split(b"\n\n", 1)[0]
    parents = [line[7:] for line in header.splitlines() if line.startswith(b"parent ")]
    if parents != [parent.encode()]:
        return False

    def other_files(folder, sha):
        entries = git(folder, "ls-tree", "-r", "-z", sha).split(b"\0")
        return [row for row in entries if row and row.partition(b"\t")[2] != TIMINGS.encode()]

    return other_files(parent_root, parent) == other_files(root, commit)


def sole(root, commit):
    header = git(root, "cat-file", "commit", commit).partition(b"\n\n")[0]
    parents = [line[7:].decode() for line in header.splitlines() if line.startswith(b"parent ")]
    return parents[0] if len(parents) == 1 else None


def parse_repair(marker):
    common = {"kind", "base", "head", "tree", "evidence", "run", "attempt"}
    extra = {"GO1": {"good", "reversible", "direction"}, "GO2": {"source", "rebuilt"}}

    def unique(items):
        result = {}
        for key, value in items:
            label = key if key in common | extra["GO1"] | extra["GO2"] else "unknown field"
            require(key not in result, "TAR8_REPAIR duplicate field " + label)
            result[key] = value
        return result

    try:
        proof = json.loads(marker, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise Incomplete("TAR8_REPAIR root: invalid JSON") from None
    require(type(proof) is dict, "TAR8_REPAIR root: expected a JSON object")
    require(proof.get("kind") in ("GO1", "GO2"), "TAR8_REPAIR kind: expected GO1 or GO2")
    fields = common | extra[proof["kind"]]
    for key in sorted(fields):
        require(key in proof, "TAR8_REPAIR missing field " + key)
        value = proof[key]
        if key in ("base", "head", "tree", "good", "source"):
            require(oid(value), f"TAR8_REPAIR {key}: expected a nonzero lowercase commit or tree ID")
        elif key in ("evidence", "direction", "rebuilt"):
            require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value),
                    f"TAR8_REPAIR {key}: expected a SHA-256 digest")
        elif key in ("run", "attempt"):
            require(type(value) is int and value > 0, f"TAR8_REPAIR {key}: expected a positive integer")
        elif key == "reversible":
            require(type(value) is bool, "TAR8_REPAIR reversible: expected a boolean")
    require(set(proof) == fields, "TAR8_REPAIR root: unexpected field for this kind")
    return proof


def repair_route(base, head, ident, current, candidate, marker):
    marker = marker.strip()
    proof = parse_repair(marker) if marker else None
    before, after = ident["base"], ident["head"]
    prior = sole(base, before)
    previous_tree = git(base, "rev-parse", prior + "^{tree}").decode().strip() if prior else None
    exact = previous_tree == ident["tree"] and git(base, "rev-parse", before + "^{tree}").decode().strip() != previous_tree
    if not marker:
        if exact:
            print(f"NOTICE exact revert of {before} to the tree of {prior}. Ordinary review applies. No GO1 authority.")
        return None
    require(ident["event"] in ("push", "pull_request") and ident["repository"] == "alchemyofacceptance/INTEVIA",
            "Repair needs the INTEVIA PR or main push")
    require(proof["base"] == before and proof["head"] == after and proof["tree"] == ident["tree"],
            "TAR8_REPAIR base/head/tree: Repair authority does not bind this base, candidate and tree")
    require(sole(head, after) == before, "Repair must have exactly the current main as parent")
    require(re.fullmatch("[0-9a-f]{64}", proof["evidence"]), "Missing repair evidence digest")
    require(all(type(proof[k]) is int and proof[k] > 0 for k in ("run", "attempt")), "Invalid repair run or attempt")
    if proof["kind"] == "GO1":
        require(exact and proof["good"] == prior, "TAR8_REPAIR good/tree: GO1 requires the exact preceding good tree")
        require(proof["attempt"] >= 2 and proof["reversible"] is True, "TAR8_REPAIR attempt/reversible: GO1 needs a failed full retry and reversible change")
        require(re.fullmatch("[0-9a-f]{64}", proof["direction"]), "Missing Human direction digest")
    else:
        require(proof["kind"] == "GO2", "Unknown repair authority")
        source, fixed = _inventory(current), _inventory(candidate)
        origin = source["source_commit"]
        require(prior == origin and only_inventory(base, origin, base, before),
                "GO2 requires an original inventory-only refresh, never a correction")
        require(blob(base, origin, TIMINGS) != current, "GO2 parent did not change prices")
        require(candidate != current and only_inventory(base, before, head, after),
                "GO2 must change the inventory alone")
        require((origin, source["source_run"], source["attempt"]) ==
                (proof["source"], proof["run"], proof["attempt"]) ==
                (fixed["source_commit"], fixed["source_run"], fixed["attempt"]),
                "TAR8_REPAIR source/run/attempt: GO2 requires the same original commit, run and attempt")
        require(digest(candidate) == proof["rebuilt"], "TAR8_REPAIR rebuilt: GO2 differs from the reviewed rebuild")
    ident["repair"] = dict(kind=proof["kind"], evidence=proof["evidence"], authority=digest(marker.encode()))
    print(f"{proof['kind']} evidence {proof['evidence']} run {proof['run']} attempt {proof['attempt']} "
          f"bound to {before} -> {after}. Normal checks and acceptance still required.")
    return proof["kind"]


def refresh_state(base, head, ident, current, candidate):
    """Main accepts prices by landing a reviewed inventory-only child of their source."""
    before, after = ident["base"], ident["head"]
    if ident["event"] == "workflow_dispatch":
        return None
    source = _inventory(current)
    if candidate == current:
        # GS permits ordinary landings between unit refreshes.
        print(f"Unchanged timing inventory. Pricing from main base {before} "
              f"using measurements from commit {source['source_commit']} "
              f"run {source['source_run']} attempt {source['attempt']}.")
        return None
    parent_line = git(base, "rev-list", "--parents", "-n", "1", before).decode().split()
    accepted = (parent_line == [before, source["source_commit"]]
                and only_inventory(base, source["source_commit"], base, before)
                and blob(base, source["source_commit"], TIMINGS) != current)
    if not accepted and _inventory(candidate)["source_commit"] == before and len(parent_line) == 2:
        parent = parent_line[1]
        if parent and parent != source["source_commit"] and only_inventory(base, parent, base, before):
            earlier = _inventory(blob(base, parent, TIMINGS))
            require(earlier["source_commit"] != source["source_commit"],
                    "Corrected inventory cannot be refreshed again")
    require(not accepted, f"Refresh already landed at {before}. Do not refresh a refresh.")
    proposal = _inventory(candidate)
    require(proposal["source_commit"] == before and only_inventory(base, before, head, after),
            f"Invalid refresh for {before}. Submit its inventory alone as a direct child of that source.")
    return proposal


def verify_refresh(record, proposal):
    decision = record["decision"]
    if proposal is not None:
        rows = decision["projected"]["charges"]
        require(proposal["parts"] == decision["parts"] and
                {k: v["part"] for k, v in proposal["tests"].items()} == {k: v["part"] for k, v in rows.items()},
                "Refresh inventory differs from the kept roster or placement")
        label = "Corrective inventory proposal for " if record.get("identity", {}).get("repair", {}).get("kind") == "GO2" else "Inventory-only proposal for "
        publish(label + proposal["source_commit"] + " run " +
                str(proposal["source_run"]) + " attempt " + str(proposal["attempt"]) +
                ". Before acceptance compare its digest with the independent main evidence rebuild.")
        return
    excess = decision["priced"]["target_exceeded"]
    if excess:
        publish("Price warning only. Priced parts over target " + str(excess))


def age_notice(base, commit, inventory):
    source = _inventory(inventory)
    measured = source["source_commit"]
    try:
        history = git(base, "rev-list", "--first-parent", commit).decode().splitlines()
        distance = history.index(measured)
        age = f"landings since measurement through base={distance}, strictly between={max(0, distance - 1)}"
    except (OSError, ValueError):
        age = "age unknown: measurement missing from readable first-parent history"
    print(f"Price source commit {measured} run {source['source_run']} attempt {source['attempt']} "
          f"event base {commit}, {age}. VC reviews prices at unit P0.")


def main(mode):
    env = os.environ
    temp = Path(env["RUNNER_TEMP"])
    base, head = Path("trusted").resolve(), Path("head").resolve()
    base_sha = git(base, "rev-parse", "HEAD").decode().strip()
    candidate = git(head, "rev-parse", "HEAD").decode().strip()
    tree = git(head, "rev-parse", "HEAD^{tree}").decode().strip()
    try:
        git(base, "merge-base", "--is-ancestor", base_sha, "refs/remotes/origin/main")
        on_main = True
    except OSError:
        on_main = False
    event = _read(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    ident = identity(env, event, base_sha, candidate, tree, on_main)
    if ident["event"] == "push":
        git(base, "merge-base", "--is-ancestor", base_sha, candidate)
        git(base, "merge-base", "--is-ancestor", candidate, "refs/remotes/origin/main")
    if ident["event"] == "workflow_dispatch":
        parents = git(base, "rev-list", "--parents", "-n", "1", candidate).decode().split()
        require(parents == [candidate, base_sha], "Dispatch needs a single verified parent")
    ident["workflow_sha256"] = digest(blob(head, candidate, FLOW))
    scope_raw = blob(head, candidate, "verification/ci_scope.json")
    ident["scope_sha256"] = digest(scope_raw)
    scope = _read(scope_raw)

    inputs = {path: blob(base, base_sha, path) for path in
              ("verification/ci_budget_policy.json", "verification/ci_timings.json")}
    ident["code_sha256"] = {name: digest((Path(__file__).parent / name).read_bytes()) for name in
                            ("ci_budget.py", "ci_budget_decision.py", "ci_budget_ci.py", "ci_budget_probe.py",
                             "push_kit/commit_push_unit.py")}

    def read(commit, path):
        require(commit == base_sha, "Wrong requested base")
        return base_sha, path, inputs[path]

    age_notice(base, base_sha, inputs[TIMINGS])
    next_raw = blob(head, candidate, TIMINGS, optional=True)
    require(next_raw is not None, "Candidate is missing verification/ci_timings.json")
    try:
        repair = repair_route(base, head, ident, inputs[TIMINGS], next_raw, env.get("TAR8_REPAIR", ""))
        if repair == "GO1":
            proposal = None
        elif repair == "GO2":
            proposal = _inventory(next_raw)
        else:
            proposal = refresh_state(base, head, ident, inputs[TIMINGS], next_raw)
    except BudgetError as exc:
        raise Incomplete("Malformed timing inventory for base " + base_sha + ". Check timing fields and prices.") from exc
    ident["refresh"] = {"inventory_sha256": digest(next_raw),
                        "state": "proposal" if proposal is not None else "diagnostic" if
                        ident["event"] == "workflow_dispatch" else "landed"}
    required, _ = expected_tests(lambda path: blob(base, base_sha, path, optional=True))
    tests, modules = expected_tests(lambda path: blob(head, candidate, path, optional=True))
    report_retired(required, tests)
    fixtures = {"count": len(tests), "sha256": digest(packed(tests))}
    if mode == "decide":
        observed = probe(head, base, base_sha, modules)
        require(observed["fixtures"] == tests, "Fixture execution roster differs from the reviewed modules")
        record = make_record(ident, read, scope, observed["raw"], observed["kept"], fixtures)
        with (temp / "CI_BUDGET.json").open("xb") as stream:
            stream.write(packed(record))
        publish(summary(record["decision"]) + "\n\nHistorical inventory " +
                json.dumps(record["decision"]["projected"]["source"], sort_keys=True) +
                "\n\nOffline checks " + str(len(tests)))
        require(ident["event"] != "workflow_dispatch", "Manual dispatch is diagnostic only")
        require(record["decision"]["verdict"] == "PASS", ", ".join(record["reasons"]) or "Budget failed")
        verify_refresh(record, proposal)
    else:
        require(mode == "combine", "Unknown budget mode")
        require(ident["event"] != "workflow_dispatch", "Manual dispatch cannot qualify")
        check_jobs(env.get("BUDGET_JOB"), env.get("PARTS_JOB"))
        proof = temp / "budget-proof" / "CI_BUDGET.json"
        require(proof.is_file(), "No budget artifact for this attempt. " + RETRY)
        record = read_artifact(proof)
        prefix = f"s015-verification-evidence-{candidate}-{ident['attempt']}-part"
        root = temp / "parts"
        names = [prefix + str(i) for i in range(1, scope["parts"] + 1)]
        require(root.is_dir() and {p.name for p in root.iterdir()} == set(names),
                "Part names or attempt differ. " + RETRY)
        collections = [read_artifact(root / name / "evidence/S015_collection.json") for name in names]
        combine(record, ident, read, scope, fixtures, collections)
        verify_refresh(record, proposal)
        publish("CI budget PASS. Every part matches the decision.")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:
        if not isinstance(exc, Incomplete):
            driver_failure()
        reason = str(exc) if isinstance(exc, Incomplete) else {
            OSError: "Base or candidate Git object unavailable",
            subprocess.TimeoutExpired: "Budget preparation or discovery timed out",
            subprocess.CalledProcessError: "Verification dependency installation failed",
        }.get(type(exc), "Invalid or incomplete budget evidence (" + type(exc).__name__ + ")")
        publish("Budget refusal: " + reason, True)
        if sys.argv[1:] == ["decide"]:
            failure = Path(os.environ["RUNNER_TEMP"]) / "CI_BUDGET.json"
            if not failure.exists():
                with failure.open("xb") as stream:
                    stream.write(packed({"schema": "tar8.incomplete/1", "reason": reason}))
        sys.exit(1)
