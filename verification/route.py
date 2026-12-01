"""S015 verification route - the single entry point used locally and by CI (route v0.6, Change C v0.6).

    python -m verification.run [--evidence-dir NEW_DIR] [--run-id ID] [--skip-mutations]

Run from the repository root, in an environment with requirements-verification.txt installed, with a PostgreSQL server
reachable through INTEVIA_POSTGRES_HOST / _PORT / _USER / _PASSWORD (prompted for when absent and a terminal is attached).
The role must be able to create and drop databases.

Evidence: a NEW directory (refused if it exists; nothing is written into an existing directory) holding summary.json,
SUMMARY.md, per-step collection, raw log, parsed results, isolation records and database receipts, a transcript, and
MANIFEST.sha256.

Steps (each PASS, FAIL or INCOMPLETE):
  IDENTITY    the commit, git tree of the working files, and every change with its bytes; a failure makes the run INCOMPLETE
  OFFLINE     verification.selftest_parser, verification.selftest_route, verification.selftest_recording and verification.selftest_bootstrap (no database)
  SELF        the isolation instrument's self-check under the isolation runner
  SR-ROUNDTRIP SR clean and occupied migration rehearsal on one separate clone
  S015        the S015 test set (tests/, pattern test_*.py) under the isolation runner
  OWNERSHIP   live checks of the database safeguards: a colliding database is refused and left untouched; a replaced
              database is not dropped; an owned database is dropped only by its oid
  LOCK        live check that two route runs configured with DIFFERENT connection databases still contend for the lock
  MUT-<name>  each discrimination check in verification.mutations: its target tests must fail by assertion

Database safety (A1 C-A1-B3; RC-B2, RC-B3 and RC-O1 in v0.3):
  Lock      the route holds a PostgreSQL advisory lock for the whole run, always taken through a connection to the
            administrative database LOCK_DATABASE ("postgres"), whatever INTEVIA_POSTGRES_DB says. PostgreSQL advisory locks
            are scoped to one database, so a common lock database is what makes route runs on one server contend. The
            lock serialises route runs with each other and nothing else: it does not stop any other client of the server,
            and it is not an ownership check. Prerequisite: the role can connect to "postgres"; if it cannot, the run is
            refused (INCOMPLETE) rather than run unserialised.
  Names     test databases use a fixed token derived from the full run id and a step code.
  Creation  the runners create a database only if no database of that name exists, never clobber, and write a receipt
            with its oid after creation. The route's own fixture databases are registered BEFORE CREATE is issued and move
            through ATTEMPTED -> CREATE ISSUED -> CREATED -> CONFIRMED (oid known); an exception at any point leaves the
            record at the last state reached.
  Deletion  every DROP - runner, route cleanup, fixture cleanup and the deliberate replacement transition - runs only after
            the current oid, read on the same connection immediately before, equals the confirmed creation oid. Anything
            else, and any database whose creation or identity was never confirmed, is left untouched and reported as
            unresolved cleanup (exit 3).
  Limit     PostgreSQL cannot drop a database by oid. Between that final oid check and the DROP statement another client
            could replace the database; the route narrows this window to two consecutive statements on one connection and
            does not claim to close it.
  Template  (CI-CLONE-1, Human Governor 31 Oct 2026: clone mode wherever a database is created.) One database is built
            fresh per run, from the migrations at zero, by the first database step (SELF) through the TT-1 template
            machinery under the build-once policy (verification.isolation.template_mode.prepare_template_build_once,
            which calls TT-1's _build_template once; prepare_template stays the development path); it is sealed against connections and becomes
            the run's template. Every later test database - SR-ROUNDTRIP, S015 and each MUT step, and the final check below - is a
            clone of it. The TT-1 evidence root for the run is the directory PKTB_VERIFICATION_ROUTE inside the evidence
            directory (template store, build intents, every step's database receipts). Each clone step proves its clone
            is a copy of the template (its compared CP-0 properties match the fresh-build reference; a mutation step checks
            this before its mutation is applied) and that no second fresh build occurred: SELF alone runs under the
            build-once policy, every later child under reuse-only, bound to the template SELF recorded. At the end of the
            run one final clone's CP-0 is compared with the fresh-build reference once more, after every mutation step, and
            the template is dropped as one more owned database (cleanup). A clone failure fails the step; fresh-mode
            fallback is prohibited (R9). The empty ownership, lock and template-sealing control probes are never migrated
            (Human Governor decision 1A). Fresh mode for any other database needs his named decision (R2); the route has
            no switch for it.

Exit status: 0 every step PASS and cleanup clean; 1 a step FAIL; 2 a step INCOMPLETE (over 1), including an existing
evidence directory or an unavailable lock; 3 cleanup not clean or unresolved (over all).
"""
import argparse
import datetime
import getpass
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import traceback
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from verification import parse_results  # noqa: E402
from verification.mutations import MUTATIONS  # noqa: E402
from verification.ownership import NONCE_ENV, RECEIPT_ENV, read_receipts  # noqa: E402

ROUTE = "LIVING_ORGANISM_TEST_LIFECYCLE"
DB_PREFIX = "test_intevia_living_organism_"
POSTGRES_IDENTIFIER_MAX = 63
DERIVED_SUFFIX_MAX = 16
PRIMARY_TEST_DATABASE_NAME_MAX = POSTGRES_IDENTIFIER_MAX - DERIVED_SUFFIX_MAX
ROUTE_TEST_LOCK_TIMEOUT_MS = 120000
S015_PATTERN = "test_*.py"
ISOLATION_RUNNER = "verification.isolation.runner.IsolationRunner"
MUTATION_RUNNER = "verification.mutations.MutationRunner"
LOCK_KEY = int(hashlib.sha256(b"intevia-s015-verification-route").hexdigest()[:15], 16)
LOCK_DATABASE = "postgres"  # common to every route run on a server (RC-O1); not configurable by design
SR_ROUNDTRIP_TEST = "verification.sr_roundtrip.SRRoundTrip.test_clean_and_occupied_reversal"
OWNERSHIP_PROBE_TEST = "test_s015_0022_contract.S0150022ReadOnlyTests.test_l2_preimage_refuses_every_body_while_u14_stands"
STEP_CODES = {"SELF": "self", "SR-ROUNDTRIP": "srtrip", "S015": "s015", "OWN-COLLIDE": "own1", "OWN-REPLACE": "own2", "OWN-OWNED": "own3", "LOCK": "lock1", "TPL-FINAL": "tplf"}
# CI-CLONE-1: the run's TT-1 evidence root (a directory of this name inside the evidence directory; the name must satisfy
# template.py's PKTB_ pattern), the template store beneath it, the store namespace, and the step that builds the template.
TEMPLATE_ROOT = "PKTB_VERIFICATION_ROUTE"
TEMPLATE_STORE = "template-store"
TEMPLATE_NAMESPACE = "vr"
TEMPLATE_BUILD_STEP = "SELF"
TT1_LINE = re.compile(r"^(TT1_TEMPLATE_BUILD_SECONDS|TT1_CLONE_SETUP_SECONDS|TT1_FRESH_SETUP_SECONDS|TT1_CLONE_CP0_MATCHES_TEMPLATE|TT1_SETUP_OUTCOME)=(\S+)\s*$", re.M)
STEP_CODES.update({"MUT-" + name: "mut%d" % (i + 1) for i, name in enumerate(sorted(MUTATIONS))})

COLLECT = r"""
import hashlib, json, os, sys
sys.path.insert(0, os.getcwd())
import django
django.setup()
from django.test.runner import DiscoverRunner
from django.db import connections
from verification.route import collection_facts
mode, out_path, rest = sys.argv[1], sys.argv[2], sys.argv[3:]
plan_digest = None
if mode == "plan":
    from verification.isolation.run_plan import build_plan, write_plan
    plan = build_plan(rest)
    plan_digest = write_plan(plan, os.environ["INTEVIA_RUN_PLAN_FILE"])
    ids = plan["tests"]
elif mode == "label":
    suite = DiscoverRunner(verbosity=0).build_suite(rest)
else:
    suite = DiscoverRunner(verbosity=0, pattern=rest[0], top_level="tests").build_suite(["tests"])
if mode != "plan":
    ids = [t.id() for t in suite]
failed = [i for i in ids if "loader._FailedTest" in i]
facts = {}
ci_scope = None
if mode == "discover":
    aliases = {
        alias: connections[alias].creation._get_test_db_name()
        for alias in connections
    }
    facts = collection_facts(os.path.join(os.getcwd(), "tests"), ids, aliases)
    # The Human Governor's CI scope (1 Dec 2026): excluded modules and this job's part. The facts above are judged on
    # the whole discovery first, so G2 still sees every test module.
    from verification.ci_scope import select
    ids, ci_scope = select(ids)
with open(out_path, "x", encoding="utf-8") as f:
    json.dump({"mode": mode, "args": rest, "count": len(ids), "failed_loads": failed, "run_nonce": os.environ.get("VERIFICATION_RUN_NONCE"),
               "digest": hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest(), "ids": ids,
               "facts": facts, "plan_sha256": plan_digest, "ci_scope": ci_scope}, f, indent=1)
"""

# CI-CLONE-1: the end-of-run template check and drop, run as one more Django child under django_env. The child is a
# five-line shim around verification.isolation.template_mode.run_final_inspection (importable, so the wrapper and its
# result record are tested offline - Argon G1/§3) which calls finalise_route_template: one final clone of
# the template, that clone's CP-0 compared with the fresh-build reference and recorded (TT-1 record_final_clone_cp0,
# which refuses a differing digest), then the template dropped through TT-1 cleanup_template (drop only by the receipt's
# oid, cleanup record written, receipt marked destroyed); cleanup is never reached on a mismatch. The final clone itself
# is an attempted database of the route and is dropped by the route's own guarded cleanup.
TEMPLATE_FINAL = r"""
import os, sys
sys.path.insert(0, os.getcwd())
import django
django.setup()
from django.conf import settings
from django.db import connection
from verification.isolation.template_mode import run_final_inspection
sys.exit(run_final_inspection(connection, settings, os.environ["VERIFICATION_TEMPLATE_STORE"], sys.argv[3], sys.argv[2], sys.argv[1]))
"""


class RouteRefused(RuntimeError):
    pass


def collection_facts(tests_root, test_ids, aliases):
    """Check intended discovery scope using the framework-collected identifiers."""
    files = sorted(name for name in os.listdir(tests_root) if name.endswith(".py"))
    module_names = {
        parts[1] if parts[0] == "tests" and len(parts) > 1 else parts[0]
        for parts in (test_id.split(".") for test_id in test_ids)
        if parts
    }
    modules_without_tests = [
        name[:-3] for name in files
        if name.startswith("test_") and name[:-3] not in module_names
    ]
    outside_discovery_pattern = [
        name for name in files
        if name != "__init__.py" and not name.startswith("test_")
    ]
    alias_name_overflow = [
        {"alias": alias, "name_bytes": len(test_name.encode("utf-8"))}
        for alias, test_name in sorted(aliases.items())
        if len(test_name.encode("utf-8")) > POSTGRES_IDENTIFIER_MAX
    ]
    return {
        "modules_without_tests": modules_without_tests,
        "outside_discovery_pattern": outside_discovery_pattern,
        "alias_name_overflow": alias_name_overflow,
    }


def blocking_collection_facts(facts):
    return {
        "G2 modules_without_tests": facts.get("modules_without_tests"),
        "G4 alias_name_overflow": facts.get("alias_name_overflow"),
    }


def load_permitted_skips():
    path = os.path.join(ROOT, "verification", "permitted_skips.json")
    try:
        with open(path, encoding="utf-8") as handle:
            policy = json.load(handle)
    except (OSError, ValueError) as exc:
        raise RouteRefused("R9: permitted-skips policy unavailable or invalid: %s" % exc)
    if (
        not isinstance(policy, dict)
        or set(policy) != {"version", "entries"}
        or policy.get("version") != 1
        or not isinstance(policy.get("entries"), list)
    ):
        raise RouteRefused("R9: permitted-skips policy has an invalid schema")
    entries = []
    seen = set()
    for entry in policy["entries"]:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"id", "condition", "reason"}
            or not isinstance(entry["id"], str)
            or re.fullmatch(r"tests\.[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){2,}", entry["id"]) is None
            or entry["condition"] not in ("always", "fresh-mode")
            or not isinstance(entry["reason"], str)
            or not entry["reason"].strip()
            or entry["id"] in seen
        ):
            raise RouteRefused("R9: permitted-skips policy contains an invalid entry")
        seen.add(entry["id"])
        entries.append(entry)
    return entries


def host_clock_utc():
    """Host-clock diagnostic timestamp (UTC) for run-summary provenance; §5zzl item 6(a); never compared with database time."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_git(args, env=None, cwd=None):
    """Returns (exit code, stdout bytes, stderr text). Never converts a failure into an empty result."""
    p = subprocess.run(["git", *args], cwd=cwd or ROOT, capture_output=True, env=env)
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace").strip()


def parse_status_z(raw):
    """Parse `git status --porcelain=v1 -z`: entries 'XY path', with a second NUL-separated field (the source path) for
    renames and copies. Paths are raw bytes decoded as UTF-8 (git's -z form is unquoted)."""
    parts = raw.split(b"\0")
    entries, i = [], 0
    while i < len(parts):
        item = parts[i]
        i += 1
        if not item:
            continue
        if len(item) < 4 or item[2:3] != b" ":
            raise ValueError("unrecognised status entry %r" % item[:60])
        xy, path = item[:2].decode("ascii"), item[3:].decode("utf-8", "surrogateescape")
        orig = None
        if "R" in xy or "C" in xy:
            if i >= len(parts) or not parts[i]:
                raise ValueError("rename or copy entry without its source path: %r" % path)
            orig = parts[i].decode("utf-8", "surrogateescape")
            i += 1
        entries.append({"xy": xy, "path": path, "orig_path": orig})
    return entries


def _read_pyvenv_home(pyvenv_cfg):
    with open(pyvenv_cfg, encoding="utf-8") as handle:
        for line in handle:
            key, sep, value = line.partition("=")
            if sep and key.strip().lower() == "home":
                return os.path.realpath(value.strip())
    return None


def _purelib_for_root(root=None):
    scheme = sysconfig.get_default_scheme()
    if root is None:
        paths = sysconfig.get_paths(scheme=scheme)
    else:
        root = os.path.realpath(root)
        paths = sysconfig.get_paths(scheme=scheme, vars={"base": root, "platbase": root})
    return os.path.realpath(paths["purelib"])


def resolve_dependency_environment(executable=None):
    executable_path = os.path.realpath(executable or sys.executable)
    executable_dir = os.path.dirname(executable_path)
    venv_root = None
    pyvenv_cfg_home = None
    for candidate in (executable_dir, os.path.dirname(executable_dir)):
        pyvenv_cfg = os.path.join(candidate, "pyvenv.cfg")
        if os.path.isfile(pyvenv_cfg):
            venv_root = os.path.realpath(candidate)
            pyvenv_cfg_home = _read_pyvenv_home(pyvenv_cfg)
            break
    base_prefix = os.path.realpath(sys.base_prefix)
    dependency_root = venv_root or base_prefix
    site_packages = _purelib_for_root(dependency_root if venv_root is not None else None)
    return {
        "executable": executable_path,
        "base_prefix": base_prefix,
        "dependency_root": dependency_root,
        "site_packages": site_packages,
        "venv_root": venv_root,
        "pyvenv_cfg_home": pyvenv_cfg_home,
    }


def _child_python_env(**extra):
    env = dict(os.environ)
    env.update(extra)
    if sys.pycache_prefix is not None:
        env["PYTHONPYCACHEPREFIX"] = sys.pycache_prefix
    else:
        env.pop("PYTHONPYCACHEPREFIX", None)
    return env


def _child_pgoptions(inherited):
    options = shlex.split(inherited, posix=True)
    for index, option in enumerate(options):
        if option == "-c":
            setting = options[index + 1] if index + 1 < len(options) else ""
        elif option.startswith("--"):
            setting = option[2:]
        elif option.startswith("-c"):
            setting = option[2:].lstrip("=")
        else:
            continue
        name = setting.split("=", 1)[0].replace("-", "_").casefold()
        if name == "lock_timeout":
            raise ValueError("inherited PGOPTIONS already sets lock_timeout")
    route_option = "-c lock_timeout=%d" % ROUTE_TEST_LOCK_TIMEOUT_MS
    return "%s %s" % (inherited, route_option) if inherited else route_option


class Route:
    def __init__(self, evidence_dir, run_id):
        self.permitted_skips = load_permitted_skips()
        self.dir = os.path.abspath(evidence_dir)
        parent = os.path.dirname(self.dir)
        os.makedirs(parent, exist_ok=True)
        try:
            os.mkdir(self.dir)  # atomic: refuses an existing directory, so earlier evidence is never touched (C-A1-B4)
        except FileExistsError:
            raise RouteRefused("evidence directory already exists: %s (nothing was written)" % self.dir)
        self.run_id = run_id
        self.run_token = "g" + hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:10]
        self.nonce = uuid.uuid4().hex
        self.steps = []
        self.attempted = []   # [(step id, database name, receipts path)] - attempts, not ownership
        self.lifecycle = []   # the route's own fixture databases, registered before CREATE (see create_fixture)
        self.lock_conn = None
        self.candidate_root = None
        self.candidate_base_commit = None
        self.candidate_state_path = None
        self.candidate_binding = None
        self.run_spec_sha256 = None
        # CI-CLONE-1: the run's TT-1 evidence root, its database tag (bound to the run id) and the template once built
        self.template_root = self.path(TEMPLATE_ROOT)
        os.mkdir(self.template_root)
        self.template_tag = self.run_token[1:9]
        self.template = None
        self.transcript = open(os.path.join(self.dir, "transcript.txt"), "x", encoding="utf-8")

    def path(self, name):
        return os.path.join(self.dir, name)

    def say(self, text):
        print(text, flush=True)
        if not self.transcript.closed:
            self.transcript.write(text + "\n")
            self.transcript.flush()

    # ------------------------------------------------------------------ identity (C-A1-B5)
    def identity(self, checkout=None):
        cwd = os.path.abspath(checkout or ROOT)
        out = {"valid": False, "problems": []}
        code, head, err = run_git(["rev-parse", "--verify", "HEAD"], cwd=cwd)
        if code != 0:
            out["problems"].append("git rev-parse HEAD failed (%d): %s" % (code, err))
            return out
        out["commit"] = head.decode().strip()
        code, tree, err = run_git(["rev-parse", "--verify", "HEAD^{tree}"], cwd=cwd)
        if code != 0:
            out["problems"].append("git rev-parse HEAD^{tree} failed (%d): %s" % (code, err))
            return out
        out["commit_tree"] = tree.decode().strip()
        code, raw, err = run_git(["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"], cwd=cwd)
        if code != 0:
            out["problems"].append("git status failed (%d): %s" % (code, err))
            return out
        try:
            entries = parse_status_z(raw)
        except ValueError as exc:
            out["problems"].append("git status could not be parsed: %s" % exc)
            return out
        # RC-B4: index flags make git status skip a file's working bytes, so the change inventory above cannot see it.
        # The route refuses such a state (it never clears flags or touches the index): list the flagged paths and stop.
        code, flags_raw, err = run_git(["ls-files", "-v", "-z"], cwd=cwd)
        if code != 0:
            out["problems"].append("git ls-files -v failed (%d): %s" % (code, err))
            return out
        flagged = []
        for item in flags_raw.split(b"\0"):
            if len(item) < 3:
                continue
            tag, path = item[:1].decode("ascii", "replace"), item[2:].decode("utf-8", "surrogateescape")
            kinds = (["assume-unchanged"] if tag.islower() else []) + (["skip-worktree"] if tag.upper() == "S" else [])
            if kinds:
                flagged.append({"path": path, "flags": kinds})
        out["index_flags"] = flagged
        if flagged:
            out["problems"].append("%d path(s) carry git index flags that hide working-tree changes from git status, so the change "
                                   "inventory cannot be trusted: %s. The route does not clear them; clear them (git update-index "
                                   "--no-assume-unchanged / --no-skip-worktree) or use a checkout without them"
                                   % (len(flagged), "; ".join("%s (%s)" % (f["path"], ", ".join(f["flags"])) for f in flagged[:20])))
        rel_evidence = os.path.relpath(self.dir, cwd).replace(os.sep, "/")
        inside = not rel_evidence.startswith("..")
        changes = []
        for e in entries:
            if inside and (e["path"] == rel_evidence or e["path"].startswith(rel_evidence + "/")):
                continue
            full = os.path.join(cwd, e["path"])
            rec = {"status": e["xy"], "path": e["path"], "orig_path": e["orig_path"]}
            if "D" in e["xy"] and not os.path.lexists(full):
                rec.update(kind="deleted", sha256=None)
            elif os.path.islink(full) or (os.path.lexists(full) and not os.path.isfile(full)):
                rec.update(kind="unsupported", sha256=None)
                out["problems"].append("unsupported working-tree entry (not a regular file): %s" % e["path"])
            elif not os.path.isfile(full):
                rec.update(kind="missing", sha256=None)
                out["problems"].append("changed path has no file and is not a deletion: %s" % e["path"])
            else:
                rec.update(kind="file", sha256=sha256_file(full), bytes=os.path.getsize(full))
            changes.append(rec)
        out["working_tree_changes"] = changes
        out["working_tree_clean"] = not changes
        # git's canonical tree of the working files (after git's own normalisation, e.g. line endings), computed in a
        # temporary index so the real index is not touched; distinct from the raw working-file bytes above
        tmp = tempfile.mkdtemp(prefix="verification_index_")
        try:
            env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
            code, _, err = run_git(["read-tree", "HEAD"], env=env, cwd=cwd)
            pathspec = ["--", "."]
            if inside:
                # an evidence directory inside the repository is left out of the tree. If .gitignore already ignores it,
                # naming it in an exclude pathspec makes `git add` fail ("paths are ignored"), so it is named only when
                # git does not ignore it (found in CI run 35215316126, where the evidence directory is ignored)
                ignored, _, err_ci = run_git(["check-ignore", "-q", rel_evidence + "/"], cwd=cwd)
                if ignored not in (0, 1):
                    out["problems"].append("git check-ignore failed (%d): %s" % (ignored, err_ci))
                    return out
                if ignored == 1:
                    pathspec.append(":(exclude)" + rel_evidence)
            if code == 0:
                code, _, err = run_git(["add", "-A"] + pathspec, env=env, cwd=cwd)
            if code == 0:
                code, wt, err = run_git(["write-tree"], env=env, cwd=cwd)
            if code != 0:
                out["problems"].append("could not compute the working-tree git tree (%d): %s" % (code, err))
                return out
            out["working_tree_git_tree"] = wt.decode().strip()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        # RC-B4: the independently computed tree must be explained by the change inventory. Every path in which the git tree
        # of the working files differs from the commit's tree must appear in the inventory; a clean inventory with a
        # different tree is therefore invalid. (The inventory may list more - e.g. a file whose only difference is line
        # endings git normalises away.)
        code, delta, err = run_git(["diff-tree", "-r", "-z", "--no-renames", "--name-only", out["commit_tree"], out["working_tree_git_tree"]], cwd=cwd)
        if code != 0:
            out["problems"].append("git diff-tree of the commit tree and the working-files tree failed (%d): %s" % (code, err))
            return out
        delta_paths = sorted(p.decode("utf-8", "surrogateescape") for p in delta.split(b"\0") if p)
        listed = {c["path"] for c in changes} | {c["orig_path"] for c in changes if c.get("orig_path")}
        unlisted = [p for p in delta_paths if p not in listed]
        out["tree_delta_paths"] = delta_paths
        if unlisted:
            out["problems"].append("the git tree of the working files differs from the commit in %d path(s) the change inventory does "
                                   "not list: %s" % (len(unlisted), "; ".join(unlisted[:20])))
        out["core_migration_head"] = self.core_head()
        out["valid"] = not out["problems"]
        out["working_tree_clean"] = bool(out["valid"] and not changes and out["working_tree_git_tree"] == out["commit_tree"])
        if not out["valid"]:
            out["tested"] = "IDENTITY NOT ESTABLISHED: " + "; ".join(out["problems"])
        elif not changes and out["working_tree_git_tree"] == out["commit_tree"]:
            out["tested"] = "commit %s exactly" % out["commit"]
        else:
            out["tested"] = "commit %s plus the listed working-tree changes; git tree of the working files %s" % (out["commit"], out["working_tree_git_tree"])
        return out

    @staticmethod
    def core_head():
        names = sorted(n[:-3] for n in os.listdir(os.path.join(ROOT, "core", "migrations")) if re.match(r"^\d{4}_\w+\.py$", n))
        return names[-1] if names else None

    def environment(self):
        env = {"platform": platform.platform(), "python": sys.version.split()[0], "python_executable": sys.executable,
               "virtual_environment": sys.prefix != sys.base_prefix}
        for mod in ("django", "psycopg"):
            try:
                env[mod] = __import__(mod).__version__
            except Exception as exc:
                env[mod] = "unavailable: %s" % exc
        ci = {k: os.environ[k] for k in ("CI", "GITHUB_ACTIONS", "GITHUB_REPOSITORY", "GITHUB_SHA", "GITHUB_REF", "GITHUB_RUN_ID",
                                          "GITHUB_RUN_ATTEMPT", "GITHUB_WORKFLOW", "RUNNER_OS") if k in os.environ}
        env["ci"] = ci or None
        return env

    # ------------------------------------------------------------------ database administration
    def connect(self, dbname=None):
        import psycopg
        return psycopg.connect(host=os.environ.get("INTEVIA_POSTGRES_HOST", "127.0.0.1"), port=os.environ.get("INTEVIA_POSTGRES_PORT", "5432"),
                               user=os.environ["INTEVIA_POSTGRES_USER"], password=os.environ["INTEVIA_POSTGRES_PASSWORD"],
                               dbname=dbname or os.environ.get("INTEVIA_POSTGRES_DB", "postgres"), autocommit=True)

    def server(self, conn):
        row = conn.execute("SELECT version(), pg_postmaster_start_time(), current_user").fetchone()
        out = {"version": row[0], "postmaster_start": row[1].isoformat(), "role": row[2]}
        try:
            out["system_identifier"] = str(conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()[0])
        except Exception as exc:
            out["system_identifier"] = "unavailable: %s" % type(exc).__name__
        return out

    def oid_of(self, name, conn=None):
        if conn is not None:
            row = conn.execute("SELECT oid FROM pg_database WHERE datname = %s", (name,)).fetchone()
            return int(row[0]) if row else None
        with self.connect() as c:
            return self.oid_of(name, c)

    def lock_session(self):
        """A connection to the common lock database, whatever INTEVIA_POSTGRES_DB is set to (RC-O1)."""
        try:
            return self.connect(dbname=LOCK_DATABASE)
        except Exception as exc:
            raise RouteRefused("the route's lock database %r is not reachable by this role (%s: %s); the run was not started "
                               "unserialised" % (LOCK_DATABASE, type(exc).__name__, exc))

    def acquire_lock(self):
        self.lock_conn = self.lock_session()
        got = self.lock_conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]
        if not got:
            self.lock_conn.close()
            self.lock_conn = None
            raise RouteRefused("another verification route run holds the advisory lock on this server")

    def lock_record(self):
        row = self.lock_conn.execute("SELECT current_database(), (SELECT oid FROM pg_database WHERE datname = current_database()), pg_backend_pid()").fetchone()
        return {"key": LOCK_KEY, "held": True, "database": row[0], "database_oid": int(row[1]), "backend_pid": int(row[2]),
                "scope": "serialises verification route runs on this server with each other; not other clients, not an ownership check"}

    def release_lock(self):
        if self.lock_conn is not None:
            try:
                self.lock_conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
            finally:
                self.lock_conn.close()
                self.lock_conn = None

    # ------------------------------------------------------------------ steps
    def receipts_path(self, sid):
        """A step's database receipts live in the run's TT-1 evidence root (the template machinery requires the building
        step's receipts to be inside that root; every step's receipts are kept there for one layout)."""
        return os.path.join(self.template_root, sid + "_db_receipts.jsonl")

    def django_env(self, db_name, sid, isolation=True, mutation=None):
        candidate_state_path, candidate_binding, run_spec_sha256 = (
            self._ensure_candidate_binding()
        )
        env = _child_python_env(DJANGO_SETTINGS_MODULE="intevia.test_settings", INTEVIA_S015_TEST_ROUTE=ROUTE, INTEVIA_DATABASE_ENGINE="postgresql",
                                INTEVIA_POSTGRES_TEST_DB=db_name, INTEVIA_POSTGRES_DB=os.environ.get("INTEVIA_POSTGRES_DB", "postgres"),
                                PYTHONPATH=os.pathsep.join([ROOT, os.path.join(ROOT, "tests")]), PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
                                VERIFICATION_EXPECTED_CORE_HEAD=self.core_head() or "",
                                INTEVIA_CANDIDATE_BINDING_SHA256=candidate_binding,
                                # CI-CLONE-1: clone mode for every database the run creates (R2 as varied 31 Oct 2026);
                                # the template store, namespace and evidence root are the route's own, under the evidence
                                # directory, so the workflow sets nothing for them. The route never sets fresh mode.
                                VERIFICATION_TEMPLATE_MODE="clone",
                                VERIFICATION_TEMPLATE_STORE=os.path.join(self.template_root, TEMPLATE_STORE),
                                VERIFICATION_TEMPLATE_NAMESPACE=TEMPLATE_NAMESPACE,
                                VERIFICATION_TEMPLATE_CLEANUP="0",
                                # F2: SELF alone may build, into the empty run-owned store; every later child must reuse
                                # the template SELF recorded (name:oid:identity) and refuses otherwise - no recovery-and-build
                                VERIFICATION_TEMPLATE_POLICY="build-once" if sid == TEMPLATE_BUILD_STEP else "reuse-only",
                                INTEVIA_TEMPLATE_EXPECTED=("%s:%s:%s" % (self.template["name"], self.template["oid"], self.template["identity"])
                                                           if self.template else ""),
                                INTEVIA_DATABASE_TAG=self.template_tag,
                                INTEVIA_EVIDENCE_ROOT=TEMPLATE_ROOT,
                                INTEVIA_EVIDENCE_ROOT_PATH=self.template_root,
                                INTEVIA_RUN_SPEC_SHA256=run_spec_sha256,
                                INTEVIA_RUN_SUFFIX=sid)
        for inherited in ("INTEVIA_FRESH_AUTHORITY_FILE", "INTEVIA_FRESH_AUTHORITY_SHA256"):
            env.pop(inherited, None)
        env["PGOPTIONS"] = _child_pgoptions(os.environ.get("PGOPTIONS", ""))
        env[NONCE_ENV] = self.nonce
        env[RECEIPT_ENV] = self.receipts_path(sid)
        env["VERIFICATION_ISOLATION_JSON"] = self.path(sid + "_isolation.jsonl")
        env.pop("VERIFICATION_MUTATION", None)
        if mutation:
            env["VERIFICATION_MUTATION"] = mutation
        return env

    def _ensure_candidate_binding(self):
        if self.candidate_state_path is not None:
            return (
                self.candidate_state_path,
                self.candidate_binding,
                self.run_spec_sha256,
            )
        root = self.candidate_root or ROOT
        base_commit = self.candidate_base_commit
        if base_commit is None:
            code, head, error = run_git(["rev-parse", "--verify", "HEAD"], cwd=root)
            if code != 0:
                raise RouteRefused(
                    "CI candidate base commit could not be resolved: %s" % error
                )
            base_commit = head.decode().strip()
        specification_path = os.path.join(
            root, "docs", "operations", "RUN_REQUIREMENTS.md"
        )
        if not os.path.isfile(specification_path):
            raise RouteRefused("CI run requirements file is missing")
        self.run_spec_sha256 = sha256_file(specification_path)
        state = {
            "state_id": "TU2A_CI",
            "unit": "US015-B-24 TU-2a CI route",
            "base_commit": base_commit,
            "allowed_paths": [],
            "run_spec_version": "v1.38",
            "run_spec_sha256": self.run_spec_sha256,
        }
        self.candidate_state_path = self.path("TU2A_CI_STATE.json")
        with open(self.candidate_state_path, "x", encoding="utf-8") as handle:
            json.dump(state, handle, indent=1)
            handle.write("\n")
        from verification.isolation.run_plan import candidate_binding

        self.candidate_binding = candidate_binding(
            root, self.candidate_state_path
        )
        return (
            self.candidate_state_path,
            self.candidate_binding,
            self.run_spec_sha256,
        )

    def run_logged(self, cmd, log_path, env):
        with open(log_path, "x", encoding="utf-8", newline="\n") as log:
            log.write("COMMAND: " + " ".join(cmd[1:]) + "\n")
            log.flush()
            proc = subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
            log.write("\nEXIT_STATUS: %d\n" % proc.returncode)
        return proc.returncode

    def db_name(self, step):
        code = STEP_CODES.get(step, step.lower().replace("-", "_"))
        name = "%s%s_%s" % (DB_PREFIX, self.run_token, code)
        if len(name) > PRIMARY_TEST_DATABASE_NAME_MAX:
            raise RuntimeError(
                "test database name exceeds the %d-character primary-name bound"
                % PRIMARY_TEST_DATABASE_NAME_MAX
            )
        return name

    def database_name_pattern(self):
        return DB_PREFIX + self.run_token + "\\_%"

    def database_identity(self):
        return {"run_id": self.run_id, "run_token": self.run_token}

    @staticmethod
    def classify(
        out, code, fail_fast=False, permitted_skips=(), mode="clone",
        expect_fail=False, collected_ids=None, full_suite=False,
        return_details=False, skip_presence_ids=None,
    ):
        """Classify outcomes and retain the evidence used for the decision."""
        collected_ids = list(collected_ids or [])
        tests = out.get("tests", [])
        policy = {entry["id"]: entry for entry in permitted_skips}
        failures, skips, reported = [], [], []
        for test in tests:
            test_id = test["id"]
            setup_errors = test.get("setup_errors")
            teardown_errors = test.get("teardown_errors")
            if test.get("status_events") or setup_errors or teardown_errors:
                reported.append(test_id)
            if test["result"] in ("FAIL", "ERROR", "SUBTEST FAILURES", "NOT REACHED (setup error)", "UNCLASSIFIED") or setup_errors or teardown_errors or test.get("subtest_failures") or test.get("subtest_errors"):
                failures.append({
                    "id": test_id,
                    "result": test["result"],
                    "exception": test.get("body_exception") or test.get("teardown_exception") or "",
                })
            events = int(test.get("skip_events", 0))
            if events:
                canonical = test_id if test_id.startswith("tests.") else "tests." + test_id
                entry = policy.get(canonical)
                permitted = entry is not None and (entry["condition"] == "always" or entry["condition"] == "fresh-mode" and mode == "fresh")
                skips.append({
                    "id": test_id, "events": events, "permitted": permitted,
                    "reason": entry["reason"] if permitted else (
                        "not listed in permitted_skips.json" if entry is None else
                        "condition %s does not hold in %s mode" % (entry["condition"], mode)
                    ),
                })
        not_reached = [test_id for test_id in collected_ids if test_id not in set(reported)]
        details = {"failures": failures, "skips": skips, "not_reached": not_reached, "reported_ids": reported}
        result = lambda verdict, reason: (
            (verdict, reason, details) if return_details else (verdict, reason)
        )
        unpermitted_skips = [skip for skip in skips if not skip["permitted"]]
        if unpermitted_skips:
            return result("INCOMPLETE", "unpermitted skip(s): %s" % ", ".join(skip["id"] for skip in unpermitted_skips))
        if full_suite:
            # Under the CI scope (1 Dec 2026) a part runs a share of the suite, so a permitted skip is judged
            # against the whole discovery, which is what the policy names.
            presence = collected_ids if skip_presence_ids is None else list(skip_presence_ids)
            present = {test_id if test_id.startswith("tests.") else "tests." + test_id for test_id in presence}
            stale = sorted(entry["id"] for entry in permitted_skips if entry["id"] not in present)
            if stale:
                return result("INCOMPLETE", "stale permitted-skip id(s) absent from full collection: %s" % ", ".join(stale))
        bad = [key for key, value in out.get("reconciliation", {}).items() if not value["ok"]]
        summary = out.get("summary", {})
        valid_fail_fast_prefix = bool(
            fail_fast and collected_ids and failures and code != 0 and reported
            and reported == collected_ids[:len(reported)]
            and set(bad) == {"reported tests equal collected identities"}
            and summary.get("ran") == len(tests)
            and (summary.get("final") or "").startswith("FAILED")
        )
        if not out.get("reconciled") and not valid_fail_fast_prefix:
            return result("INCOMPLETE", "the log does not account for every collected test exactly once (%s)" % "; ".join(bad or ["parser did not reconcile the result"]))
        if expect_fail:
            if tests and all(test["result"] == "FAIL" for test in tests) and summary["errors"] == 0 and not skips and code != 0:
                return result("PASS", "")
            return result("FAIL", "not every target failed by assertion (outcomes %s)" % sorted({test["result"] for test in tests}))
        if failures:
            suffix = "; %d test(s) not reached after fail-fast" % len(not_reached) if valid_fail_fast_prefix else ""
            return result("FAIL", "tests did not all pass (including setup, sub-test or teardown errors)%s" % suffix)
        if not_reached:
            return result("INCOMPLETE", "tests were not reached: %s" % ", ".join(not_reached))
        outcomes = {test["result"] for test in tests}
        if outcomes - {"ok", "skipped"}:
            return result("INCOMPLETE", "a collected test did not run to an ok or permitted-skip outcome (%s)" % sorted(outcomes - {"ok", "skipped"}))
        if code != 0 or not (summary["final"] or "").startswith("OK"):
            return result("INCOMPLETE", "the runner's verdict or exit status disagrees with the per-test outcomes")
        return result("PASS", "")

    def step_offline(self):
        step = {"id": "OFFLINE", "scope": "verification.selftest_parser, verification.selftest_route, verification.selftest_recording, verification.selftest_bootstrap (no database)"}
        log = self.path("OFFLINE_test_output.log")
        env = _child_python_env(PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8")
        code = self.run_logged([sys.executable, "-m", "unittest", "-v", "verification.selftest_parser", "verification.selftest_route", "verification.selftest_recording", "verification.selftest_bootstrap"], log, env)
        out = parse_results.parse(read_text(log), None, log)
        with open(self.path("OFFLINE_results.json"), "x", encoding="utf-8") as f:
            json.dump(out, f, indent=1)
        step["tests"] = {"ran": out["summary"]["ran"], "verdict": out["summary"]["final"], "exit": code, "reconciled": out["reconciled"]}
        step["outcome"], reason = self.classify(
            out, code, permitted_skips=self.permitted_skips
        )
        if reason:
            step["reason"] = reason
        return step

    def step_suite(self, sid, mode, args, isolation=True, mutation=None, expect_fail=False):
        step = {"id": sid, "scope": {"mode": mode, "args": args}}
        db = self.db_name(sid)
        step["database"] = db
        env = self.django_env(db, sid, isolation, mutation)
        if sid == "S015":
            env["INTEVIA_CI_SCOPE"] = "1"
        else:
            env.pop("INTEVIA_CI_SCOPE", None)
        if mode == "plan":
            env["INTEVIA_RUN_PLAN_FILE"] = self.path(sid + "_plan.json")
            env["VERIFICATION_STEP"] = sid
            step["run_kind"] = self.run_kind
        collection_path = self.path(sid + "_collection.json")
        c = subprocess.run([sys.executable, "-c", COLLECT, mode, collection_path, *args], cwd=ROOT, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
        if c.returncode != 0 or not os.path.exists(collection_path):
            with open(self.path(sid + "_collection_error.txt"), "x", encoding="utf-8") as f:
                f.write(c.stdout + c.stderr)
            step["outcome"], step["reason"] = "INCOMPLETE", "collection failed (exit %d)" % c.returncode
            return step
        collection = json.loads(read_text(collection_path))
        step["collection"] = {"count": collection["count"], "digest": collection["digest"], "failed_loads": collection["failed_loads"]}
        if collection.get("ci_scope"):
            step["ci_scope"] = {k: v for k, v in collection["ci_scope"].items() if k not in ("kept_ids", "discovered_ids")}
        facts = collection.get("facts", {})
        if mode == "discover":
            step["collection"]["facts"] = facts
            failed_facts = blocking_collection_facts(facts)
            missing_facts = [name for name, value in failed_facts.items() if value is None]
            failed_facts = {
                name: value for name, value in failed_facts.items() if value
            }
            if missing_facts or failed_facts:
                step["outcome"] = "INCOMPLETE"
                step["reason"] = "collection scope facts failed or were missing: %s" % (
                    "; ".join(
                        ["missing " + ", ".join(missing_facts)]
                        + ["%s=%s" % (name, value) for name, value in failed_facts.items()]
                    )
                )
                return step
        if collection.get("run_nonce") != self.nonce or collection["failed_loads"] or not collection["count"]:
            step["outcome"], step["reason"] = "INCOMPLETE", "collection not bound to this run, a module failed to load, or nothing was collected"
            return step
        if self.oid_of(db) is not None:
            step["outcome"], step["reason"] = "INCOMPLETE", "a database named %s already exists; the step was not run and it was left untouched" % db
            return step
        if mode == "plan":
            plan_sha256 = sha256_file(env["INTEVIA_RUN_PLAN_FILE"])
            if collection["ids"] != args or collection.get("plan_sha256") != plan_sha256:
                step.update(outcome="INCOMPLETE", reason="resolved SR plan differs from its witness or digest")
                return step
            step["plan_sha256"] = plan_sha256
            env["INTEVIA_RUN_PLAN_SHA256"] = plan_sha256
            labels = []
        elif mode == "label":
            labels = list(args)
        else:
            labels = ["tests", "--top-level-directory", "tests", "--pattern", args[0]]
        runner = MUTATION_RUNNER if mutation else ISOLATION_RUNNER
        log = self.path(sid + "_test_output.log")
        self.attempted.append((sid, db, env[RECEIPT_ENV]))
        # R1 as amended by the Human Governor's brittle-test repair direction (27 Oct 2026): ordinary test failures do
        # not stop a step, so one run reports every failure. The isolation runner still stops at once when an
        # isolation checkpoint is refused, and cleanup is still judged after the step (route exit status 3).
        fail_fast = False
        test_command = [
            sys.executable, "manage.py", "test", *labels, "--testrunner", runner,
            "--parallel", "1", "--noinput", "-v", "2", "--buffer",
        ]
        if fail_fast:
            test_command.append("--failfast")
        code = self.run_logged(test_command, log, env)
        out = parse_results.parse(read_text(log), collection["ids"], log)
        with open(self.path(sid + "_results.json"), "x", encoding="utf-8") as f:
            json.dump(out, f, indent=1)
        step["tests"] = {"ran": out["summary"]["ran"], "verdict": out["summary"]["final"], "exit": code, "reconciled": out["reconciled"],
                         "by_outcome": out["test_totals_by_result"], "accounting_violations": out["accounting_violations"],
                         "not_ok": [{"id": t["id"], "result": t["result"], "exception": t["body_exception"]} for t in out["tests"] if t["result"] != "ok"]}
        template_mode = env.get("VERIFICATION_TEMPLATE_MODE", "clone")
        outcome, reason, details = self.classify(
            out,
            code,
            fail_fast=fail_fast,
            permitted_skips=self.permitted_skips,
            mode=template_mode,
            expect_fail=expect_fail,
            collected_ids=collection["ids"],
            full_suite=(sid == "S015"),
            return_details=True,
            skip_presence_ids=(collection.get("ci_scope") or {}).get("discovered_ids"),
        )
        step["tests"].update(
            failures=details["failures"],
            skips=details["skips"],
            not_reached=details["not_reached"],
            fail_fast=fail_fast,
            template_mode=template_mode,
        )
        if mutation:
            step["mutation_applied"] = ("VERIFICATION MUTATION APPLIED: %s" % mutation) in read_text(log)
        if expect_fail and not step.get("mutation_applied") and outcome == "PASS":
            outcome, reason = "FAIL", "the mutation was not applied"
        if template_mode == "clone":
            # CI-CLONE-1: the step's database must be a clone of the one template this run built, proven by the step's
            # own receipts and log; a binding problem fails the step whatever the tests reported.
            step["template"] = self.template_evidence(sid, db, read_text(log), env[RECEIPT_ENV],
                                                      env["VERIFICATION_ISOLATION_JSON"] if isolation else None)
            if step["template"]["problems"] and outcome != "INCOMPLETE":
                outcome = "FAIL"
                reason = ("; " .join(filter(None, [reason, "template binding not established: "
                                                   + "; ".join(step["template"]["problems"])])))
        if outcome != "INCOMPLETE" and isolation:
            if mode == "plan":
                step["isolation"] = self.read_isolation(env["VERIFICATION_ISOLATION_JSON"], collection["ids"],
                                                        expected_plan=plan_sha256)
            else:
                step["isolation"] = self.read_isolation(env["VERIFICATION_ISOLATION_JSON"], collection["ids"])
            if step["isolation"]["verdict"] is None:
                outcome, reason = "INCOMPLETE", "isolation evidence missing or not bound to this run: %s" % step["isolation"]["problem"]
            elif step["isolation"]["verdict"] != "PASS" and outcome == "PASS":
                outcome, reason = "FAIL", "isolation not established"
        step["outcome"] = outcome
        if expect_fail:
            step["expectation"] = "every target test fails by assertion under the mutation"
        if reason:
            step["reason"] = reason
        return step

    def template_evidence(self, sid, db, log_text, receipts_path, isolation_path):
        """CI-CLONE-1: derive, from the step's own receipts and log, that its database was a clone of the run's one template.

        The first clone step (TEMPLATE_BUILD_STEP) must have built the template fresh (template_created receipt, real
        TT1_TEMPLATE_BUILD_SECONDS): that build is the run's proof of the migrations from zero. Every later step must
        have reused it (TT1_TEMPLATE_BUILD_SECONDS=NOT_APPLICABLE, no template_created receipt) and its clone_created
        receipt must name the template's oid and fresh-build CP-0 digest. The clone's own CP-0 must equal that digest:
        an isolation step records both in its CP-0 checkpoint (and refuses a difference before any test); a mutation
        step records a clone_cp0_verified receipt before its mutation is applied. Problems are listed, never summarised.
        """
        lines = {key: value for key, value in TT1_LINE.findall(log_text)}
        out = {"mode": "clone", "built": False, "build_seconds": None, "clone_setup_seconds": None,
               "template": None, "template_oid": None, "clone_cp0_matches_template": None, "problems": []}
        problems = out["problems"]
        receipts, problem = read_receipts(receipts_path, self.nonce)
        if problem:
            problems.append("receipts not trustworthy: %s" % problem)
            return out
        built = [r for r in receipts if r.get("event") == "template_created"]
        clones = [r for r in receipts if r.get("event") == "clone_created" and r.get("name") == db]
        build_line = lines.get("TT1_TEMPLATE_BUILD_SECONDS")
        try:
            out["clone_setup_seconds"] = float(lines["TT1_CLONE_SETUP_SECONDS"]) if "TT1_CLONE_SETUP_SECONDS" in lines else None
        except ValueError:
            problems.append("TT1_CLONE_SETUP_SECONDS is not a number: %r" % lines.get("TT1_CLONE_SETUP_SECONDS"))
        if "TT1_FRESH_SETUP_SECONDS" in lines:
            problems.append("the step built its database fresh (TT1_FRESH_SETUP_SECONDS) instead of cloning the template")
        out["setup_outcome"] = lines.get("TT1_SETUP_OUTCOME")
        if out["setup_outcome"] != "succeeded":
            problems.append("the database setup %s (TT1_SETUP_OUTCOME=%s): %s" % (
                {"failed": "failed while creating the clone", "not started": "was refused before any database was created"}.get(
                    out["setup_outcome"], "reported no outcome"),
                out["setup_outcome"],
                "see the step's log for the refusal" if out["setup_outcome"] in ("failed", "not started") else "the runner did not reach its database setup"))
        if build_line is None:
            problems.append("the runner reported no TT1_TEMPLATE_BUILD_SECONDS line (a real build time or NOT_APPLICABLE is required)")
        if out["clone_setup_seconds"] is None:
            problems.append("the runner reported no TT1_CLONE_SETUP_SECONDS line")
        elif not (out["clone_setup_seconds"] >= 0 and out["clone_setup_seconds"] != float("inf")):
            problems.append("TT1_CLONE_SETUP_SECONDS is not a finite, non-negative duration: %r" % out["clone_setup_seconds"])
        if self.template is None:
            if sid != TEMPLATE_BUILD_STEP:
                problems.append("no template has been built by %s yet this step ran in clone mode" % TEMPLATE_BUILD_STEP)
            if len(built) != 1 or not all(built[0].get(k) for k in ("name", "oid", "identity", "cp0_digest")):
                problems.append("expected exactly one template_created receipt with name, oid, identity and cp0_digest, found %d" % len(built))
            else:
                try:
                    seconds = float(build_line)
                except (TypeError, ValueError):
                    seconds = None
                    problems.append("TT1_TEMPLATE_BUILD_SECONDS is not a real build time: %r" % build_line)
                record = built[0]
                self.template = {"mode": "clone", "namespace": TEMPLATE_NAMESPACE, "tag": self.template_tag,
                                 "root": TEMPLATE_ROOT, "store": TEMPLATE_ROOT + "/" + TEMPLATE_STORE,
                                 "built_by_step": sid, "name": record["name"], "oid": record["oid"],
                                 "identity": record["identity"], "cp0_digest": record["cp0_digest"],
                                 "sealed": record.get("allow_connections") is False and record.get("connection_refused") is True,
                                 "build_seconds": seconds, "clones": []}
                out.update(built=True, build_seconds=seconds)
                if not self.template["sealed"]:
                    problems.append("the template receipt does not witness the ALLOW_CONNECTIONS seal and the direct-connection refusal")
        else:
            if built:
                problems.append("a second fresh template build occurred in this step (%d template_created receipt(s)); one fresh build per run" % len(built))
            if build_line not in (None, "NOT_APPLICABLE"):
                problems.append("TT1_TEMPLATE_BUILD_SECONDS=%s in a step that must reuse the template" % build_line)
        if self.template is not None:
            out.update(template=self.template["name"], template_oid=self.template["oid"])
            if len(clones) != 1:
                problems.append("expected exactly one clone_created receipt for %s, found %d" % (db, len(clones)))
            else:
                clone = clones[0]
                if clone.get("template_oid") != self.template["oid"] or clone.get("template_name") != self.template["name"]:
                    problems.append("the clone was taken from %s (oid %s), not the run's template %s (oid %s)"
                                    % (clone.get("template_name"), clone.get("template_oid"), self.template["name"], self.template["oid"]))
                if clone.get("template_cp0_digest") != self.template["cp0_digest"]:
                    problems.append("the clone receipt's template CP-0 digest differs from the fresh-build CP-0")
            clone_digest = None
            if isolation_path is None:
                verified = [r for r in receipts if r.get("event") == "clone_cp0_verified" and r.get("name") == db]
                if len(verified) != 1:
                    problems.append("expected exactly one clone_cp0_verified receipt before the mutation, found %d" % len(verified))
                else:
                    clone_digest = verified[0].get("clone_cp0_digest")
                    if verified[0].get("matches") is not True or lines.get("TT1_CLONE_CP0_MATCHES_TEMPLATE") != "True":
                        problems.append("the runner did not record the clone's CP-0 as matching the template before the mutation")
            else:
                cp0 = self.isolation_cp0_record(isolation_path)
                if cp0 is None:
                    problems.append("no CP-0 isolation record bound to this run")
                else:
                    clone_digest = cp0.get("clone_cp0_digest")
                    if cp0.get("template_cp0_digest") != self.template["cp0_digest"]:
                        problems.append("the CP-0 record's template digest differs from the fresh-build CP-0")
            out["clone_cp0_matches_template"] = clone_digest is not None and clone_digest == self.template["cp0_digest"]
            if not out["clone_cp0_matches_template"]:
                problems.append("the clone's compared CP-0 properties (%s) do not match the fresh-build reference (%s)"
                                % (clone_digest, self.template["cp0_digest"]))
            self.template["clones"].append({"step": sid, "database": db, "clone_setup_seconds": out["clone_setup_seconds"],
                                            "clone_cp0_matches_template": out["clone_cp0_matches_template"],
                                            "problems": list(problems)})
        return out

    def isolation_cp0_record(self, path):
        if not os.path.exists(path):
            return None
        for line in read_text(path).splitlines():
            if line.strip():
                try:
                    record = json.loads(line)
                except ValueError:
                    return None
                if record.get("checkpoint") == "CP-0" and record.get("run_nonce") == self.nonce:
                    return record
        return None

    def read_isolation(self, path, collected, *, expected_plan=None):
        """Recompute the isolation verdict from this run's own records (C-A1-B4); never trust a summary line alone."""
        res = {"verdict": None, "problem": None}
        if not os.path.exists(path):
            res["problem"] = "no isolation file"
            return res
        records = []
        for n, line in enumerate(read_text(path).splitlines(), 1):
            if line.strip():
                try:
                    records.append(json.loads(line))
                except ValueError:
                    res["problem"] = "line %d is not JSON" % n
                    return res
        if not records or any(r.get("run_nonce") != self.nonce for r in records):
            res["problem"] = "records absent or not all bound to this run"
            return res
        cp0 = [r for r in records if r.get("checkpoint") == "CP-0"]
        cpa = [r for r in records if r.get("checkpoint") == "CP-A"]
        cpz = [r for r in records if r.get("checkpoint") == "CP-Z"]
        cpf = [r for r in records if r.get("checkpoint") == "CP-F"]
        summ = [r for r in records if r.get("checkpoint") == "SUMMARY"]
        if len(cp0) != 1 or len(cpz) != 1 or len(summ) != 1:
            res["problem"] = (
                "expected exactly one CP-0, CP-Z, and SUMMARY record, found %d, %d, and %d"
                % (len(cp0), len(cpz), len(summ))
            )
            return res
        ids = [r.get("test") for r in cpa]
        lawful_na = sorted(r["test"] for r in cpa if r.get("applicable") is False and r.get("database_access") == "forbidden")
        established = [r["test"] for r in cpa if r.get("established") is True and r.get("applicable") is not False]
        reasons = []
        if not cp0[0].get("requirements_met"):
            reasons.append("CP-0 requirements not met")
        if cpz[0].get("established") is not True:
            reasons.append("CP-Z was not established")
        if summ[0].get("cpz_established") is not True:
            reasons.append("SUMMARY does not report CP-Z established")
        if len(ids) != len(set(ids)):
            reasons.append("duplicate CP-A checkpoints")
        if set(ids) != set(collected):
            reasons.append("CP-A identities differ from the collected tests (missing %d, extra %d)" % (len(set(collected) - set(ids)), len(set(ids) - set(collected))))
        unresolved = sorted(set(ids) - set(established) - set(lawful_na))
        if unresolved:
            reasons.append("%d applicable checkpoint(s) not established" % len(unresolved))
        if expected_plan is not None:
            reported = summ[0]
            res.update(plan_sha256=reported.get("plan_sha256"), executed_matches_plan=reported.get("executed_matches_plan"),
                       tests_executed=reported.get("tests_executed"), test_phases=reported.get("timing"))
            if (res["plan_sha256"] != expected_plan or res["executed_matches_plan"] != "FULL"
                    or res["tests_executed"] != len(collected) or ids != collected):
                reasons.append("SR-ROUNDTRIP did not execute its exact plan")
            if any(row.get("capture") != "full" or row.get("established") is not True for row in cpa):
                reasons.append("SR-ROUNDTRIP requires established full capture")
        verdict = "PASS" if not reasons else "NOT ESTABLISHED"
        if summ[0].get("isolation_verdict") != verdict:
            reasons.append("the runner's SUMMARY verdict %r disagrees with the recomputed verdict" % summ[0].get("isolation_verdict"))
            verdict = "NOT ESTABLISHED"
        res.update(verdict=verdict, reasons=reasons, checkpoints=len(cpa), collected=len(collected), applicable=len(cpa) - len(lawful_na),
                   established=len(established), not_applicable=len(lawful_na), not_applicable_ids=lawful_na,
                   cpz_established=cpz[0].get("established") is True, cpf_checkpoints=len(cpf))
        return res

    # ------------------------------------------------------------------ database lifecycle (C-A1-B2, C-A1-B3; RC-B2, RC-B3)
    def create_fixture(self, sid):
        """Create one route-owned database. The record is registered BEFORE any SQL, so an exception at any later point
        still leaves a truthful record: ATTEMPTED (no CREATE issued), CREATE ISSUED (outcome unknown), CREATED (exists,
        identity not confirmed) or CONFIRMED (oid read on the creating connection). Returns the record; raises on failure."""
        name = self.db_name(sid)
        rec = {"step": sid, "name": name, "state": "ATTEMPTED", "oid": None}
        self.lifecycle.append(rec)
        with self.connect() as c:
            existing = self.oid_of(name, c)
            if existing is not None:
                rec.update(state="NOT CREATED - a database of this name already existed", existing_oid=existing)
                raise RouteRefused("fixture database %s already exists (oid %s); left untouched" % (name, existing))
            rec["state"] = "CREATE ISSUED"
            try:
                c.execute('CREATE DATABASE "%s"' % name)
            except Exception as exc:
                if getattr(exc, "sqlstate", None) == "42P04" or type(exc).__name__ == "DuplicateDatabase":
                    rec["state"] = "NOT CREATED - another client created the name first"
                raise
            rec["state"] = "CREATED"
            oid = self.oid_of(name, c)
            if oid is None:
                raise RuntimeError("fixture database %s not found after CREATE DATABASE" % name)
            rec.update(state="CONFIRMED", oid=oid)
        return rec

    def guarded_drop(self, name, owned_oid):
        """The only way the route drops a database: on one connection, read the current oid and drop only if it equals the
        confirmed creation oid. Returns (state, resolved). See the module docstring for the residual limit."""
        with self.connect() as c:
            current = self.oid_of(name, c)
            if current is None:
                return "ABSENT - no longer present (owned oid %s)" % owned_oid, True
            if current != owned_oid:
                return "REPLACED - present with oid %s, not the owned oid %s; left untouched" % (current, owned_oid), False
            c.execute('DROP DATABASE "%s"' % name.replace('"', ""))
            gone = self.oid_of(name, c) is None
        return (("DROPPED BY THE ROUTE (owned oid %s)" % owned_oid) if gone else "UNRESOLVED - drop issued but the database is still present"), gone

    def write_created_receipt(self, name, oid, sid):
        receipts_path = self.receipts_path(sid)
        with open(receipts_path, "x", encoding="utf-8") as f:
            f.write(json.dumps({"event": "created", "run_nonce": self.nonce, "name": name, "oid": oid}) + "\n")
        return receipts_path

    def step_ownership(self):
        """Live checks of the database safeguards against this server (C-A1-B3)."""
        step = {"id": "OWNERSHIP", "checks": {}}
        ok = True
        # 1. collision: a database the runner did not create is refused and left untouched
        collide = self.create_fixture("OWN-COLLIDE")
        env = self.django_env(collide["name"], "OWN-COLLIDE")
        log = self.path("OWN-COLLIDE_test_output.log")
        code = self.run_logged([sys.executable, "manage.py", "test", OWNERSHIP_PROBE_TEST, "--testrunner", ISOLATION_RUNNER, "--parallel", "1", "--noinput", "-v", "2", "--buffer"], log, env)
        receipts, problem = read_receipts(env[RECEIPT_ENV], self.nonce)
        parsed = parse_results.parse(read_text(log))
        check = {"runner_exit_nonzero": code != 0,
                 "collision_refused_receipt": any(r["event"] == "collision_refused" and r.get("existing_oid") == collide["oid"] for r in receipts),
                 "no_created_receipt": not any(r["event"] == "created" for r in receipts),
                 # RC-O2: no test reported ANY outcome (ok, failure, error or skip) and the runner reported no test run
                 "no_test_outcome_reported": not any(t["status_events"] for t in parsed["tests"]) and not parsed["summary"]["ran"],
                 "database_still_present_same_oid": self.oid_of(collide["name"]) == collide["oid"], "receipts_readable": problem is None}
        step["checks"]["collision"] = check
        ok &= all(check.values())
        # 2. replacement: a receipt for oid A does not authorise dropping the same name at oid B. The transition from A to B
        #    is itself a guarded drop (RC-B3): if A has been replaced by anyone else, it is left untouched and the check fails.
        first = self.create_fixture("OWN-REPLACE")
        receipts_path = self.write_created_receipt(first["name"], first["oid"], "OWN-REPLACE")
        state, dropped = self.guarded_drop(first["name"], first["oid"])
        check = {"transition_dropped_only_the_owned_oid": dropped and state.startswith("DROPPED")}
        if check["transition_dropped_only_the_owned_oid"]:
            first["state"] = state
            second = self.create_fixture("OWN-REPLACE")
            disposition = self.cleanup_one("OWN-REPLACE", second["name"], receipts_path)
            check.update(oid_changed=first["oid"] != second["oid"],
                         disposition_is_replaced_unresolved=disposition["state"].startswith("REPLACED") and not disposition["resolved"],
                         database_still_present_second_oid=self.oid_of(second["name"]) == second["oid"])
        else:
            check["transition_state"] = state
        step["checks"]["replacement"] = check
        ok &= all(v for k, v in check.items() if k != "transition_state") and "transition_state" not in check
        # 3. owned: the receipt's oid authorises the drop, and absence is confirmed
        owned = self.create_fixture("OWN-OWNED")
        receipts_path = self.write_created_receipt(owned["name"], owned["oid"], "OWN-OWNED")
        disposition = self.cleanup_one("OWN-OWNED", owned["name"], receipts_path)
        if disposition["resolved"] and disposition["state"].startswith("DROPPED"):
            owned["state"] = disposition["state"]
        check = {"disposition_dropped": disposition["state"].startswith("DROPPED") and disposition["resolved"], "database_absent": self.oid_of(owned["name"]) is None}
        step["checks"]["owned_drop"] = check
        ok &= all(check.values())
        step["outcome"] = "PASS" if ok else "FAIL"
        if not ok:
            step["reason"] = "a database safeguard did not behave as required (see checks)"
        return step

    def step_lock(self):
        """Live check of RC-O1: a second route run configured with a DIFFERENT connection database contends for this run's
        lock. Discriminating control: on a session connected to that other database the same key is free, which is what
        let two runs proceed at once when the lock followed INTEVIA_POSTGRES_DB."""
        step = {"id": "LOCK", "checks": {}}
        other = self.create_fixture("LOCK")
        saved = os.environ.get("INTEVIA_POSTGRES_DB")
        os.environ["INTEVIA_POSTGRES_DB"] = other["name"]
        try:
            probe = self.lock_session()
            try:
                contended = probe.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0] is False
                probe_db = probe.execute("SELECT current_database()").fetchone()[0]
            finally:
                probe.close()
            with self.connect() as direct:  # honours INTEVIA_POSTGRES_DB, now the other database
                direct_db = direct.execute("SELECT current_database()").fetchone()[0]
                free_there = direct.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0] is True
                if free_there:
                    direct.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        finally:
            if saved is None:
                os.environ.pop("INTEVIA_POSTGRES_DB", None)
            else:
                os.environ["INTEVIA_POSTGRES_DB"] = saved
        held = self.lock_conn.execute("SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database WHERE l.locktype = 'advisory' "
                                      "AND l.granted AND l.pid = pg_backend_pid() AND d.datname = %s", (LOCK_DATABASE,)).fetchone()[0]
        step["checks"] = {"second_run_configured_for_another_database_is_refused": contended, "that_run_used_the_lock_database": probe_db == LOCK_DATABASE,
                          "control_key_is_free_on_the_other_database": free_there and direct_db == other["name"],
                          "this_run_holds_the_lock_in_the_lock_database": held == 1}
        step["outcome"] = "PASS" if all(step["checks"].values()) else "FAIL"
        if step["outcome"] != "PASS":
            step["reason"] = "the lock did not serialise route runs configured with different connection databases (see checks)"
        return step

    # ------------------------------------------------------------------ cleanup (C-A1-B2, C-A1-B3)
    def cleanup_one(self, sid, name, receipts_path):
        rec = {"step": sid, "name": name, "resolved": False}
        try:
            receipts, problem = read_receipts(receipts_path, self.nonce)
            rec["receipts"] = [{k: r.get(k) for k in ("event", "oid", "existing_oid", "current_oid", "receipt_oid", "confirmed_absent")} for r in receipts]
            if problem:
                rec["state"] = "UNRESOLVED - receipts not trustworthy: %s" % problem
                return rec
            created = [r for r in receipts if r.get("event") == "created" and r.get("name") == name]
            current = self.oid_of(name)
            rec["current_oid"] = current
            attempted_create = any(r.get("event") == "create_attempt" and r.get("name") == name for r in receipts)
            if not created:
                if current is None:
                    rec.update(state=("ABSENT - creation attempted, nothing present" if attempted_create else "ABSENT - never created by this run"), resolved=True)
                elif attempted_create and not any(r.get("event") == "collision_refused" for r in receipts):
                    rec["state"] = "UNRESOLVED - CREATE was issued but no creation receipt confirms this database's identity; left untouched"
                elif any(r.get("event") == "collision_refused" for r in receipts):
                    rec.update(state="NOT OWNED - pre-existing database, creation refused, left untouched", resolved=True)
                else:
                    rec["state"] = "UNRESOLVED - present without a creation receipt; left untouched"
                return rec
            owned_oid = created[-1]["oid"]
            rec["owned_oid"] = owned_oid
            if current is None:
                rec.update(state="ABSENT - owned database no longer present", resolved=True)
                return rec
            if current != owned_oid:
                rec["state"] = "REPLACED - present with oid %s, not the owned oid %s; left untouched" % (current, owned_oid)
                return rec
            state, resolved = self.guarded_drop(name, owned_oid)  # re-checks on its own connection immediately before DROP
            rec.update(state=state, resolved=resolved)
        except Exception as exc:
            rec["state"] = "UNRESOLVED - %s: %s" % (type(exc).__name__, exc)
        return rec

    def cleanup_fixture(self, fx):
        rec = {"step": "fixture " + fx["step"], "name": fx["name"], "owned_oid": fx["oid"], "lifecycle_state": fx["state"], "resolved": False}
        try:
            if fx["state"].startswith(("DROPPED", "NOT CREATED")) or fx["state"] == "ATTEMPTED":
                rec.update(state=("%s - nothing further to do; any database now under this name was not created by this record" % fx["state"]), resolved=True)
            elif fx["state"] == "CONFIRMED":
                state, resolved = self.guarded_drop(fx["name"], fx["oid"])
                rec.update(state=state, resolved=resolved)
            else:  # CREATE ISSUED or CREATED: a database may exist whose identity was never confirmed
                current = self.oid_of(fx["name"])
                rec["current_oid"] = current
                if current is None:
                    rec.update(state="ABSENT - creation %s, nothing present" % fx["state"], resolved=True)
                else:
                    rec["state"] = "UNRESOLVED - present with oid %s but its creation identity was never confirmed (%s); left untouched" % (current, fx["state"])
        except Exception as exc:
            rec["state"] = "UNRESOLVED - %s: %s" % (type(exc).__name__, exc)
        return rec

    def cleanup_receipt_file(self, sid, primary_name, receipts_path):
        receipts, problem = read_receipts(receipts_path, self.nonce)
        if problem:
            return [self.cleanup_one(sid, primary_name, receipts_path)]
        names = [primary_name]
        names.extend(
            record["name"]
            for record in receipts
            if record.get("event") == "created" and record.get("name")
        )
        return [
            self.cleanup_one(sid, name, receipts_path)
            for name in dict.fromkeys(names)
        ]

    def template_name_patterns(self):
        """LIKE patterns of every database the TT-1 template machinery may create under this run's tag."""
        tag = self.template_tag
        return ["test\\_intevia\\_tpl\\_%s\\_%s\\_%%" % (TEMPLATE_NAMESPACE, tag), "test\\_intevia\\_boot\\_%s\\_%%" % tag,
                "test\\_intevia\\_ctl\\_%s\\_%%" % tag]

    def finalise_template(self):
        """CI-CLONE-1: the template is one more owned database. After the last mutation step, one final clone's compared
        CP-0 properties must match the fresh-build reference (recorded by TT-1 record_final_clone_cp0); then the template
        is dropped by its receipt's oid (TT-1 cleanup_template). A mismatch, or any failure, leaves the template untouched
        and UNRESOLVED (cleanup NOT CLEAN, exit 3)."""
        if self.template is None:
            return []
        sid = "TPL-FINAL"
        rec = {"step": "template", "name": self.template["name"], "owned_oid": self.template["oid"], "resolved": False}
        final = {"step": sid, "database": None, "matches": None, "template_dropped": False,
                 "timing": {"status": "not started", "started": host_clock_utc(), "finished": None, "seconds": None}}
        self.template["final"] = final
        clock = time.perf_counter()
        try:
            db = self.db_name(sid)
            final["database"] = db
            env = self.django_env(db, sid, isolation=False)
            out_path = self.path(sid + "_result.json")
            self.attempted.append((sid, db, env[RECEIPT_ENV]))
            final["timing"]["status"] = "started"
            code = self.run_logged([sys.executable, "-c", TEMPLATE_FINAL, out_path, db, self.template["identity"]],
                                   self.path(sid + "_output.log"), env)
            result = json.loads(read_text(out_path)) if os.path.exists(out_path) else {}
            final.update({k: result.get(k) for k in ("matches", "template_dropped", "parity_recorded", "final_clone_cp0_digest",
                                                      "template_cp0_digest", "clone_setup_seconds", "error")}, exit=code)
            if code == 0 and result.get("matches") is True and result.get("template_dropped") is True \
                    and result.get("template_oid") == self.template["oid"]:
                if self.oid_of(self.template["name"]) is None:
                    rec.update(state="DROPPED BY THE ROUTE (template; the final clone's compared CP-0 properties match the "
                                     "fresh-build reference; owned oid %s)" % self.template["oid"], resolved=True)
                else:
                    rec["state"] = ("UNRESOLVED - the final check reported the template dropped but a database of its name is still "
                                    "present; left untouched. Inspect %s_output.log and the receipts in %s" % (sid, TEMPLATE_ROOT))
            elif result.get("matches") is False:
                rec["state"] = ("UNRESOLVED - the template integrity check failed: the final clone's compared CP-0 properties (%s) do "
                                "not match the fresh-build reference (%s). This cleanup path left the template untouched; it does not "
                                "say what changed or who changed it. Preserve this run's evidence and inspect %s_output.log and the "
                                "template and clone receipts in %s before releasing another run"
                                % (result.get("final_clone_cp0_digest"), result.get("template_cp0_digest"), sid, TEMPLATE_ROOT))
            else:
                rec["state"] = ("UNRESOLVED - the final template check did not complete (exit %s): %s. The template was left "
                                "untouched; inspect %s_output.log and the receipts in %s"
                                % (code, result.get("error") or "no result record", sid, TEMPLATE_ROOT))
        except Exception as exc:
            rec["state"] = "UNRESOLVED - %s: %s; the template was left untouched" % (type(exc).__name__, exc)
        finally:
            # Argon G2: the status says what happened - "completed" only when the child exited 0 and the route classified
            # it; "failed" when the child exited non-zero or something raised after launch; "not completed" otherwise
            status = final["timing"]["status"]
            if status == "started":
                status = "completed" if final.get("exit") == 0 and rec["resolved"] else "failed"
            elif status != "completed":
                status = "not completed"
            final["timing"].update(status=status, finished=host_clock_utc(), seconds=round(time.perf_counter() - clock, 3))
        return [rec]

    def sweep_template_names(self):
        """Any database the template machinery left under this run's tag is reported, never dropped by the route."""
        if self.lock_conn is None:
            return []
        try:
            found = [n for (n,) in self.lock_conn.execute(
                "SELECT datname FROM pg_database WHERE datname LIKE %s OR datname LIKE %s OR datname LIKE %s",
                tuple(self.template_name_patterns())).fetchall()]
        except Exception as exc:
            return [{"step": "template sweep", "name": None, "resolved": False,
                     "state": "UNRESOLVED - the template-name sweep raised %s: %s" % (type(exc).__name__, exc)}]
        return [{"step": "template sweep", "name": name, "resolved": False,
                 "state": "UNRESOLVED - present after cleanup under this run's template tag; left untouched"}
                for name in found]

    def finalise_cleanup(self):
        """Runs whatever happened before it. Every attempted name keeps its own record; nothing is replaced by a summary."""
        records = self.finalise_template()
        for sid, name, receipts_path in self.attempted:
            records.extend(self.cleanup_receipt_file(sid, name, receipts_path))
        records += [self.cleanup_fixture(fx) for fx in self.lifecycle]
        records += self.sweep_template_names()
        if not records:
            return {"outcome": "NOTHING TO CLEAN", "names": []}
        unresolved = [r for r in records if not r["resolved"]]
        return {"outcome": "CLEAN" if not unresolved else "NOT CLEAN", "names": records, "unresolved": len(unresolved)}

    # ------------------------------------------------------------------ orchestration
    def run(self, skip_mutations, launch_token=None, snapshot=None, checkout=None, attested_commit=None):
        self.candidate_root = os.path.abspath(checkout or ROOT)
        self.run_kind = "development" if skip_mutations else "qualification"
        summary = {
            "route": "S015 verification route v0.6",
            **self.database_identity(),
            "run_nonce": self.nonce,
            "started": host_clock_utc(),
        }
        self.say(
            "S015 VERIFICATION ROUTE v0.6  run %s  token %s  %s"
            % (self.run_id, self.run_token, summary["started"])
        )
        dependency = resolve_dependency_environment()
        summary["execution"] = {"launch_token": launch_token, "root": os.path.abspath(snapshot or ROOT), "entry": os.path.realpath(__file__), "mode": "snapshot-entry" if snapshot else "checkout-entry", "site_dirs": [dependency["site_packages"]]}
        planned = ["IDENTITY", "OFFLINE", "SELF", "SR-ROUNDTRIP", "S015", "OWNERSHIP", "LOCK"] + ([] if skip_mutations else ["MUT-" + n for n in MUTATIONS])
        summary["environment"] = self.environment()
        cleanup = {"outcome": "NOT REACHED", "names": []}
        try:
            for step_code in STEP_CODES:
                self.db_name(step_code)
            identity_started, identity_clock = host_clock_utc(), time.perf_counter()
            ident = self.identity(checkout=checkout)
            self.candidate_base_commit = attested_commit or ident.get("commit")
            if (
                attested_commit is not None
                and ident.get("commit") != attested_commit
            ):
                ident["valid"] = False
                ident.setdefault("problems", []).append(
                    "attested commit differs from the checked-out commit"
                )
            summary["identity"] = dict(ident)
            if attested_commit is not None:
                summary["identity"]["attested_commit"] = attested_commit
            # the IDENTITY step's timing is kept in summary.identity (the step record's shape is a contract fixture)
            summary["identity"]["timing"] = {"started": identity_started, "finished": host_clock_utc(), "seconds": round(time.perf_counter() - identity_clock, 3)}
            self.steps.append({"id": "IDENTITY", "outcome": "PASS" if ident["valid"] else "INCOMPLETE", **({} if ident["valid"] else {"reason": "; ".join(ident["problems"])})})
            self.say("tested     : %s" % ident.get("tested", "IDENTITY NOT ESTABLISHED: " + "; ".join(ident["problems"])))
            if attested_commit is not None and ident.get("commit") != attested_commit:
                raise RouteRefused(
                    "checked-out commit differs from the attested candidate"
                )
            if not os.environ.get("INTEVIA_POSTGRES_PASSWORD"):
                if sys.stdin.isatty():
                    os.environ["INTEVIA_POSTGRES_PASSWORD"] = getpass.getpass("PostgreSQL password for %s: " % os.environ.get("INTEVIA_POSTGRES_USER"))
                else:
                    raise RuntimeError("INTEVIA_POSTGRES_PASSWORD is not set and no terminal is attached")
            if not os.environ.get("INTEVIA_POSTGRES_USER"):
                raise RuntimeError("INTEVIA_POSTGRES_USER is not set")
            self.acquire_lock()
            summary["server"] = self.server(self.lock_conn)
            summary["advisory_lock"] = self.lock_record()
            self.say("server     : %s" % summary["server"]["version"].split(",")[0])
            mine = [n for (n,) in self.lock_conn.execute(
                "SELECT datname FROM pg_database WHERE datname LIKE %s OR datname LIKE %s OR datname LIKE %s OR datname LIKE %s",
                (self.database_name_pattern(), *self.template_name_patterns()),
            ).fetchall()]
            if mine:
                raise RouteRefused("databases for this run id already exist and were left untouched: %s" % mine)
            plan = [("OFFLINE", self.step_offline),
                    ("SELF", lambda: self.step_suite("SELF", "label", ["verification.isolation.selfcheck_tests"])),
                    ("SR-ROUNDTRIP", lambda: self.step_suite("SR-ROUNDTRIP", "plan", [SR_ROUNDTRIP_TEST])),
                    ("S015", lambda: self.step_suite("S015", "discover", [S015_PATTERN])),
                    ("OWNERSHIP", self.step_ownership),
                    ("LOCK", self.step_lock)]
            if not skip_mutations:
                for name, m in MUTATIONS.items():
                    sid = "MUT-" + name
                    plan.append((sid, lambda sid=sid, name=name, m=m: self.step_suite(sid, "label", m["targets"], isolation=False, mutation=name, expect_fail=True)))
            for sid, fn in plan:
                self.say("--- step %s" % sid)
                started, clock = host_clock_utc(), time.perf_counter()
                try:
                    step = fn()
                except Exception as exc:
                    step = {"id": sid, "outcome": "INCOMPLETE", "reason": "step raised %s: %s" % (type(exc).__name__, exc), "traceback": traceback.format_exc()[-2000:]}
                # CI-CLONE-1 item 2.5: start and end are host-clock diagnostics (item 6(a)); the duration is monotonic
                step["timing"] = {"started": started, "finished": host_clock_utc(), "seconds": round(time.perf_counter() - clock, 3)}
                self.steps.append(step)
                self.say("    %s%s" % (step["outcome"], (" - " + step["reason"]) if step.get("reason") else ""))
                if sid == "SELF" and step["outcome"] != "PASS":
                    self.say("    the isolation self-check did not pass: later database steps are not run")
                    break
        except Exception as exc:
            self.steps.append({"id": "SETUP", "outcome": "INCOMPLETE", "reason": "%s: %s" % (type(exc).__name__, exc)})
            self.say("SETUP INCOMPLETE: %s" % exc)
        finally:
            try:
                cleanup = self.finalise_cleanup()
            except Exception as exc:  # should not happen: finalise_cleanup records per-name failures itself
                cleanup = {"outcome": "NOT CLEAN", "names": [{"step": s, "name": n, "resolved": False, "state": "UNRESOLVED - cleanup stage raised %s: %s" % (type(exc).__name__, exc)} for s, n, _ in self.attempted]
                           + [{"step": "fixture " + fx["step"], "name": fx["name"], "resolved": False, "state": "UNRESOLVED - cleanup stage raised %s: %s" % (type(exc).__name__, exc)} for fx in self.lifecycle],
                           "stage_error": "%s: %s" % (type(exc).__name__, exc)}
            try:
                self.release_lock()
            except Exception as exc:
                summary["advisory_lock_release_error"] = str(exc)
        ran = {s["id"] for s in self.steps}
        for sid in planned:
            if sid not in ran:
                self.steps.append({"id": sid, "outcome": "INCOMPLETE", "reason": "not run", "timing": {"status": "not run"}})
        outcomes = [s["outcome"] for s in self.steps]
        result = "PASS" if all(o == "PASS" for o in outcomes) else ("INCOMPLETE" if "INCOMPLETE" in outcomes else "FAIL")
        if skip_mutations:
            summary["scope_note"] = "discrimination checks skipped by request"
        cleanup_problem = cleanup["outcome"] not in ("CLEAN", "NOTHING TO CLEAN")
        exit_code = 3 if cleanup_problem else {"PASS": 0, "FAIL": 1, "INCOMPLETE": 2}[result]
        summary.update(steps=self.steps, cleanup=cleanup, result=result, exit_status=exit_code, finished=host_clock_utc())
        if self.candidate_state_path is not None:
            summary["ci_candidate_binding"] = {
                "state_file": os.path.basename(self.candidate_state_path),
                "state_sha256": sha256_file(self.candidate_state_path),
                "base_commit": self.candidate_base_commit,
                "allowed_paths": [],
                "candidate_binding_sha256": self.candidate_binding,
                "run_spec_sha256": self.run_spec_sha256,
                "template_mode": "clone",
            }
        summary["template"] = self.template or {"mode": "clone", "built_by_step": None,
                                                "note": "no database step reached clone-mode setup; no template was built"}
        # Human Governor decision 1A (31 Oct 2026): the empty ownership/replacement, lock and template-sealing control
        # probes are a named exception to clone-everything; recorded here, apart from the clone inventory
        summary["template"]["empty_probe_creates"] = [{"step": fx["step"], "name": fx["name"], "state": fx["state"]} for fx in self.lifecycle]
        sealing = []
        if self.template:
            receipts, _ = read_receipts(self.receipts_path(self.template["built_by_step"]), self.nonce)
            sealing = [r.get("name") for r in receipts if r.get("event") == "template_control_database_destroyed"]
        summary["template"]["sealing_control_databases"] = sealing
        self.write(summary)
        return exit_code

    def write(self, summary):
        with open(self.path("summary.json"), "x", encoding="utf-8") as f:
            json.dump(summary, f, indent=1, default=str)
        ident, env = summary.get("identity", {}), summary["environment"]
        lines = ["# S015 verification route v0.6 - %s" % summary["result"], "",
                 "- **Result:** %s (exit status %d); cleanup %s" % (summary["result"], summary["exit_status"], summary["cleanup"]["outcome"]),
                 "- **Tested:** %s" % ident.get("tested", "IDENTITY NOT ESTABLISHED"),
                 "- **Commit tree:** `%s`; working-files git tree `%s`; core migration head `%s`" % (ident.get("commit_tree"), ident.get("working_tree_git_tree"), ident.get("core_migration_head")),
                 "- **Environment:** Python %s, Django %s, psycopg %s, %s" % (env["python"], env.get("django"), env.get("psycopg"), env["platform"]),
                 "- **Server:** %s" % (summary.get("server", {}).get("version", "not reached")),
                 "- **CI:** %s" % (json.dumps(env["ci"]) if env["ci"] else "not a CI run"),
                 "- **Run:** %s (database token %s; nonce %s), %s to %s" % (summary["run_id"], summary["run_token"], summary["run_nonce"], summary["started"], summary["finished"]), ""]
        if ident.get("working_tree_changes"):
            lines += ["## Working-tree changes tested", ""] + ["- `%s` %s%s `%s`" % (c["status"], c["path"], (" (from %s)" % c["orig_path"]) if c.get("orig_path") else "", c.get("sha256") or c.get("kind")) for c in ident["working_tree_changes"]] + [""]
        lines += ["## Steps", "", "| Step | Outcome | Tests | Isolation | Note |", "|---|---|---|---|---|"]
        for s in summary["steps"]:
            t = s.get("tests") if isinstance(s.get("tests"), dict) else None
            tests = ("%s ran, %s" % (t["ran"], t["verdict"])) if t else ""
            iso = s.get("isolation")
            iso_txt = ("%s; %d applicable, %d established; %d not applicable" % (iso["verdict"], iso["applicable"], iso["established"], iso["not_applicable"])) if iso and iso.get("verdict") else ""
            lines.append("| %s | %s | %s | %s | %s |" % (s["id"], s["outcome"], tests, iso_txt, s.get("reason", s.get("expectation", ""))))
        lines += ["", "## Step timings (CI-CLONE-1; start and end are host-clock diagnostics, durations monotonic)", "",
                  "| Step | Started | Finished | Seconds | Template build s | Clone setup s | Clone CP-0 = template |", "|---|---|---|---|---|---|---|"]
        for s in summary["steps"]:
            t = (ident.get("timing") if s["id"] == "IDENTITY" else s.get("timing")) or {}
            tpl = s.get("template") or {}
            lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                s["id"], t.get("started", ""), t.get("finished", ""), t.get("seconds", t.get("status", "")),
                tpl.get("build_seconds") if tpl.get("built") else ("" if not tpl else "reused"),
                "" if tpl.get("clone_setup_seconds") is None else tpl["clone_setup_seconds"],
                "" if tpl.get("clone_cp0_matches_template") is None else tpl["clone_cp0_matches_template"]))
        tpl = summary.get("template") or {}
        final = tpl.get("final") or {}
        if final:
            ft = final.get("timing") or {}
            lines.append("| TPL-FINAL (final inspection; cleanup, not a control) | %s | %s | %s | reused | %s | %s |" % (
                ft.get("started", ""), ft.get("finished", ""), ft.get("seconds", "") if ft.get("status") == "completed" else ft.get("status", ""),
                "" if final.get("clone_setup_seconds") is None else final["clone_setup_seconds"],
                "" if final.get("matches") is None else final["matches"]))
        lines += ["", "## Template (one fresh build per run; every application test database a clone of it)", ""]
        if tpl.get("name"):
            clones = tpl.get("clones", [])
            lines += ["- **Built by step:** %s in %s s; name `%s`; oid %s; identity `%s`; fresh-build CP-0 reference `%s`; sealed %s"
                      % (tpl.get("built_by_step"), tpl.get("build_seconds"), tpl["name"], tpl.get("oid"), tpl.get("identity"), tpl.get("cp0_digest"), tpl.get("sealed")),
                      "- **Test-runner clones (SELF, SR-ROUNDTRIP, S015, mutation steps):** %d; every clone's compared CP-0 properties match the fresh-build reference: %s" % (
                          len(clones), all(c.get("clone_cp0_matches_template") for c in clones) if clones else "no clones"),
                      "- **Final-inspection clone:** `%s` (1 more clone; setup %s s); compared CP-0 properties match the fresh-build reference: %s; template dropped: %s%s"
                      % (final.get("database"), final.get("clone_setup_seconds"), final.get("matches"), final.get("template_dropped"), (" (%s)" % final["error"]) if final.get("error") else ""),
                      "- **Empty probe databases (Human Governor decision 1A, never migrated):** %d route fixtures (%s); %d template-sealing control(s)"
                      % (len(tpl.get("empty_probe_creates", [])), ", ".join(p["step"] for p in tpl.get("empty_probe_creates", [])) or "none",
                         len(tpl.get("sealing_control_databases", [])))]
        else:
            lines.append("- %s" % tpl.get("note", "no template"))
        outside_discovery_pattern = sorted({
            name
            for step in summary["steps"]
            for name in step.get("collection", {}).get("facts", {}).get(
                "outside_discovery_pattern", []
            )
        })
        outside_note = ", ".join(
            "`%s`" % name for name in outside_discovery_pattern
        ) or "None."
        lines += [
            "",
            "## Discovery note (informational; non-blocking)",
            "",
            "- **outside the discovery pattern; not collected:** %s" % outside_note,
        ]
        for title, key in (
            ("Failures", "failures"),
            ("Skips", "skips"),
            ("Not reached", "not_reached"),
        ):
            lines += ["", "## %s" % title, ""]
            entries = [
                (step["id"], item)
                for step in summary["steps"]
                for item in (
                    step.get("tests", {}).get(key, [])
                    if isinstance(step.get("tests"), dict)
                    else []
                )
            ]
            if not entries:
                lines.append("None.")
            else:
                for step_id, item in entries:
                    if isinstance(item, dict):
                        detail = item.get("result", "")
                        if key == "skips":
                            detail = "%s; %s" % (
                                "permitted" if item.get("permitted") else "UNPERMITTED",
                                item.get("reason", ""),
                            )
                        lines.append("- `%s` (%s): %s" % (item.get("id"), step_id, detail))
                    else:
                        lines.append("- `%s` (%s)" % (item, step_id))
        lines += ["", "## Cleanup", ""] + ["- %s (%s): %s" % (n["name"], n.get("step"), n["state"]) for n in summary["cleanup"]["names"]]
        lines += ["", "A PASS is evidence at the checked properties for the tested commit and environment. It is not review, landing, external reproduction or acceptance.", ""]
        with open(self.path("SUMMARY.md"), "x", encoding="utf-8") as f:
            f.write("\n".join(lines))
        self.transcript.close()
        entries = []
        for base, _, files in os.walk(self.dir):
            for name in sorted(files):
                if name != "MANIFEST.sha256":
                    p = os.path.join(base, name)
                    entries.append("%s  %s" % (sha256_file(p), os.path.relpath(p, self.dir).replace(os.sep, "/")))
        with open(self.path("MANIFEST.sha256"), "x", encoding="utf-8") as f:
            f.write("\n".join(sorted(entries, key=lambda e: e[66:])) + "\n")
        print("RESULT: %s  exit status %d  cleanup %s  evidence %s" % (summary["result"], summary["exit_status"], summary["cleanup"]["outcome"], self.dir), flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--evidence-dir", default=None, help="a directory that does not exist yet")
    ap.add_argument("--run-id", default=None, help="1-20 lowercase letters or digits; default: time-based")
    ap.add_argument("--snapshot", default=None)
    ap.add_argument("--checkout", default=None)
    ap.add_argument("--launch-token", default=None)
    ap.add_argument("--commit", default=None)
    ap.add_argument("--skip-mutations", action="store_true")
    a = ap.parse_known_args(argv)[0]
    # Time-prefixed run identifier from the host clock; identity only, item 6(a).
    run_id = a.run_id or (datetime.datetime.now(datetime.timezone.utc).strftime("%y%m%d%H%M%S") + uuid.uuid4().hex[:4])
    if not re.fullmatch(r"[a-z0-9]{1,20}", run_id):
        ap.error("--run-id must be 1-20 lowercase letters or digits")
    evidence = a.evidence_dir or os.path.join(ROOT, "verification-evidence", run_id)
    try:
        route = Route(evidence, run_id)
    except RouteRefused as exc:
        print("REFUSED: %s" % exc, file=sys.stderr, flush=True)
        sys.exit(2)
    sys.exit(route.run(a.skip_mutations, launch_token=a.launch_token, snapshot=a.snapshot, checkout=a.checkout, attested_commit=a.commit))


if __name__ == "__main__":
    main()
