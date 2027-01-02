"""Verify and push one INTEVIA unit with TAR-8 admission before any new push.

v1.10 = v1.9 (87eb00289e98fb4e663d91f952665c231a51bfdd936abe2ed082c9ab3cfd2a48) + a *.pdf of the carrier is binary also where the base's
.gitattributes does not name it yet, because the landing itself brings that line (owed row C1-3009). ALPHA-50, 1 Jan 2027.

v1.9 = v1.8 (e1835eda5bb8f4eef38a782b0991b5d67e272fba43d60d48bf104dc4c9561246) with its own version label corrected: v1.8 printed
"COMMIT_PUSH_UNIT v1.7" and wrote kit_version 1.7 in its records (owed row C1-1238, capture KC2). No logic changed.

Run by the Making Engine from the repository root with the repo venv's Python. Never amends, never forces, never merges,
never opens a pull request and never starts a CI run. It creates the unit's branch at the base, writes the unit's paths from the
carrier, stages, commits, pushes (setting the upstream), and writes its record file.

  python -I commit_push_unit.py --unit <unit> --unit-sha256 <digest> --message <file> --carrier <folder> --check-only
  python -I commit_push_unit.py --unit <unit> --unit-sha256 <digest> --message <file> --carrier <folder> --commit-only
  python -I commit_push_unit.py --unit <unit> --unit-sha256 <digest> --message <file> --carrier <folder>
Argument counts after script name are 9, 9 and 8. Check-only and commit-only do not push.
On push only, optionally append all four pairs below (16 arguments after the script in total).
  --timings-out <TIMINGS_OUT.json> --timings-sha256 <digest> --box-summary <SUMMARY.json> --summary-sha256 <digest>
Omit all four for unmeasured charging. A supplied pair must bind the verified candidate tree.
Rehearsal only: --record <path> (default: the unit file's record_file under --staging-root).
For earlier capture history including DU, DV, EU, FA and FA2 see v1.6.
Changed-code tests remain a separate Human-launched step. Final authority remains with Carmian Owen.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import tempfile
import time
import traceback
import math
from contextlib import contextmanager
import sys
from pathlib import Path

KIT_VERSION = "1.10"
DEFAULT_STAGING_ROOT = r"C:\Users\Carewen\INTEVIA_AGENT_STAGING"
SCHEMA = "INTEVIA_UNIT_LANDING_v1"
# Set by load_unit() from the hash-checked unit file; nothing below is unit-specific.
UNIT_ID = UNIT_LABEL = BASE_LABEL = BASE = TREE = BRANCH = MESSAGE_SHA256 = TABLE_NAME = TABLE_SHA256 = RECORD_REL = None
# path: (status, base blob SHA-256 or None, candidate SHA-256 or None)
PATHS = {}
COUNTS = ""
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
AI_LINE = re.compile(rb"(?i)(co-authored-by|claude|anthropic|generated with|ai-generated)")


def sha(data):
    return hashlib.sha256(data).hexdigest()


_BINARY = {}


def binary(path):
    """True only when the repository's own attributes mark this path binary (v1.1)."""
    if path not in _BINARY:
        out = git("check-attr", "binary", "--", path)
        _BINARY[path] = out.strip().endswith(": binary: set") or path.lower().endswith(".pdf")
    return _BINARY[path]


def bad_cr(path, data):
    return b"\r" in data and not binary(path)


class Refusal(Exception):
    pass


def load_unit(path, expected):
    """Check the unit file's digest, then read the unit's constants from it. Refuses on any difference or malformed field."""
    global UNIT_ID, UNIT_LABEL, BASE_LABEL, BASE, TREE, BRANCH, MESSAGE_SHA256, TABLE_NAME, TABLE_SHA256, RECORD_REL, PATHS, COUNTS
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise Refusal(f"cannot read the unit file {path}: {exc.strerror}")
    actual = sha(raw)
    print(f"UNIT_FILE actual={actual} expected={expected} len={len(actual)}")
    if actual != expected:
        raise Refusal("the unit file digest differs; nothing was read from it")
    try:
        u = json.loads(raw.decode("utf-8"))
        _read_unit(u)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refusal(f"the unit file is malformed ({type(exc).__name__}: {exc})")


def _read_unit(u):
    global UNIT_ID, UNIT_LABEL, BASE_LABEL, BASE, TREE, BRANCH, MESSAGE_SHA256, TABLE_NAME, TABLE_SHA256, RECORD_REL, PATHS, COUNTS
    if u.get("schema") != SCHEMA:
        raise Refusal(f"the unit file's schema is {u.get('schema')!r}, expected {SCHEMA}")
    for k in ("base", "tree"):
        if not HEX40.match(str(u.get(k, ""))):
            raise Refusal(f"unit field {k} is not 40 lowercase hex")
    for k in ("message_sha256", "carrier_table_sha256"):
        if not HEX64.match(str(u.get(k, ""))):
            raise Refusal(f"unit field {k} is not 64 lowercase hex")
    if not re.match(r"^[a-z0-9][a-z0-9._/-]*$", str(u.get("branch", ""))) or u["branch"] in ("main", "master"):
        raise Refusal("unit field branch is missing, malformed or main")
    if not re.match(r"^[A-Z0-9_]+$", str(u.get("unit_id", ""))):
        raise Refusal("unit field unit_id is missing or malformed")
    paths = {}
    for row in u.get("paths", []):
        p, st, old, new = row.get("path"), row.get("status"), row.get("base_sha256"), row.get("candidate_sha256")
        ok = (isinstance(p, str) and p and not p.startswith("/") and ".." not in p.split("/") and "\\" not in p and p not in paths
              and ((st == "A" and old is None and HEX64.match(str(new))) or (st == "M" and HEX64.match(str(old)) and HEX64.match(str(new)))
                   or (st == "D" and HEX64.match(str(old)) and new is None)))
        if not ok:
            raise Refusal(f"unit path row {row!r} is malformed")
        paths[p] = (st, old, new)
    if not paths:
        raise Refusal("the unit file lists no paths")
    UNIT_ID, UNIT_LABEL, BASE_LABEL = u["unit_id"], str(u["unit_label"]), str(u["base_label"])
    BASE, TREE, BRANCH = u["base"], u["tree"], u["branch"]
    MESSAGE_SHA256, TABLE_NAME, TABLE_SHA256 = u["message_sha256"], str(u["carrier_table"]), u["carrier_table_sha256"]
    RECORD_REL = str(u["record_file"])
    PATHS = paths
    COUNTS = "{} A, {} M, {} D".format(*(sum(1 for v in PATHS.values() if v[0] == s) for s in "AMD"))
    print(f"UNIT {UNIT_ID} branch={BRANCH} base={BASE} tree={TREE} paths={len(PATHS)} ({COUNTS})")


def git(*args, raw=False, check=True):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    p = subprocess.run(["git", *args], capture_output=True, env=env)
    if check and p.returncode != 0:
        raise Refusal(f"git {args[0]} failed")
    return p.stdout if raw else p.stdout.decode("utf-8", "replace").strip()


def status_map():
    out = {}
    for line in git("status", "--porcelain", "--untracked-files=all", "--no-renames", raw=True).decode("utf-8", "replace").splitlines():
        out[line[3:].strip().strip('"').replace("\\", "/")] = line[:2]
    return out


def state_of(path):
    p = Path(path)
    return sha(p.read_bytes()) if p.is_file() else None


def working_is(which):
    """which: 'base' or 'cand'. True if every path is in that state."""
    for path, (st, old, new) in PATHS.items():
        want = old if which == "base" else new
        if state_of(path) != want:
            return False
    return True


def restore():
    for path, (st, old, new) in PATHS.items():
        p = Path(path)
        if st == "A":
            if p.is_file():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(git("cat-file", "blob", f"{BASE}:{path}", raw=True))
    git("reset", "-q", "--", *PATHS, check=False)
    print("RESTORED every path to the base; nothing committed")


def verify_commit(commit, message):
    parents = git("rev-list", "--parents", "-n", "1", commit).split()
    if parents[1:] != [BASE]:
        raise Refusal(f"commit parents {parents[1:]}, expected [{BASE}]")
    rows = [r.split("\t") for r in git("diff-tree", "-r", "--no-renames", "--no-commit-id", "--name-status", BASE, commit).splitlines() if r]
    status = {r[1]: r[0] for r in rows}
    if sorted(status) != sorted(PATHS):
        raise Refusal(f"commit changes {sorted(status)}, expected the {len(PATHS)} paths")
    blobs = {}
    for path, (st, _, new) in PATHS.items():
        if status[path] != st:
            raise Refusal(f"{path} has status {status[path]}, expected {st}")
        if st == "D":
            continue
        data = git("cat-file", "blob", f"{commit}:{path}", raw=True)
        if bad_cr(path, data) or sha(data) != new:
            raise Refusal(f"{path} is blob sha256 {sha(data)} in the commit, expected {new} with no CR")
        blobs[path] = git("rev-parse", f"{commit}:{path}")
    tree = git("rev-parse", f"{commit}^{{tree}}")
    if tree != TREE:
        raise Refusal(f"commit tree {tree}, expected {TREE}")
    raw = git("cat-file", "commit", commit, raw=True)
    body = raw.split(b"\n\n", 1)[1] if b"\n\n" in raw else b""
    if body != message:
        raise Refusal("the raw commit body differs from the message file")
    print(f"COMMIT_VERIFIED parent={BASE} paths={len(PATHS)} ({COUNTS}) blobs=MATCH tree={TREE} body=IDENTICAL_TO_FILE")
    return blobs


# Provisional until the VC measures discovery on the Governor's PC.
DISCOVERY_SECONDS = 120
GATE_SECONDS = 180
CLEANUP_SECONDS = 10


KILL_ON_CLOSE = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE


def _windows_job(proc):
    # The Python bootstrap cannot start its payload until the parent releases stdin.
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                    ("minimum", c.c_size_t), ("maximum", c.c_size_t), ("active", w.DWORD),
                    ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class Extended(c.Structure):
        _fields_ = [("basic", Basic), ("io", c.c_uint64 * 6), ("memory", c.c_size_t * 4)]

    api = c.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
    api.CreateJobObjectW.restype = w.HANDLE
    api.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    api.AssignProcessToJobObject.restype = w.BOOL
    api.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    api.TerminateJobObject.restype = w.BOOL
    api.CloseHandle.argtypes = [w.HANDLE]
    api.CloseHandle.restype = w.BOOL
    job = api.CreateJobObjectW(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    api.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, w.LPVOID, w.DWORD]
    api.SetInformationJobObject.restype = w.BOOL
    limits = Extended()
    limits.basic.flags = KILL_ON_CLOSE
    # JobObjectExtendedLimitInformation. _handle is CPython 3.12's Windows process handle.
    if (not api.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits))
            or not api.AssignProcessToJobObject(job, int(proc._handle))):
        error = c.get_last_error()
        api.CloseHandle(job)
        raise c.WinError(error)

    def stop():
        try:
            if not api.TerminateJobObject(job, 1):
                raise c.WinError(c.get_last_error())
        finally:
            api.CloseHandle(job)

    return stop


def _tail(stream):
    stream.seek(0, 2)
    stream.seek(max(0, stream.tell() - 65536))
    return stream.read()


def run_child(command, deadline, *, nested=False, **kwargs):
    # Both commands use python -I -B -c. Gate and collector share the outer
    # POSIX group, so a blocked grandchild cannot outlive the outer deadline.
    if command[1:4] != ["-I", "-B", "-c"]:
        raise Refusal("unexpected budget child")
    bootstrap = ("import sys\nif sys.stdin.buffer.read(1) != b'1': raise SystemExit(2)\n"
                 "exec(compile(" + repr(command[4]) + ", '<budget>', 'exec'))")
    argv = [*command[:4], bootstrap, *command[5:]]
    own_group = os.name == "posix" and not nested
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                start_new_session=own_group, **kwargs)
        stop = None
        expired = False
        try:
            if os.name == "nt":
                stop = _windows_job(proc)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                expired = True
            else:
                proc.stdin.write(b"1")
                proc.stdin.close()
                try:
                    proc.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    expired = True
        finally:
            try:
                if stop:
                    stop()
                elif own_group:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.stdin.close()
                proc.wait(timeout=CLEANUP_SECONDS)
        if expired:
            raise subprocess.TimeoutExpired(command[0], 0, stderr=_tail(stderr))
        return subprocess.CompletedProcess(command, proc.returncode, _tail(stdout), _tail(stderr))


def require(ok, reason):
    if not ok:
        raise Refusal(reason)


def _unique(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate admission field")
        result[key] = value
    return result


def _read(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path, data):
    # Publish complete files only. An interrupted final write leaves the pending proof intact.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _bytes(value):
    return (json.dumps(value, sort_keys=True, indent=1, allow_nan=False) + "\n").encode()


def _identity(commit, attempt):
    return {"unit": UNIT_ID, "branch": BRANCH, "base": BASE, "commit": commit, "tree": TREE,
            "attempt": attempt, "kit_version": KIT_VERSION, "kit_sha256": sha(Path(__file__).read_bytes())}


def _same_kit(issued, checkout):
    require(issued == checkout, "issued and checkout push kits differ")


def _inputs():
    paths = {"policy": "ci_budget_policy.json", "inventory": "ci_timings.json",
             "scope": "ci_scope.json", "gate": "ci_budget_gate.py"}
    checkout = Path("verification/push_kit/commit_push_unit.py")
    require(checkout.resolve() == checkout.absolute() and checkout.is_file(), "invalid checkout kit path")
    raw = checkout.read_bytes()
    _same_kit(Path(__file__).read_bytes(), raw)
    return {k: (Path("verification") / name).read_bytes() for k, name in paths.items()} | {"kit": raw}


def _pair(evidence):
    return {"timings": evidence[1], "summary": evidence[3]} if evidence else None


def _committed_blob(commit, path):
    require(isinstance(commit, str) and HEX40.fullmatch(commit), "invalid budget commit")
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")

    def read(*args):
        try:
            result = subprocess.run(["git", "--no-replace-objects", *args], env=env,
                                    capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            raise Refusal(f"cannot read {path} at {commit} within the local Git deadline") from None
        require(result.returncode == 0, f"cannot read {path} at {commit} from local Git")
        return result.stdout

    entry = read("ls-tree", "-z", commit, "--", path)
    match = re.fullmatch(rb"100(?:644|755) blob ([a-f0-9]{40})\t" + re.escape(path.encode()) + rb"\x00", entry)
    require(match, f"{path} missing, renamed or not a regular file at {commit}")
    return read("cat-file", "blob", match[1].decode("ascii"))


def _local_prices(candidate, base, modules):
    require(isinstance(modules, list) and modules and all(
        isinstance(m, str) and re.fullmatch(r"test_[a-z0-9_]+", m) for m in modules)
        and modules == sorted(set(modules)), "invalid restored module list")
    wanted = set(modules)
    rows = {n: v for n, v in base.items() if n.partition(".")[0] in wanted}
    missing = wanted - {n.partition(".")[0] for n in rows}
    require(not missing, ", ".join(sorted(missing)) + " unloadable and not in the base inventory")
    return {n: v for n, v in candidate.items() if n.partition(".")[0] not in wanted} | rows


def _check(data, identity, inputs, pair):
    require(isinstance(data, dict) and data.get("schema") == "tar8.push/1"
            and data.get("result") == "PASS", "missing or refused admission")
    require(set(data) - {"restored"} == set("schema identity result files source parts roster references overlap raised_zeros "
                             "evidence fallback_ids totals_ms suite_ms capacity_ms target_exceeded hard_exceeded "
                             "capacity_exceeded removed_ids removed_ms_by_base_part measured_ms discovery_seconds".split()), "unexpected admission fields")
    require(data["identity"] == identity, "admission identity mismatch")
    require(data["files"] == {k: sha(v) for k, v in inputs.items()}, "budget file identity mismatch")
    policy = _read(inputs["policy"])
    source = _read(inputs["inventory"])
    rows = source.pop("tests")
    if "restored" in data:
        proof = data["restored"]
        require(isinstance(proof, dict) and set(proof) == {"modules", "inventory_sha256"},
                "invalid local discovery evidence")
        base = _committed_blob(identity["base"], "verification/ci_timings.json")
        require(sha(base) == proof["inventory_sha256"], "restored inventory digest mismatch")
        rows = _local_prices(rows, _read(base)["tests"], proof["modules"])
    require(data["source"] == source, "timing source mismatch")
    require(data["evidence"] == pair and (pair is None or all(HEX64.fullmatch(x) for x in pair.values())),
            "box evidence mismatch")
    refs = policy["reference_set"]["classes"] if pair else []
    require(data["references"] == refs, "reference coverage mismatch")
    raised = data["raised_zeros"]
    require(type(raised) is int and raised >= 0 and (pair or not raised), "invalid zero count")
    ratio = data["overlap"]
    require((ratio is not None) == (pair is not None), "missing or unexpected overlap")
    if ratio is not None:
        require(pair and isinstance(ratio, dict) and set(ratio) == {"count", "ci_ms", "local_us"}
                and all(type(n) is int and n >= 0 for n in ratio.values())
                and ratio["count"] <= len(rows)
                and (min(ratio.values()) > 0 or max(ratio.values()) == 0), "invalid calibration")
    require(isinstance(data["discovery_seconds"], (int, float)) and not isinstance(data["discovery_seconds"], bool)
            and math.isfinite(data["discovery_seconds"]) and data["discovery_seconds"] >= 0, "invalid discovery time")
    removed = data["removed_ids"]
    require(removed == sorted(set(removed)) and set(removed) <= rows.keys(), "invalid removals")
    weights = {str(i): 0 for i in range(1, source["parts"] + 1)}
    for name in removed:
        weights[str(rows[name]["part"])] += rows[name]["charge_ms"]
    require(weights == data["removed_ms_by_base_part"], "invalid removed weight")
    measured = data["measured_ms"]
    require(isinstance(measured, dict) and (not measured or (ratio and ratio["count"]))
            and all(re.fullmatch(r"test_[a-z0-9_]+\.\w+\.\w+", n) and type(v) is int and v > 0
                    for n, v in measured.items()), "invalid measured charges")
    roster = data["roster"]
    require(set(roster) == {"kept_count", "kept_digest"} and type(roster["kept_count"]) is int and roster["kept_count"] > 0
            and HEX64.fullmatch(roster["kept_digest"]), "invalid kept roster")
    missing = data["fallback_ids"]
    require(isinstance(missing, list) and missing == sorted(set(missing))
            and len(missing) <= roster["kept_count"] and not rows.keys() & set(missing)
            and all(re.fullmatch(r"test_[a-z0-9_]+\.\w+\.\w+", n) for n in missing),
            "invalid fallback list")
    require(not set(measured) & (set(missing) | rows.keys())
            and roster["kept_count"] == len(rows) - len(removed) + len(missing) + len(measured),
            "inconsistent admission roster")
    parts, totals = data["parts"], data["totals_ms"]
    require(type(parts) is int and parts == _read(inputs["scope"])["parts"] and 1 <= parts <= policy["max_parts"]
            and isinstance(totals, dict) and set(totals) == {str(k) for k in range(1, parts + 1)},
            "incomplete parts")
    require(all(type(ms) is int and ms > 0 for ms in totals.values()),
            "invalid price: each push part needs positive integer milliseconds")
    require(all(ms <= policy["hard_ms"] for ms in totals.values()),
            f"push part over hard limit {policy['hard_ms']} ms")
    expected_target = [i for i in range(1, parts + 1) if totals[str(i)] > policy["target_ms"]]
    require(type(data["target_exceeded"]) is list and all(type(i) is int for i in data["target_exceeded"])
            and data["target_exceeded"] == expected_target, "inconsistent target warning")
    require(sum(totals.values()) <= policy["max_parts"] * policy["target_ms"], "suite over capacity")
    require(type(data["suite_ms"]) is int and data["suite_ms"] == sum(totals.values())
            and data["capacity_ms"] == policy["max_parts"] * policy["target_ms"]
            and data["suite_ms"] <= data["capacity_ms"]
            and data["hard_exceeded"] == [] and data["capacity_exceeded"] is False,
            "inconsistent push verdict")
    require(data["suite_ms"] == sum(row["charge_ms"] for row in rows.values()) - sum(weights.values())
            + sum(measured.values()) + len(missing) * policy["unmeasured_ms"], "inconsistent charge sum")


def _bound(commit):
    require(git("rev-parse", "HEAD") == commit and git("branch", "--show-current") == BRANCH
            and git("rev-parse", f"refs/heads/{BRANCH}") == commit
            and git("rev-parse", "HEAD^{tree}") == TREE and not status_map(),
            "budget requires the clean verified branch, commit and tree")


def _command(context, evidence):
    command = [
        sys.executable, "-I", "-B", "-c",
        "import os,sys; sys.path.insert(0,os.getcwd()); "
        "import runpy; runpy.run_module('verification.ci_budget_gate',run_name='__main__')",
        "--admission", json.dumps(context, separators=(",", ":")),
    ]
    if evidence:
        command.extend([TREE, *evidence])
    return command


def error_tail(raw, env):
    text = raw.decode("utf-8", "replace")
    for key, value in env.items():
        if len(value) >= 8 and re.search(r"PASS|TOKEN|SECRET|CREDENTIAL|KEY|AUTH|COOKIE|DATABASE_URL", key, re.I):
            text = text.replace(value, "[redacted]")
    for line in text.splitlines()[-40:]:
        line = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1[redacted]@", line)
        if re.search(r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]", line):
            line = "[sensitive diagnostic withheld]"
        print(line[:500], file=sys.stderr)


def _report(outcome):
    # stderr is the sole human-readable budget refusal channel.
    if outcome.returncode:
        error_tail(outcome.stderr, os.environ)
    lines = outcome.stdout.decode("utf-8", "replace").splitlines()
    for line in lines:
        if line.startswith(("Part ", "Suite ", "Unmeasured:", "Calibration:", "Local discovery:", "WARNING target exceeded")):
            print(line)
    require(not outcome.returncode and lines and lines[-1] == "TAR8_BUDGET_PASS",
            "candidate budget failed or was incomplete. Nothing pushed. Resolve the cause before retry.")


def _numbers(data):
    if not isinstance(data, dict):
        return {}
    safe = {}
    for key in ("suite_ms", "capacity_ms"):
        if type(data.get(key)) is int:
            safe[key] = data[key]
    totals = data.get("totals_ms")
    if isinstance(totals, dict) and all(re.fullmatch(r"[1-9]|1[0-7]", k) and type(v) is int for k, v in totals.items()):
        safe["totals_ms"] = totals
    for key in ("target_exceeded", "hard_exceeded"):
        if isinstance(data.get(key), list) and all(type(n) is int and 1 <= n <= 17 for n in data[key]):
            safe[key] = data[key]
    if type(data.get("capacity_exceeded")) is bool:
        safe["capacity_exceeded"] = int(data["capacity_exceeded"])
    return safe


def check_budget(identity, evidence):
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "admission.json"
        deadline = time.monotonic() + GATE_SECONDS
        context = {"identity": identity, "remaining_seconds": max(0, deadline - time.monotonic()), "output": str(output)}
        try:
            outcome = run_child(_command(context, evidence), deadline)
        except subprocess.TimeoutExpired as exc:
            error_tail(exc.stderr or b"", os.environ)
            raise Refusal("Budget gate deadline expired. Nothing pushed. Check the environment and retry.") from exc
        try:
            _report(outcome)
        except Refusal as exc:
            if output.is_file() and not output.is_symlink():
                exc.numbers = _numbers(_read(output.read_bytes()))
            raise
        require(output.is_file() and not output.is_symlink(), "missing structured budget decision")
        data = _read(output.read_bytes())
        return data


def _side(record, suffix):
    return record.with_name(record.name + ".tar8." + suffix)


def _pending(record, decision):
    raw = _bytes({"written_utc": _utc(), "decision": decision})
    digest = sha(raw)
    _write(_side(record, digest + ".json"), raw)
    _write(_side(record, "pending"), digest.encode())
    return digest


def _recover(record, commit, remote, inputs, evidence):
    require(remote == commit, "cannot recover without the exact remote head")
    return _verify_pending(record, commit, inputs, evidence)


def _verify_pending(record, commit, inputs, evidence):
    pointer = _side(record, "pending")
    require(pointer.is_file() and not pointer.is_symlink(), "missing pre-push evidence. No retrospective PASS")
    digest = pointer.read_text(encoding="ascii")
    require(HEX64.fullmatch(digest), "invalid pending pointer")
    path = _side(record, digest + ".json")
    require(path.is_file() and not path.is_symlink(), "missing pending admission")
    raw = path.read_bytes()
    require(sha(raw) == digest, "pending digest mismatch")
    saved = _read(raw)
    datetime.datetime.strptime(saved["written_utc"], "%Y-%m-%dT%H:%M:%SZ")
    data = saved["decision"]
    elapsed = data.pop("gate_seconds")
    require(type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0, "invalid gate time")
    attempt = data["identity"]["attempt"]
    require(re.fullmatch("[0-9a-f]{32}", attempt), "invalid attempt")
    _check(data, _identity(commit, attempt), inputs, _pair(evidence))
    return digest


def _admit(record, commit, remote, evidence):
    if remote:
        _bound(commit)
        return _recover(record, commit, remote, _inputs(), evidence)
    require(not record.exists(), "final record exists but the branch is absent")
    attempt = secrets.token_hex(16)
    pointer = _side(record, "pending")
    if pointer.exists():
        require(pointer.is_file() and not pointer.is_symlink(), "invalid previous admission pointer")
        pointer.rename(_side(record, attempt + ".superseded"))
    identity = _identity(commit, attempt)
    phase = "bind"
    try:
        _bound(commit)
        inputs = _inputs()
        phase = "gate"
        print(f"TAR8 commit={commit} tree={TREE}", flush=True)
        started = time.monotonic()
        decision = check_budget(identity, evidence)
        elapsed = time.monotonic() - started
        phase = "validate"
        _check(decision, identity, inputs, _pair(evidence))
        _bound(commit)
        require(inputs == _inputs(), "budget inputs changed during discovery")
        phase = "persist"
        return _pending(record, decision | {"gate_seconds": elapsed})
    except Exception as exc:
        # Never persist raw error text, evidence paths or the environment.
        _write(_side(record, attempt + ".refused.json"), _bytes({
            "schema": "tar8.refusal/1", "identity": identity, "written_utc": _utc(),
            "numbers": getattr(exc, "numbers", {}),
            "result": "REFUSED", "phase": phase, "category": type(exc).__name__,
            "reason": ("outer timeout" if isinstance(exc.__cause__, subprocess.TimeoutExpired)
                       else "admission incomplete or refused"),
        }))
        raise


@contextmanager
def _lock(record):
    # Process lifetime lock. A killed issuer leaves no stale lock ownership.
    path = _side(record, "lock")
    require(not path.is_symlink(), "linked admission lock")
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _remote():
    ref = "refs/heads/" + BRANCH
    lines = git("ls-remote", "origin", "refs/heads/main", ref).splitlines()
    heads = dict(reversed(line.split("\t")) for line in lines)
    require(heads.get("refs/heads/main") == BASE, "main moved. Rebase and reissue the unit")
    return heads.get(ref)


def _finish(record, commit, blobs, evidence):
    remote = _remote()
    admission = _admit(record, commit, remote, evidence)
    if not remote:
        require(not _remote(), "remote branch appeared during admission. Check before retry")
        _bound(commit)
        require(_verify_pending(record, commit, _inputs(), evidence) == admission, "admission changed")
        print(f"TAR8_ADMISSION_SHA256={admission}")
        print("TAR8_BUDGET_PASS", flush=True)
        out = subprocess.run(["git", "push", "-u", "origin", BRANCH], capture_output=True)
        if out.returncode:
            error_tail(out.stdout + b"\n" + out.stderr, os.environ)
            raise Refusal("push not confirmed. Retry the same unit to verify the remote before any new push")
    try:
        remote_head = _remote()
        require(remote_head == commit, "remote head does not match the verified commit")
    except Exception:
        if not remote:
            error_tail((out.stdout or b"") + b"\n" + (out.stderr or b""), os.environ)
        raise
    _bound(commit)
    require(_recover(record, commit, remote_head, _inputs(), evidence) == admission,
            "admission changed after push")
    write_record(record, commit, remote_head, blobs, admission)
    print(f"REMOTE {BRANCH}={remote_head} WORKING_TREE=clean")


def write_record(path, commit, remote_head, blobs, admission):
    record = {
        "unit": UNIT_LABEL, "unit_id": UNIT_ID, "branch": BRANCH,
        "parent": BASE, "commit": commit, "tree": TREE, "remote_head": remote_head, "message_sha256": MESSAGE_SHA256,
        "paths": len(PATHS), "blobs": blobs, "blob_sha256": {p: v[2] for p, v in PATHS.items() if v[0] != "D"},
        "deleted": [p for p, v in PATHS.items() if v[0] == "D"],
        "precheck_result_sha256": None, "tar8_admission_sha256": admission,
        "written_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if path.exists():
        old = _read(path.read_bytes())
        require(all(old.get(k) == v for k, v in record.items() if k != "written_utc"),
                "existing record differs from the verified push or its admission")
        print(f"RECORD_ALREADY_PRESENT {path}")
        return
    _write(path, _bytes(record))
    print(f"RECORD_WRITTEN {path}")


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--unit", required=True)
    ap.add_argument("--unit-sha256", required=True)
    ap.add_argument("--message", required=True)
    ap.add_argument("--carrier", required=True)
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--commit-only", action="store_true")
    ap.add_argument("--staging-root", default=DEFAULT_STAGING_ROOT)
    ap.add_argument("--record")
    ap.add_argument("--timings-out")
    ap.add_argument("--timings-sha256")
    ap.add_argument("--box-summary")
    ap.add_argument("--summary-sha256")
    a = ap.parse_args()
    evidence = [a.timings_out, a.timings_sha256, a.box_summary, a.summary_sha256]
    if all(value is None for value in evidence):
        evidence = []
    elif not all(evidence) or a.check_only or a.commit_only:
        ap.error("supply both box files and both digests together on push only")
    print(f"COMMIT_PUSH_UNIT v{KIT_VERSION} start{' (check only)' if a.check_only else ' (commit only)' if a.commit_only else ''}")
    if a.check_only and a.commit_only:
        print("FAIL --check-only and --commit-only together"); print("RESULT FAIL"); print("EXIT_CODE=1"); return 1
    try:
        # 0. the unit file
        load_unit(a.unit, a.unit_sha256.lower())
        record = Path(a.record) if a.record else Path(a.staging_root).joinpath(*RECORD_REL.split("\\"))
        # 1. message file
        message = Path(a.message).read_bytes()
        actual = sha(message)
        print(f"MESSAGE_SHA256 actual={actual} expected={MESSAGE_SHA256} len={len(actual)}")
        if actual != MESSAGE_SHA256:
            raise Refusal("the message file digest differs")
        if b"\r" in message or any(c > 127 for c in message) or AI_LINE.search(message) or not message.endswith(b"\n"):
            raise Refusal("the message file is not plain ASCII with LF endings, or carries an AI-agent or co-author line")
        print("MESSAGE=ASCII_LF_NO_AGENT_LINE")
        # 2. the carrier's files
        carrier = Path(a.carrier)
        table = carrier / TABLE_NAME
        if not table.is_file() or sha(table.read_bytes()) != TABLE_SHA256:
            raise Refusal(f"the carrier's {TABLE_NAME} is missing or differs (expected {TABLE_SHA256})")
        listed = {f["path"]: f["state"] for f in json.loads(table.read_text(encoding="utf-8"))["files"]}
        if listed != {p: {"A": "NEW", "M": "CHANGED", "D": "DELETED"}[v[0]] for p, v in PATHS.items()}:
            raise Refusal("the carrier's candidate table differs from this script's path table")
        sources = {}
        for path, (st, _, new) in PATHS.items():
            if st == "D":
                continue
            data = (carrier / "CANDIDATE" / Path(path)).read_bytes()
            if sha(data) != new or bad_cr(path, data):
                raise Refusal(f"carrier file {path} is {sha(data)}, expected {new} with no CR")
            sources[path] = data
        print(f"CARRIER table=MATCH files={len(sources)} DIGESTS=MATCH CR=NONE_IN_TEXT BINARY={sum(1 for p in sources if binary(p))}")
        # 3. remote
        remote = dict(reversed(line.split("\t")) for line in git("ls-remote", "origin", "refs/heads/main", f"refs/heads/{BRANCH}").splitlines() if line)
        main_head, branch_head = remote.get("refs/heads/main"), remote.get(f"refs/heads/{BRANCH}")
        print(f"REMOTE main={main_head} {BRANCH}={branch_head or 'absent'}")
        if main_head != BASE:
            raise Refusal(f"remote main is {main_head}, expected {BASE} ({BASE_LABEL} must be on main and nothing after it; otherwise stop)")
        # 4. local state
        branch = git("branch", "--show-current")
        head = git("rev-parse", "HEAD")
        print(f"BRANCH={branch} HEAD={head}")
        if record.exists():
            recorded = json.loads(record.read_text(encoding="utf-8")).get("commit")
            if head == BASE or recorded != head:
                raise Refusal(f"a record file exists at {record} naming {recorded}, but HEAD is {head}; nothing changed")
            print(f"RECORD_PRESENT names HEAD {head}")
        else:
            print("RECORD_ABSENT")
        if head == BASE:
            if branch_head:
                raise Refusal(f"remote {BRANCH} already exists at {branch_head} while HEAD is the base")
            if git("diff", "--cached", "--name-only"):
                raise Refusal("something is already staged")
            seen = status_map()
            if not seen and working_is("base"):
                state = "base"
            elif branch == BRANCH and sorted(seen) == sorted(PATHS) and working_is("cand"):
                state = "cand"
            else:
                raise Refusal(f"the working copy is neither clean at the base nor exactly the candidate: {sorted(seen)[:8]}")
            print(f"WORKING_COPY HEAD=base STATE={state} PATHS={len(PATHS)} DIGESTS=MATCH")
            if branch != BRANCH:
                local = git("rev-parse", "--verify", "--quiet", f"refs/heads/{BRANCH}", check=False)
                if local:
                    raise Refusal(f"a local branch {BRANCH} already exists at {local} but is not checked out")
                print(f"BRANCH_TO_CREATE {BRANCH} at {BASE}")
            if a.check_only:
                print("CHECK_ONLY: every guard passed; nothing written, staged, committed or pushed")
                print("RESULT PASS")
                print("EXIT_CODE=0")
                return 0
            # 5. branch, write, stage, verify
            if branch != BRANCH:
                git("switch", "-q", "-c", BRANCH)
                if git("branch", "--show-current") != BRANCH or git("rev-parse", "HEAD") != BASE:
                    raise Refusal("the new branch is not at the base")
                print(f"BRANCH_CREATED {BRANCH} at {BASE}")
            try:
                if state == "base":
                    for path, (st, _, _) in PATHS.items():
                        p = Path(path)
                        if st == "D":
                            p.unlink()
                        else:
                            p.parent.mkdir(parents=True, exist_ok=True)
                            with open(p, "wb") as fh:
                                fh.write(sources[path])
                if not working_is("cand"):
                    raise Refusal("after writing, the working copy is not exactly the candidate")
                print(f"WRITTEN paths={len(PATHS)} ({COUNTS}) DIGESTS=MATCH")
                git("add", "-A", "--", *PATHS)
                staged = {r.split("\t")[1]: r.split("\t")[0] for r in git("diff", "--cached", "--no-renames", "--name-status").splitlines() if r}
                if staged != {p: v[0] for p, v in PATHS.items()}:
                    raise Refusal(f"the staged set differs: {staged}")
                for path, (st, _, new) in PATHS.items():
                    if st == "D":
                        continue
                    data = git("cat-file", "blob", f":{path}", raw=True)
                    if bad_cr(path, data) or sha(data) != new:
                        raise Refusal(f"{path} staged as {sha(data)}, expected {new} (no CR allowed)")
                print(f"STAGED paths={len(PATHS)} ({COUNTS}) blobs=MATCH CR=NONE_IN_TEXT")
            except (Refusal, OSError) as exc:
                restore()
                raise Refusal(str(exc))
            # 6. commit and verify
            git("commit", "-q", "-F", a.message)
            commit = git("rev-parse", "HEAD")
            blobs = verify_commit(commit, message)
        else:
            if branch != BRANCH:
                raise Refusal(f"HEAD is {head} on {branch!r}; expected the base, or this unit's commit on {BRANCH}")
            commit = head
            blobs = verify_commit(commit, message)
            if branch_head and branch_head != commit:
                raise Refusal(f"remote {BRANCH} is {branch_head}, not this commit {commit}")
            print(f"ALREADY_COMMITTED {commit}")
            if a.check_only:
                print(f"COMMIT_SHA={commit}")
                print("CHECK_ONLY: the commit verifies; nothing pushed")
                print("RESULT PASS")
                print("EXIT_CODE=0")
                return 0
        # 6b. v1.2: commit only, or the push gate
        if a.commit_only:
            if branch_head == commit:
                print(f"ALREADY_PUSHED {commit}")
            print(f"COMMIT_SHA={commit}")
            print(f"TREE={TREE}")
            print("COMMIT_ONLY: committed and verified; nothing pushed. The next push checks the budget.")
            print("RESULT PASS")
            print("EXIT_CODE=0")
            return 0
        require(not record.is_symlink(), "linked commit record")
        record = record.resolve()
        require(not record.is_relative_to(Path.cwd().resolve()), "keep records outside the checkout")
        record.parent.mkdir(parents=True, exist_ok=True)
        with _lock(record):
            _finish(record, commit, blobs, evidence)
        print(f"COMMIT_SHA={commit}")
        print(f"RECORD={record}")
        print("RESULT PASS")
        print("EXIT_CODE=0")
        return 0
    except Exception as exc:
        if isinstance(exc, Refusal):
            error_tail(f"FAIL {exc}".encode(), os.environ)
        else:
            error_tail(traceback.format_exc(limit=-6).encode(), os.environ)
        print("RESULT FAIL")
        print("EXIT_CODE=1")
        return 1


if __name__ == "__main__":
    sys.exit(main())
