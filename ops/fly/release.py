"""T1 runner. Preserve only allowlisted release facts, never credentials or provider responses."""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, Request, urlopen


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import what_changed
from intevia import fly_database as db
from intevia import record_picture
from intevia.fly_migrate import ERRORS, MIGRATE_SECONDS, OWN, migration_name
from intevia.fly_notice import HOSTS
from ops.fly import repair, warning, windows

runner = sys.modules[__name__]
from ops.fly.evidence import JUDGE_WORDS, return_words

ENV = os.environ
TEST = "intevia-alpha-test"
PROD = "intevia-alpha-production"
IMAGE = "registry.fly.io/" + TEST
REF = "refs/heads/fly-trial"
WORKFLOW = ".github/workflows/fly-trial.yml"
DIGEST = r"sha256:[0-9a-f]{64}"
HEAD = r"[0-9A-Za-z_]+(?:,[0-9A-Za-z_]+)*"
RECORD = Path(ENV["RUNNER_TEMP"]) / "release.json"


def need(ok, message):
    if not ok:
        raise SystemExit(message)


class UnclearAnswer(SystemExit):
    """A reply that cannot settle the operation, such as an unexpected success status, a Link header,
    an incomplete listing or missing Machine details during a stop check. HTTP errors are handled separately.
    NO_ANSWER includes this exception. The caller may look again, record the uncertainty, translate it into
    a refusal or let it propagate. The exception itself does not authorise another request."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read(url, token=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    with build_opener(NoRedirect).open(Request(url, headers=headers), timeout=15) as response:
        need(response.status == 200, "The release check failed.")
        return response.read(), response.headers


def github(path):
    return json.loads(read("https://api.github.com/repos/" + ENV["GITHUB_REPOSITORY"] + path,
                           ENV["GH_TOKEN"])[0])


WARNING_FILES = ("ops/fly/warning.py", "ops/fly/release.py", "ops/fly/windows.py",
                 "intevia/fly_notice.py", "intevia/fly_warning.py")


def warning_digest():
    parts = {}
    for name in WARNING_FILES:
        path = Path(__file__).resolve().parents[2] / name
        need(path.is_file() and not path.is_symlink(), "Test warning code unavailable.")
        parts[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(warning.canonical(parts)).hexdigest()


def dispatch(operation):
    need(ENV.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and ENV.get("FLY_OPERATION") == operation
         and ENV.get("GITHUB_REF") == REF and ENV.get("GITHUB_RUN_ATTEMPT") == "1"
         and re.fullmatch("[1-9][0-9]*", ENV.get("HG_ID", ""))
         and ENV.get("GITHUB_ACTOR_ID") == ENV["HG_ID"] and ENV.get("GITHUB_ACTOR")
         and ENV["GITHUB_ACTOR"] == ENV.get("GITHUB_TRIGGERING_ACTOR"), "Governor dispatch required.")
    if operation == warning.REHEARSE:
        need(ENV.get("RELEASE_KIND") == "code" and ENV.get("EVERY_ROW") == "no"
             and ENV.get("WINDOW_CONFIRMED") == "true", "Confirm the test interruption and code-only slot.")


def check_head():
    need(github("/git/ref/heads/fly-trial")["object"]["sha"] == ENV["GITHUB_SHA"],
         "The test branch changed. Check the serving push.")


def rehearsal_error(record):
    if record.get("clearance") == "unconfirmed":
        return "Test warning clearance unconfirmed. Inspect both test addresses."
    if record["site"] == "closed":
        return "Test site last verified closed. Keep it closed and contact the Governor."
    if record["site"] == "reopened" or record["phase"] == "clearing test warning":
        return "Warning clearance unconfirmed. Inspect both test addresses before any further action."
    if record["site"] == "opening":
        return "Test reopening unconfirmed. Check both addresses. Do not redeploy automatically."
    if record["site"] in ("closing", "checking"):
        return "Test closure unconfirmed. Check both addresses now."
    if record["phase"] in ("deploying closed", "waiting for the announced closure", "final warning check"):
        return "Full warning unproved. Do not close. Check both addresses and announce a new slot."
    return {
        "checking test plan": "Rehearsal refused. Check the serving test image, both addresses and the announced slot.",
        "checking test key": "Test warning key unavailable. Check the protected test key pair before retrying.",
        "arming test warning": "Warning unconfirmed. Do not close. Verify withdrawal at both test addresses.",
    }.get(record["phase"], "Test rehearsal refused. Check settings, serving push, addresses and release logins.")


def rehearsal_summary():
    passed = False
    digest = warning_digest()
    lines = ["Warning code " + digest]
    try:
        record = json.loads(RECORD.read_bytes())
        need(record["run"] == ENV["GITHUB_RUN_ID"] and record["stage"] == "test"
             and record["app"] == TEST and record["rehearsal"] is True
             and record["warning_code"] == digest, "Wrong rehearsal state.")
        lines.extend(f"{row['started_at']} {row['phase']} {row.get('ended_at', 'interrupted')}"
                     for row in record["phase_times"])
        elapsed = record.get("host_seconds", {})
        passed = (ENV.get("EXECUTION") == ENV.get("WITHDRAWAL") == "success"
                  and record.get("result") == record.get("phase") == "complete"
                  and record.get("notice_capability_verified") is True and record["site"] == "reopened"
                  and record["health"] == "passed" and not record["errors"]
                  and all(type(elapsed.get(h)) is int and elapsed[h] >= 900 for h in HOSTS["test"]))
    except (Exception, SystemExit):
        elapsed = {}
    for host in HOSTS["test"]:
        status = "closed, checked, reopened and clear" if passed else "sequence unconfirmed"
        lines.append(f"{host} · warning seconds {elapsed.get(host, 'unproved')} · {status}")
    text = "\n".join(["Test warning rehearsal " + ("PASS" if passed else "FAIL"), *lines])
    print(text, flush=True)
    with open(ENV["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write("~~~\n" + text + "\n~~~\n")
    need(passed, "No rehearsal pass. Check the last phase and both test addresses.")
    with open(ENV["GITHUB_OUTPUT"], "a") as output:
        output.write("digest=" + digest + "\n")


def install():
    # No installer shell and no Fly token in this step.
    version = "0.4.121"
    asset = f"flyctl_{version}_Linux_x86_64.tar.gz"
    release = json.loads(read("https://api.github.com/repos/superfly/flyctl/releases/tags/v" + version,
                              ENV["GH_TOKEN"])[0])
    item, = [entry for entry in release["assets"] if entry["name"] == asset]
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    need(not release["prerelease"] and not release["draft"] and
         all(datetime.fromisoformat(stamp) <= cutoff for stamp in
             (release["published_at"], item["updated_at"])), "The CLI has not cleared the age gate.")
    expected = ENV["FLYCTL_SHA256"]
    need(re.fullmatch("[0-9a-f]{64}", expected) and item.get("digest") == "sha256:" + expected,
         "Set the independently approved CLI archive SHA-256.")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "flyctl.tar.gz"
        with urlopen(f"https://github.com/superfly/flyctl/releases/download/v{version}/{asset}",
                     timeout=60) as stream:
            archive.write_bytes(stream.read())
        need(hashlib.sha256(archive.read_bytes()).hexdigest() == expected, "CLI archive mismatch.")
        with tarfile.open(archive) as tar:
            member = tar.getmember("flyctl")
            need(member.isfile(), "CLI missing.")
            target = Path(ENV["RUNNER_TEMP"]) / "flyctl"
            with target.open("xb") as out:
                out.write(tar.extractfile(member).read())
            target.chmod(0o700)


TEST_NOTICE = "No user warning on test (NO1)."


def verify_test():
    run_id = ENV["TEST_RUN"]
    digest = ENV["REQUEST_DIGEST"]
    need(re.fullmatch("[1-9][0-9]*", run_id) and re.fullmatch(DIGEST, digest), "Invalid test run or digest.")
    run = github("/actions/runs/" + run_id)
    current = github("/actions/runs/" + ENV["GITHUB_RUN_ID"])
    need(run["workflow_id"] == current["workflow_id"] and run["path"] == WORKFLOW
         and run["event"] == "push" and run["status"] == "completed" and run["conclusion"] == "success"
         and run["head_repository"]["full_name"] == ENV["GITHUB_REPOSITORY"]
         and run["head_branch"] == "fly-trial" and run["head_sha"] == ENV["GITHUB_SHA"]
         and run["run_attempt"] == 1, "No successful first-attempt trial push for this commit.")
    path = Path(ENV["RUNNER_TEMP"]) / "proof" / "release.json"
    need(path.is_file() and not path.is_symlink(), "Missing test record.")
    need(path.stat().st_size < RECORD_BYTES, f"Test record too large to read ({RECORD_BYTES} bytes or more).")
    test = json.loads(path.read_bytes())
    need(test.get("stage") == "test", "Wrong stage for test record.")
    need(test["digest"] == digest and test["run"] == run_id and test["commit"] == run["head_sha"]
         and test["release_app"] == "intevia-alpha-release-test" and test["stage"] == "test"
         and test["actor_id"] == run["actor"]["id"] and test["created"]
         and test["backup"]["type"] == "volume" and test["backup"]["status"] == "created"
         and re.fullmatch(r"vs_[A-Za-z0-9]+", test["backup"]["id"])
         and re.fullmatch(r"vol_[A-Za-z0-9]+", test["backup"]["volume"])
         and timed(test["backup"]["created_at"])
         and test["absent"] and test["machine_removed"]
         and test["cleanup_verified"] and test["migration_exit"] == 0 and test["app"] == TEST
         # An exempt test can prove live health, but cannot attest to a signed warning.
         and (test.get("notice_capability_verified") is True or (
             test.get("notice_capability_verified") is False and test.get("notice") == TEST_NOTICE
             and test["armed_at"] is None and test["notice_target"] is None
             and test["site"] == "reopened" and test["reopened"] and test["checked"]
             and test.get("phase_times") and test["phase_times"][-1]["phase"] == "complete"
             and any(p["phase"] == "verified live" for p in test["phase_times"])))
         and test["health"] == "passed" and test["phase"] == "complete"
         and re.fullmatch(HEAD, test["schema_head"]), "The test evidence does not match.")
    return test


API = "https://api.machines.dev/v1"
STAGE = warning.stage_for(ENV)
RELEASE = "intevia-alpha-release-" + (STAGE or "invalid")
MACHINES = API + "/apps/" + RELEASE + "/machines"
SAFE = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"


def now():
    return datetime.now(timezone.utc)


def mark_phase(record, phase, *, finish=False):
    # Timestamp transitions, including later repeats. A re-save is not a new phase.
    times = record.setdefault("phase_times", [])
    stamp = now().isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if phase != record["phase"]:
        if times:
            times[-1].setdefault("ended_at", stamp)
        times.append(dict(phase=phase, started_at=stamp))
        record["phase"] = phase
        print(f"{stamp} {phase}", flush=True)
    if finish and times:
        times[-1].setdefault("ended_at", stamp)


def certificate_issued(app, host):
    # Match flyctl v0.4.121 printCertificates' Issued branch for this app and host.
    rows = json.loads(cli(["certs", "list", "--app", app, "--json"], "FLY_API_TOKEN", timeout=9))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid certificate list")
    matches = [row for row in rows if row.get("hostname") == host]
    return (len(matches) == 1 and matches[0].get("has_custom_certificate") is False
            and matches[0].get("configured") is True and matches[0].get("has_fly_certificate") is True)


def check_addresses(stage, resolve=socket.getaddrinfo, issued=certificate_issued):
    # Two DNS lookups and one read-only certificate list. No running Machine required.
    def checked(host, operation, reason, read_error=None):
        def probe(name):
            try:
                return operation(name)
            except (TimeoutError, subprocess.TimeoutExpired):
                raise warning.Temporary(name) from None
            except (OSError, subprocess.SubprocessError, ValueError):
                raise SystemExit(f"{name}: {read_error or reason}.") from None

        try:
            result, = warning.bounded([host], probe, time.monotonic() + 10)
        except warning.Temporary:
            raise SystemExit(f"{host}: {reason} (timed out).") from None
        except SystemExit as error:
            if str(error) not in ("Late verification response.", "No verification time remaining."):
                raise
            raise SystemExit(f"{host}: {reason} (timed out).") from None
        need(result, f"{host}: {reason}.")

    app = {"test": TEST, "production": PROD}[stage]
    for host in HOSTS[stage]:
        checked(host, lambda name: resolve(name, 443, type=socket.SOCK_STREAM),
                "no address (DNS resolution failed)")
        if host != app + ".fly.dev":
            checked(host, lambda name: issued(app, name), "no issued certificate",
                    "cannot read certificate status with the stage token")


def api(url, key, method="GET", data=None, statuses=(200,), *, dated=False):
    token = ENV[key]
    need(token.strip(), "Missing protected Fly credential.")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if dated:
        headers["Cache-Control"] = "no-cache, no-store"
    body = None if data is None else json.dumps(data).encode()
    request = Request(url, method=method, headers=headers, data=body)
    with build_opener(NoRedirect).open(request, timeout=15) as response:
        if response.status not in statuses or response.headers.get("Link"):
            raise UnclearAnswer("Unconfirmed Fly response.")
        content = response.read()
        value = json.loads(content) if content else None
        if dated:
            try:
                date, = response.headers.get_all("Date", [])
                instant = parsedate_to_datetime(date)
                need(instant.utcoffset() == timedelta(0) and response.headers.get_all("Age", ["0"]) == ["0"],
                     windows.CLOCK)
            except Exception:
                raise SystemExit(windows.CLOCK) from None
            return value, instant
        return value


# Fly T-23477. The queued acknowledgement is not a listing status.
BACKUP_TYPES = ("full", "diff", "incr")
BACKUP_STATUSES = {"pending": "active", "completed": "complete", "failed": "failed"}
TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})"


def timed(value):
    """A backup time in the listing's form that is also a real date."""
    if type(value) is not str or not re.fullmatch(TIME, value):
        return False
    try:
        datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return False
    return True


def stamp(value):
    need(timed(value), "Backup time missing or invalid.")
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def started(row):
    """HU4. True when a settled (completed or failed) row has a valid start time.

    unchanged() reads that start when a baseline row leaves the listing. baseline()
    calls this only on an idle listing, which holds no pending row.
    """
    return (BACKUP_STATUSES.get(row.get("status")) in ("complete", "failed")
            and timed(row.get("started_at")))


def measured(row):
    """HU4. (start, finish, size) of a completed row whose valid start is not after its
    valid finish and whose size is an integer above 0; otherwise None.

    The release reads these three fields from its own full.
    """
    size = row.get("size_bytes")
    if (BACKUP_STATUSES.get(row.get("status")) != "complete" or not timed(row.get("started_at"))
            or not timed(row.get("finished_at")) or type(size) is not int or size <= 0):
        return None
    began, end = stamp(row["started_at"]), stamp(row["finished_at"])
    return (began, end, size) if began <= end else None


def test_volume():
    """Only the private test database app, with one attached data volume."""
    need(STAGE == "test", "Test volume access outside test.")
    base = API + "/apps/intevia-test-db/"
    token = "TEST_SNAPSHOT_TOKEN"
    def rows(kind):
        """The app's Machines or volumes that are not destroyed. A list with a broken row is refused whole."""
        found = within(time.monotonic() + CALL_SECONDS, lambda: api(base + kind, token))
        if not isinstance(found, list) or not all(isinstance(x, dict) and isinstance(x.get("state"), str)
                                                  for x in found):
            raise UnclearAnswer("Unconfirmed Fly response.")  # A list with a broken row is not the list.
        return [x for x in found if x["state"] != "destroyed"]

    machines, volumes = rows("machines"), rows("volumes")
    need(len(machines) == len(volumes) == 1 and machines[0]["state"] == "started"
         and machines[0]["region"] == volumes[0]["region"] == "lhr"
         and volumes[0]["attached_machine_id"] == machines[0]["id"]
         and volumes[0]["state"] == "created" and re.fullmatch(r"vol_[A-Za-z0-9]+", volumes[0]["id"]),
         "Confirm the test database Machine and its single data volume.")
    return volumes[0]["id"]


def volume_snapshot(record, save, volume, close_site):
    """Request one Fly snapshot and confirm completion on the same volume."""
    listings = []
    try:
        _volume_snapshot(record, save, volume, close_site, listings)
    except BaseException:
        # release() saves the record on refusal. Count escaped JSON, including the key and comma.
        def size(value):
            return len(json.dumps(value, separators=(",", ":")))

        budget = min(2048, 8191 - size(record) - 512)
        while listings and len(',"snapshot_listings":') + size(listings) > budget:
            if len(listings) == 1 and listings[0]["rows"]:
                listings[0]["rows"].pop()
            else:
                listings.pop(0)
        record["snapshot_listings"] = listings
        raise


def _volume_snapshot(record, save, volume, close_site, listings):
    need(record["stage"] == STAGE == "test" and test_volume() == volume, "Test volume changed.")
    url = API + "/apps/intevia-test-db/volumes/" + volume + "/snapshots"
    token = "TEST_SNAPSHOT_TOKEN"

    ambiguous = "Ambiguous test snapshot listing."
    usable = True

    def listing(*, poll=False):
        nonlocal usable
        try:
            rows = within(deadline if poll else time.monotonic() + CALL_SECONDS, lambda: api(url, token))
            kind = type(rows).__name__
        except NO_ANSWER as error:
            if not poll or clear_no("look", error):
                raise
            if isinstance(error, HTTPError):
                record["snapshot_last_status"] = error.code
            rows, kind = None, type(error).__name__
        # Keep unusable replies and the last answer only. Never retain raw provider objects.
        if usable and listings:
            listings.pop()
        sample = [{k: row[k][:64] for k in ("id", "status", "created_at") if isinstance(row.get(k), str)}
                  if isinstance(row, dict) else {} for row in (rows[:10] if isinstance(rows, list) else [])]
        listings.append(dict(at=now().isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                             type=kind, rows=sample))
        del listings[:-20]
        usable = (isinstance(rows, list) and all(
            isinstance(row, dict) and isinstance(row.get("id"), str)
            and re.fullmatch(r"vs_[A-Za-z0-9]+", row["id"]) for row in rows)
            and len({row["id"] for row in rows}) == len(rows))
        need(usable or poll, ambiguous)
        return {row["id"]: row for row in rows} if usable else {}

    def baseline(busy_message):
        rows = listing()
        need(not any(row["status"] in ("waiting", "running") for row in rows.values()), busy_message)
        return rows

    before = baseline("A test volume snapshot is waiting or running. Wait for it to finish.")
    close_site()
    need(test_volume() == volume, "Test volume changed.")
    # status_message() adds the closed-site ending (CLOSED) to this refusal.
    before.update(baseline("A test volume snapshot is waiting or running. "
                           "Follow the runbook's recovery section."))  # Exclude IDs seen on either side of closure.
    save("requesting test volume snapshot")
    deadline = time.monotonic() + 600
    reply, accepted = within(deadline, lambda: api(url, token, "POST", dated=True))
    # The documented example returns Msg.backup.graph_id. A 200 alone
    # schedules work, so always confirm on the volume's snapshots endpoint.
    message = (reply or {}).get("Msg")
    backup = message.get("backup") if message is not None else None
    expected = backup.get("graph_id") if backup is not None else None
    while time.monotonic() < deadline:
        rows = listing(poll=True)
        new = rows.keys() - before.keys()
        need(len(new) <= 1, "Competing test snapshots.")
        if new:
            ident, = new
            need(expected in (None, ident), "Test snapshot identity changed.")
            expected = ident
            row = rows[ident]
            if row.get("status") == "created":
                # The POST's whole-second Date can tick over after Fly stamps the snapshot.
                need(stamp(row["created_at"]) >= accepted - timedelta(seconds=1),
                     "Test snapshot completion unconfirmed.")
                try:
                    attached = within(deadline, test_volume)
                except NO_ANSWER as error:
                    if clear_no("look", error):
                        raise
                    if isinstance(error, HTTPError):
                        record["snapshot_last_status"] = error.code
                else:
                    need(attached == volume, "Test snapshot completion unconfirmed.")
                    record["backup"] = dict(id=ident, volume=volume, status="created", type="volume",
                                            created_at=row["created_at"])
                    save("test volume snapshot verified")
                    return
            else:
                need(row.get("status") in ("waiting", "running"), "Test snapshot failed or unknown.")
        time.sleep(min(5, max(0, deadline - time.monotonic())))
    code = record.get("snapshot_last_status")
    said = f" Fly last refused with HTTP {code}." if code else ""
    need(usable, ambiguous + said)
    raise SystemExit("Test snapshot was not confirmed within 10 minutes." + said)


# Provisional ceiling for small runner lag pending T2. Always reserve the full amount.
RUNNER_LAG_SECONDS = 0.100
# Fly's Date header is behind the moment of its reply: 1.4 to 2.3 seconds, measured 23 December 2026.
# This is the one allowance for it. Every rule that sets a time from Fly beside another reads it through
# fly_latest, from the first reading to the last check.
FLY_DATE_BEHIND_SECONDS = 5


def fly_latest(date):
    """The latest moment a reply could have been made, given the Date it carries (seconds, or a datetime).

    The Date is a whole second and may be behind by the allowance, so the reply was made at or after the
    Date and before this moment. The earliest moment is the Date itself."""
    if isinstance(date, datetime):
        return date + timedelta(seconds=1 + FLY_DATE_BEHIND_SECONDS)
    return date + 1 + FLY_DATE_BEHIND_SECONDS


# How many times one of the last backup checks may read before it has an answer dated later than the last
# one accepted. Fly's Date can stand still for up to the allowance, so a few more reads than that.
FRESH_READS = 2 + FLY_DATE_BEHIND_SECONDS + 1


def backup_name(reply):
    """The new backup's own ID, where Fly's reply to the request is that backup's row; otherwise None."""
    row = reply.get("data") if type(reply) is dict and type(reply.get("data")) is dict else reply
    if (type(row) is dict and row.get("type") == "full" and type(row.get("id")) is str
            and re.fullmatch(SAFE, row["id"])):
        return row["id"]
    return None


class Timing:
    def __init__(self, record):
        self.record = record
        self.slot = record.get("slot")
        self.wall = self.last = time.time()
        self.tick = time.monotonic()
        self.previous = self.sample = None
        self.phase = None

    def now(self, *, latest=False):
        instant = time.time()
        windows.require(instant >= self.last and abs(instant - self.wall - (time.monotonic() - self.tick)) < 1,
                  windows.CLOCK)
        self.last = instant
        return instant + RUNNER_LAG_SECONDS if latest else instant

    def dated(self, date, sent):
        observed = self.now()
        received = time.monotonic()
        start = date.timestamp()
        transit = received - sent
        # Recorded first, so a refusal here shows the three figures it was made on.
        self.record.update(provider_at=date.isoformat(), runner_at=observed, transit=transit)
        # A later reply may carry an earlier Date, because the Date's lag varies inside the allowance.
        # It may not be so early that it must have been made before the last one.
        windows.require(0 <= transit < 10 and observed + RUNNER_LAG_SECONDS >= start
                        and observed < fly_latest(start) + transit
                        and (self.previous is None or fly_latest(start) > self.previous), windows.CLOCK)
        self.previous = start
        self.sample = (start, sent, received)

    def dispatch(self, *, preview=False):
        windows.require(self.sample is not None, windows.CLOCK)
        start, sent, received = self.sample
        now = self.now()
        tick = time.monotonic()
        windows.require(0 <= tick - sent < 10, windows.CLOCK)
        margin = self.slot["dispatch_ms"] / 1000
        # The reply was made between its Date and fly_latest of it. Allow the entire round trip and
        # elapsed inspection time. The runner reading is an independent point.
        windows.actual(self.slot, now)
        windows.actual(self.slot, start)
        upper = fly_latest(start) + (tick - sent) + margin
        cutoff = self.slot["cutoff"]
        worst = max(upper, now + margin)
        windows.require(upper + RUNNER_LAG_SECONDS <= cutoff and now + margin + RUNNER_LAG_SECONDS < cutoff
                        and start + (tick - received) <= now + RUNNER_LAG_SECONDS and now < upper, windows.CLOCK)
        self.record.update(close_clock=dict(runner=now, provider=start, upper=upper + RUNNER_LAG_SECONDS,
                                            slack=cutoff - (worst + RUNNER_LAG_SECONDS)))
        if preview:
            return
        self.origin = tick
        self.worst = worst  # Keep the original D deadline. Debit lag only on the spending side.
        self.enter("close")

    def budget_time(self, tick):
        return max(self.now(), self.worst + (tick - self.origin)) + RUNNER_LAG_SECONDS

    def enter(self, name):
        phases = self.slot["phases"]
        tick = time.monotonic()
        now = self.budget_time(tick)
        prior = self.phase
        spent = tick - self.began if prior else 0
        if prior:
            self.record.setdefault("elapsed", {})[prior] = spent
        following = windows.PHASES[windows.PHASES.index(name):] if name else ()
        need = sum(phases[k] for k in following) + self.slot["reserve"]
        slack = self.slot["end"] - now - need
        self.record["remaining_slack"] = slack
        if (prior and spent > phases[prior]) or slack <= 0 or now >= self.worst + self.slot["D"]:
            self.record["overrun"] = prior or "dispatch"
            raise SystemExit("The reviewed closure budget was exceeded. Stop new actions and report the incident.")
        self.phase = name
        self.began = tick

    def limit(self, normal):
        """Clip read-only waits only. A running command and cleanup keep their own ceilings."""
        self.guard()
        p = self.slot["phases"]
        future = sum(p[k] for k in windows.PHASES[windows.PHASES.index(self.phase)+1:])
        tick = time.monotonic()
        now = self.budget_time(tick)
        return min(normal, self.began + p[self.phase],
                   tick + self.slot["end"] - now - future - self.slot["reserve"])

    def guard(self):
        now = self.budget_time(time.monotonic())
        p = self.slot["phases"]
        future = sum(p[k] for k in windows.PHASES[windows.PHASES.index(self.phase)+1:])
        if (time.monotonic() - self.began >= p[self.phase] or
                now + future + self.slot["reserve"] >= self.slot["end"]):
            self.record["overrun"] = self.phase
            raise SystemExit("The reviewed closure budget was exceeded. Stop new actions and report the incident.")


def named_backup(record, save, close_site, timing, *, early=False):
    """DB7a. Bind one new completed full backup to this promotion by evidence."""
    cluster = bound(record).cluster
    need(STAGE == record["stage"] == "production" and cluster,
         "Check the Basic cluster ID.")
    url = API + "/postgres/" + cluster + "/backups"
    record["cluster"] = cluster
    deadline = time.monotonic() + 600
    preparing = True
    cutoff = timing.slot["cutoff"]
    busy_ids = set()

    def check_wait():
        if early:
            return need(time.monotonic() < deadline, windows.CLOCK)
        if preparing:
            need(time.monotonic() < deadline,
                 "No stable idle backup inventory within 10 minutes. Site closure not attempted.")
            windows.actual(timing.slot, timing.now(latest=True))
        else:
            need(time.monotonic() < deadline, windows.CLOCK)
            timing.guard()

    def clock(instant, sent):
        need(time.monotonic() < deadline, windows.CLOCK)
        timing.dated(instant, sent)

    def listing():
        tries = 0
        while True:
            check_wait()
            sent = time.monotonic()
            try:
                limit = min(deadline, sent + cutoff - timing.now(latest=True)) if preparing else timing.limit(deadline)
                pair, = warning.bounded(["backup inventory"],
                                        lambda _: api(url, "MPG_BACKUP_TOKEN", dated=True), limit)
                page, instant = pair
            except warning.Temporary:
                check_wait()
                raise SystemExit(windows.CLOCK) from None
            try:
                clock(instant, sent)
                break
            except SystemExit as doubt:
                # A read whose Date is doubtful is read again, inside the same time limit, at most twice
                # more. Only a read is ever repeated: the request for a backup is sent once.
                tries += 1
                if str(doubt) != windows.CLOCK or tries >= 3 or time.monotonic() + 1 >= limit:
                    raise
                record["doubtful_reads"] = record.get("doubtful_reads", 0) + 1
                time.sleep(1)
        need(type(page) is dict and set(page) == {"data"} and type(page["data"]) is list,
             "Fly returned an incomplete backup list.")
        rows = {}
        for row in page["data"]:
            need(type(row) is dict and type(row.get("id")) is str
                 and re.fullmatch(SAFE, row["id"]) and row["id"] not in rows
                 and row.get("type") in BACKUP_TYPES
                 and type(row.get("status")) is str and row["status"] in BACKUP_STATUSES,
                 "Ambiguous backup listing. Site closure not attempted." if preparing
                 else "Ambiguous backup listing.")
            rows[row["id"]] = row
        if early:
            return rows, instant
        if preparing:
            active = {k for k in rows if BACKUP_STATUSES[rows[k]["status"]] == "active"}
            proved = bool(active & busy_ids) and instant.timestamp() >= cutoff
            if proved:
                record["busy_through_cutoff"] = True
            if active:
                record["_pending"] = sorted(active)
                record["busy_observed"] = instant.isoformat()
            else:
                record.pop("_pending", None)
            busy_ids.clear()
            busy_ids.update(active)
            windows.actual(timing.slot, instant.timestamp() if proved else timing.now(latest=True), busy=proved)
        else:
            check_wait()
        return rows, instant

    if early:
        # One reading before the wait for the closing time. It keeps and binds nothing: the reading at closing decides.
        rows, _ = listing()
        need(all(started(row) for row in rows.values() if BACKUP_STATUSES[row["status"]] != "active")
             and any(measured(row) for row in rows.values()),
             "Backup times or size missing or invalid. Site closure not attempted.")
        timing.previous = timing.sample = None
        return

    def unchanged(rows, instant):
        # Keep every original ID excluded, even after retention removes a row.
        return all(rows[key] == old if key in rows else
                   stamp(old["started_at"]) <= instant - timedelta(days=9)
                   for key, old in before.items())

    def baseline():
        # Require two successive identical idle inventories within one budget.
        idle = None
        while True:
            rows, instant = listing()
            if any(BACKUP_STATUSES[row["status"]] == "active" for row in rows.values()):
                idle = None
            elif rows == idle:
                check_wait()  # Include validation and comparison in the same idle budget.
                # HU4. Prove before closure the fields read after it.
                need(any(BACKUP_STATUSES[row["status"]] == "complete" for row in rows.values()),
                     "No completed backup is listed yet. Site closure not attempted.")
                need(all(started(row) for row in rows.values())
                     and any(measured(row) for row in rows.values()),
                     "Backup times or size missing or invalid. Site closure not attempted.")
                return rows, instant
            else:
                idle = rows
            remaining = min(deadline - time.monotonic(), cutoff - timing.now(latest=True))
            time.sleep(max(0, min(5, remaining)))

    save("waiting for idle cluster before closure")
    before, last = baseline()
    record.update(baseline_count=len(before), baseline_at=last.isoformat(),
                  baseline_sha256=hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest())
    failed = [row for row in before.values() if row["status"] == "failed"]
    record["failed_row_evidence"] = dict(rows=len(failed), valid_starts=sum(map(started, failed)))

    def fresh():
        current, _ = listing()
        need(current == before and not busy_ids, "Idle backup evidence changed before closure.")
        check_wait()

    close_site(deadline, fresh)
    preparing = False
    timing.enter("copies")
    # Never silently absorb a full that arrived during closure into the baseline.
    deadline = time.monotonic() + 600
    current, listed = listing()
    need(unchanged(current, listed)
         and not any(current[k]["type"] == "full" or current[k]["status"] == "pending"
                     for k in current.keys() - before.keys()),
         "Backup history changed or another full appeared during closure. Check Fly.")
    # The site is shut, and this list, made after it was shut, shows no new full. So a full that begins
    # after the latest moment this list could have been made began after the site was shut. That is the
    # proof, whoever's request began it. The request waits until that moment, and one whole second more
    # for a start time Fly may give to the second, have certainly passed, so its own full cannot fall short.
    shut = fly_latest(listed)
    seen_at = time.monotonic()
    save("requesting full backup")

    def pause(seconds):
        time.sleep(max(0, min(seconds, timing.limit(deadline) - time.monotonic())))
        check_wait()

    pause(seen_at + 2 + FLY_DATE_BEHIND_SECONDS + RUNNER_LAG_SECONDS - time.monotonic())
    if "repair" in record:
        repair.guard(runner, record, deadline=timing.limit(deadline))
        current, listed = listing()
        need(unchanged(current, listed) and not any(
            current[k]["type"] == "full" or current[k]["status"] == "pending"
            for k in current.keys() - before.keys()), "Backup changed before repair request.")
    # Sent once, never again. Its reply's Date is not read: nothing rests on it.
    named = backup_name(within(timing.limit(deadline),
                               lambda: api(url, "MPG_BACKUP_TOKEN", "POST", {"type": "full"}, (202,))))
    need(named not in before, "Fly named an earlier backup in its reply.")
    record.update(backup_requested_at=now().isoformat(), backup_after=shut.isoformat(), backup_named=named is not None)
    save("waiting for one completed full backup")
    seen = None

    def observe():
        nonlocal seen
        rows, instant = listing()
        need(unchanged(rows, instant), "The earlier backup inventory changed.")
        if "repair" in record:
            repair.no_competing_backup(rows)
        # DT1. Only a full backup can be mistaken for the requested full.
        new = {key for key in rows.keys() - before.keys() if rows[key]["type"] == "full"}
        if not new and seen is None:
            return None, instant
        need(len(new) == 1, "The requested full backup is missing or more than one appeared.")
        key, = new
        row = rows[key]
        need(row["type"] == "full" and seen in (None, key), "The full backup identity changed after the request.")
        need(named in (None, key), "The full backup is not the one Fly named in its reply.")
        seen = key
        if BACKUP_STATUSES[row["status"]] != "complete":
            need(BACKUP_STATUSES[row["status"]] == "active", "The full backup failed or its status is unknown.")
            return None, instant
        fields = measured(row)
        need(fields is not None, "New backup's times or size missing or invalid.")
        began, end, size = fields
        # It began after the site was shut, and ended before the latest moment this reading could have been made.
        need(shut < began and end < fly_latest(instant),
             "New backup's times fall outside the request.")
        # accepted_at is the moment the backup had to begin after. The way back reads it by this name.
        return dict(id=key, label="intevia-before-" + record["run"], cluster=cluster,
                    accepted_at=shut.isoformat(), started_at=began.isoformat(),
                    finished_at=end.isoformat(), size_bytes=size, type=row["type"], status=row["status"]), instant

    latest = None
    while time.monotonic() < deadline:
        proof, latest = observe()
        if proof:
            break
        pause(5)
    else:
        raise SystemExit("No completed full backup was confirmed within the time limit.")

    def recheck(point):
        # Each check rests on an answer dated later than the last one accepted (direction 154), so the same
        # answer sent again cannot pass twice. A read that is not later is asked again, a second apart, a few
        # times inside the same time limits every read keeps. Only reads repeat: the backup was asked for once.
        nonlocal latest
        for _ in range(FRESH_READS):
            current, instant = observe()
            if instant > latest:
                break
            record["stale_reads"] = record.get("stale_reads", 0) + 1
            pause(1)
        else:
            raise SystemExit(windows.CLOCK)
        need(current == proof,
             "The verified full backup could not be confirmed again.")
        latest = instant
        record[point] = instant.isoformat()

    pause(5)
    recheck("backup_verified_at")
    record["backup"] = proof
    record["backup_retention"] = "usable for 10 days from " + proof["started_at"] + " (maximum, verify availability)"
    record["restore_original_id"] = cluster
    save("backup verified")
    return recheck


def runner_env(fly=False):
    allowed = ("PATH", "HOME", "DOCKER_CONFIG", "FLY_NO_UPDATE_CHECK", "RUNNER_TEMP", "LANG")
    clean = {k: ENV[k] for k in allowed if k in ENV}
    if fly:
        clean["FLY_API_TOKEN"] = ENV["FLY_API_TOKEN"]
    return clean


def command(args, fly=False):
    subprocess.run(args, check=True, env=runner_env(fly), stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=1100)


def cli(args, token, payload=None, timeout=40):
    env = runner_env()
    env["FLY_API_TOKEN"] = ENV[token]
    return subprocess.run([str(Path(ENV["RUNNER_TEMP"]) / "flyctl"), *args], env=env,
                          input=payload, check=True, timeout=timeout,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


# The slowest console read on record took 39.4 seconds, and one stopped at the old limit of 40.
READ_SECONDS = 150
# The receiver ends first: 120 seconds for the login, then its check, then the migration
# (intevia/fly_migrate.py). From empty, 165 core migrations took 418.9 seconds on test.
# One figure: the window check holds an approved migration window to the same limit.
FORWARD_SECONDS = windows.FORWARD
# What the release Machine is told: "migration", or "code" for a release approved as holding none
# (KIND in intevia/fly_migrate.py reads the same name).
RELEASE_KIND = "INTEVIA_RELEASE_KIND"


def console_read(args, token, payload, *, timing=None):
    # A read changes nothing on the Machine, so one more try after a timeout is safe.
    # Never send through this. The migration login goes once, through cli.
    for last in (False, True):
        try:
            timeout = READ_SECONDS
            if timing:
                timeout = timing.limit(time.monotonic() + READ_SECONDS) - time.monotonic()
                need(timeout > 0, "No time left for the demonstration check.")
            return cli(args, token, payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            if last:
                raise


def allowance(until, maximum):
    """Give back how many seconds one command may take: ``maximum``, or what is left before ``until`` if that is
    less. With nothing left, TimeoutError."""
    left = until - time.monotonic()
    if left <= 0:
        raise TimeoutError("Login cleanup time spent.")
    return min(left, maximum)


def test_role(record, action, payload=None, *, until=float("inf")):
    need(STAGE == "test", "Test only.")
    if record.get("rehearsal"):
        need(action == "list" and payload is None, "Rehearsal can only list release logins.")
    env = runner_env()
    env["FLY_API_TOKEN"] = ENV["TEST_PROXY_TOKEN"]
    client = runner_env()
    client["TEST_DB_ADMIN"] = ENV["TEST_DB_ADMIN"]
    args = [str(Path(ENV["RUNNER_TEMP"]) / "flyctl"), "proxy", "15432:5432",
            "intevia-test-db.internal", "--app", "intevia-test-db", "--bind-addr", "127.0.0.1"]
    allowance(until, 1)
    with subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as tunnel:
        try:
            import socket
            started = time.monotonic()
            deadline = min(started + 60, until)
            while True:
                waited = time.monotonic() - started
                if tunnel.poll() is not None:
                    raise SystemExit(f"Private test tunnel failed after {waited:.1f} seconds.")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise SystemExit(f"Test tunnel did not open after {waited:.1f} seconds.")
                try:
                    with socket.create_connection(("127.0.0.1", 15432), timeout=min(left, 1)):
                        break
                except OSError:
                    left = deadline - time.monotonic()
                    if left > 0:
                        time.sleep(min(left, .25))
            if record.get("rehearsal"):
                # No build or Docker credentials. Use the same pinned driver and list helper.
                python = Path(ENV["RUNNER_TEMP"]) / "warning-db/bin/python"
                return subprocess.run([str(python), "-I", "ops/fly/test_role.py", record["login"], "list"],
                                      env=client, timeout=allowance(until, 25), check=True, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL).stdout
            return subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=host",
                                   "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                                   "-i", "-e", "TEST_DB_ADMIN", "-v",
                                   str(Path("ops/fly/test_role.py").resolve()) + ":/role.py:ro",
                                   "--entrypoint", "python", IMAGE + "@" + record["digest"],
                                   "-I", "/role.py", record["login"], action],
                                  input=payload or b"", env=client, timeout=allowance(until, 25), check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        finally:
            if tunnel.poll() is None:
                tunnel.terminate()
                try:
                    tunnel.wait(timeout=max(0, min(3, until - time.monotonic())))
                except subprocess.TimeoutExpired:
                    tunnel.kill()
                    tunnel.wait()


LEGACY_PRODUCTION = "3x9jv028vzp06qp7"


def leftover_logins(record):
    """The names of the migration logins that the database still lists. Any release's login counts, not only this
    one's."""
    names = accounts(record)
    need(not any(n.startswith("opening_") for n in names),
         "Check leftover opening login. Confirm removal before continuing (B8a).")
    return [n for n in names if n.startswith("migrate_")]


def asked_again(look):
    """Make one look and give its answer. An answer that settles nothing is asked for again, twice at most, two
    seconds apart. A clear refusal, or a third such answer, is raised. Only for a look, which changes nothing:
    never send a login, a start, a stop or a delete through this."""
    for last in (False, False, True):
        try:
            return look()
        except (*NO_ANSWER, subprocess.SubprocessError) as error:
            if last or clear_no("look", error):
                raise
        time.sleep(2)


def still_none(*checks):
    """Refuse to go on if anything is found. Each check is a pair: a look, and the words of the refusal. One empty
    answer can be wrong, so all the looks are made in two rounds, two seconds apart. Anything found ends it at
    once. A look whose answer settles nothing is made again inside its round (asked_again)."""
    for again in (False, True):
        if again:
            time.sleep(2)
        for look, refusal in checks:
            need(not asked_again(look), refusal)


def check_machines():
    """Look once at the release app, and give back its Machines that are not destroyed. The look has CALL_SECONDS.
    Any answer that is not a whole list is raised, and never given as an empty one."""
    return within(time.monotonic() + CALL_SECONDS, machines)


def check_blockers(record, *, check_branch=False):
    if check_branch:
        check_head()
    still_none((check_machines, "Inspect the prior release Machine first."),
               (lambda: leftover_logins(record), "Check leftover migration login."))


# Reserve two complete lists in addition to the existing receipt allowance.
LIST_BYTES = 24 * 1024


def image_atomicity(digest):
    try:
        script = Path(__file__).with_name("atomic_read.py").read_bytes()
        raw = subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none",
                              "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                              "-i", "--entrypoint", "python", IMAGE + "@" + digest, "-I", "-"],
                             env=runner_env(), input=script, timeout=60, check=True,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        flags = json.loads(raw)
        expected = {f"{app}.{file.stem}" for app in APPS
                    for file in (Path(__file__).resolve().parents[2] / app / "migrations").glob("[0-9]*.py")}
        if (not isinstance(flags, dict) or not expected or not expected.issubset(flags)
                or not all(re.fullmatch(r"\w+\.\w+", name) and type(value) is bool for name, value in flags.items())):
            return None
        exceptions = sorted(name for name in flags if not flags[name])
        if len(json.dumps(exceptions)) <= 2048:
            return dict(image=digest, checked=len(flags), non_atomic=exceptions)
    except Exception:
        pass
    return None


def atomic_plan(proof, digest, names):
    if (not isinstance(proof, dict) or proof.get("image") != digest
            or type(proof.get("checked")) is not int or proof["checked"] <= 0):
        return "unknown"
    excluded = proof.get("non_atomic")
    if (not isinstance(excluded, list) or len(excluded) > proof["checked"]
            or not all(isinstance(n, str) and re.fullmatch(r"\w+\.\w+", n) for n in excluded)):
        return "unknown"
    return "non-atomic" if set(excluded).difference(names) else "atomic"


def ordered_digest(names):
    encoded = json.dumps(names, separators=(",", ":")).encode()
    need(len(encoded) <= LIST_BYTES, "Database migration list too large to keep in the release record.")
    return hashlib.sha256(encoded).hexdigest()


def read_site(app, machine, selected, row="", *, last=False, named=False, deadline=None, exclusive=False, repair_login=None):
    try:
        data = Path(__file__).with_name("way_back_read.py").read_bytes()
        query = "repair" if exclusive else "after-release" if named and last else "last-migration" if last else row
        if repair_login is not None:
            need(exclusive and re.fullmatch(r"migrate_[0-9]+", repair_login), "Invalid repair login.")
            query += " " + repair_login
        command = f"/usr/local/bin/python - {app} {selected.host} {query}".rstrip()
        args = ["ssh", "console", "--app", app, "--machine", machine, "--pty=false", "-C", command]
        if deadline is None:
            raw = console_read(args, "FLY_API_TOKEN", data)
        else:
            raw = cli(args, "FLY_API_TOKEN", data, timeout=allowance(deadline, AFTER_SECONDS))
    except subprocess.TimeoutExpired:
        if deadline is not None:
            raise TimeoutError from None
        raise SystemExit(f"Database read ran out of time twice, at {READ_SECONDS} seconds a try. "
                         "The read itself changes nothing.") from None
    except Exception as error:
        if deadline is not None and isinstance(error, TimeoutError):
            raise
        raise SystemExit("Database read command failed. Check website SSH access, app settings and database password"
                         + (", or the WAY_BACK_ROW table and field names." if row else ".")) from None
    try:
        answer = json.loads(raw)
    except (ValueError, TypeError):
        answer = None
    need(isinstance(answer, dict), "Database read returned invalid JSON.")
    if exclusive:
        need(answer.get("exclusive") is True, "Repair requires an idle database with no other writer.")
    if named and last and answer.get("writers") is True:
        raise WriterPresent
    need(answer.get("host") == selected.host, "Database read returned the wrong website or direct connection.")
    need(answer.get("identity") is True, "Database read returned the wrong database, role or server version.")
    count, digest = answer.get("count"), answer.get("sha256")
    need(type(count) is int and (count > 0 or named and last and count == 0),
         "Database read returned an invalid migration count.")
    need(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest), "Database read returned an invalid migration fingerprint.")
    if row:
        need(type(answer.get("matches")) is int and answer["matches"] == 1, "Database read did not match the known record exactly once.")
    found = dict(target=selected.binding, count=count, sha256=digest)
    if last and not named:
        found["last"] = migration_name(answer.get("last"))
    if named:  # Only on asking: the way back compares the rest of this whole.
        names = answer.get("names")
        need(isinstance(names, list) and len(names) == count and
             all(isinstance(n, str) and re.fullmatch(r"\w+\.\w+", n) for n in names),
             "Database read returned an incomplete migration list. Site remains open.")
        digest = ordered_digest(names)
        need(answer.get("ordered_sha256") == digest, "Database read returned an inconsistent ordered list.")
        schema = answer.get("schema_sha256")
        if not isinstance(schema, str) or not re.fullmatch("[a-f0-9]{64}", schema):
            need(last, "Database structure could not be read. Site remains open.")
            schema = None
        found.update(names=names, ordered_sha256=digest, schema_sha256=schema)
        extra = answer.get("repair_sha256")
        if isinstance(extra, str) and re.fullmatch("[a-f0-9]{64}", extra):
            found["repair_sha256"] = extra
        if last:
            found["last"] = migration_name(names[-1]) if names else None
    return found


# INTEVIA's own apps that hold migrations. Django's own few are not in the checkout, and are not counted.
APPS = ("core", "email_foundation")
# Production release 5, 28 December 2026: 79 migrations in 48.4 seconds, on a Machine that was not being slowed.
EACH_SECONDS = 48.4 / 79
# Three times what was measured, as the receiver's own limits have (intevia/fly_migrate.py).
ROOM = 3


# Before anything closes: count the migrations that the database lacks, and refuse if they do not fit the
# receiver's limit with room. ``names`` are those it has, and None is a database that nobody could read.
def check_room(record, names, picture=None):
    held = [f"{app}.{path.stem}" for app in APPS
            for path in (Path(__file__).resolve().parents[2] / app / "migrations").glob("[0-9]*.py")]
    room = record["migration_room"] = dict(limit=MIGRATE_SECONDS, missing="not known", seconds="not known")
    if names is None:
        need(len(set(held)) * EACH_SECONDS * ROOM <= MIGRATE_SECONDS,
             "The migration list is not known, and the whole list would not fit one release. Nothing was changed.")
        print("Migrations missing: not known, because no website could read the database. The release goes on.", flush=True)
        return
    missing = len(set(held) - set(names))
    seconds = math.ceil(missing * EACH_SECONDS)
    room.update(missing=missing, seconds=seconds)
    text = (f"Migrations missing: {missing}. Measured time for them: {seconds} seconds, and {math.ceil(missing * EACH_SECONDS * ROOM)} "
            f"with room. Limit: {MIGRATE_SECONDS} seconds.")
    print(text, flush=True)
    need(missing * EACH_SECONDS * ROOM <= MIGRATE_SECONDS, "Too many migrations for one release. " + text + " Nothing was changed.")
    if picture is not None:
        room["picture"] = picture
        text = f"Measured time to read the record once: {picture} seconds. It is read before the migrations and after them."
        print(text, flush=True)
        need(picture * ROOM <= record_picture.SECONDS and (missing * EACH_SECONDS + 2 * picture) * ROOM <= MIGRATE_SECONDS,
             "The migrations and the two readings of the record do not fit one release. " + text + " Nothing was changed.")


# The list of migrations is read once after a release that failed. The slowest console read on record took 39.4
# seconds. This is three times that, for the look at Fly and the read together. The cleanup is over by then.
AFTER_SECONDS = 120


def outstanding_machine(record, deadline):
    rows = within(deadline, machines)
    if record.get("machine_hold") and record.get("stopped_at") and len(rows) == 1:
        item = rows[0]
        if (item["id"] == record["machine_id"] and item["name"] == record["machine_name"]
                and item["state"] == "stopped"):
            return False
    return bool(rows)


class WriterPresent(Exception):
    pass


# The stop on purpose (capture AQX, direction 805). One release may stop by itself after its changes are final, so that
# the way back from its backup can be proved on Production. Two keys must be turned for the same release: the choice on
# this run's form, and a repository variable that names this one commit. Neither can travel: the choice belongs to one
# run, and a variable that names another commit holds that release back before anything is touched.
STOP_WORDS = "stop after the changes, and go back to the backup"
STOP_AHEAD = "This release will stop on purpose after its changes are final."
STOPPED = ("Stopped on purpose, after the changes were made final, to prove the way back from the backup (capture AQX). "
           "The site is closed. Nothing is wrong. Go back to the backup: part B.")
UNTOUCHED = " This run changed nothing. Check both addresses."


# The way back puts the version that is open now on the restored copy. It can open there only if it holds these two, and the
# look at a closed copy that lands with them (direction 832).
WAY_BACK_NEEDS = {"core.0530_a_restored_database_may_open", "core.0531_only_the_login_of_one_run_writes_an_opening"}
NO_WAY_BACK = ("The version that is open now could not open its restored backup. It does not hold migrations 0530 and 0531. "
               "Bring them to Production with an ordinary release first. Nothing was changed. Site remains open.")


def stop_on_purpose(choice, named, commit, stage, kind, first):
    choice, named = (choice or "no").strip(), (named or "").strip()
    need(choice in ("no", STOP_WORDS), "Check the choice to prove the way back." + UNTOUCHED)
    if choice == "no" and not named:
        return False
    need(not named or named == commit, "PROVE_WAY_BACK_COMMIT names another release. Delete it." + UNTOUCHED)
    need(choice != "no", "PROVE_WAY_BACK_COMMIT names this release, and its form does not ask it to stop. "
                         "Choose the stop on the form, or delete the variable." + UNTOUCHED)
    need(named, "The form asks this release to stop on purpose, and PROVE_WAY_BACK_COMMIT does not name it." + UNTOUCHED)
    need(stage == "production", "The stop on purpose is built for Production alone." + UNTOUCHED)
    need(kind != "code" and not first, "A release of code alone, or a first release, has no backup to go back to. "
                                       "It cannot stop on purpose." + UNTOUCHED)
    return True


def database_after(record, save):
    if (record.get("rehearsal") or record.get("live_requested") or "database_after" in record
            or record.get("site") not in ("closed", "checking")
            or any("interrupted" in error for error in record["errors"])):
        return
    before = record.get("predecessor")
    compare = isinstance(before, dict)
    if not compare and not record.get("sent"):
        return
    # Never spend the read allowance ahead of cleanup. A stopped, held Machine
    # still needs a matching stopped identity. Silence does not establish a stop.
    held = record.get("machine_hold") and record.get("stopped_at")
    settled = record.get("absent") and (record.get("cleanup_verified") or held)
    receiver = record.get("sent") or record.get("machine_name") or record.get("creation_unconfirmed")
    stopped = record.get("machine_removed") or record.get("stopped_at")
    if (record.get("creation_attempt") and not settled) or (receiver and not stopped):
        record.update(database_after="not read", history_result="cleanup unconfirmed")
        return

    deadline = time.monotonic() + AFTER_SECONDS

    def look():
        selected = bound(record)
        if compare:
            # A blocker can itself be the reason this release stopped after closure.
            try:
                still_none((lambda: outstanding_machine(record, deadline), "A release Machine may still be working."))
            except SystemExit as error:
                if "interrupted" in str(error):
                    raise
                raise WriterPresent from None
        live, = fleet(record["app"])
        if compare:
            serving_target(live, selected)
            need(live["config"]["env"].get("INTEVIA_MODE") in ("closed", "check"),
                 "Website closure not confirmed.")
        return read_site(record["app"], live["id"], selected, last=True, named=compare, deadline=deadline)

    try:
        after = ended(AFTER_SECONDS, look)
        if time.monotonic() >= deadline:
            raise TimeoutError
        if compare:
            fields = ("target", "count", "sha256", "ordered_sha256", "names")
            same = all(before[key] == after[key] for key in fields)
            record["history_result"] = "same" if same else "different"
            prior = before.get("schema_sha256")
            current = after.get("schema_sha256")
            record["structure_result"] = ("unreadable" if not prior or not current else
                                          "same" if prior == current else "different")
        record["database_after"] = after
    except WriterPresent:
        record.update(database_after="not read", history_result="writers")
    except (TimeoutError, subprocess.TimeoutExpired):
        record.update(database_after="not read", history_result="late")
    except (Exception, SystemExit):
        record.update(database_after="not read", history_result="unreadable")


def failed_here(record, *, stopped=False):
    """Note in the record at which step the release first failed, and when. A second call changes nothing.
    ``stopped`` is for a run that was cut off: the step is the last one saved, and the time is "not known"."""
    if "failed_at" not in record:
        record["failed_at"] = record.get("phase")
        record["failed_time"] = "not known" if stopped else now().isoformat(timespec="seconds")


def demonstration_check(record, save, timing, *, digest=None):
    # Production only. The new image is serving closed, in check mode, on the migrated database:
    # the one moment its own code can read production before the site opens. Any refusal here
    # leaves the site closed. Job logs and release records of a public repository are public, so
    # only the count leaves the Machine; the names are read on the site's own console.
    need(STAGE == record["stage"] == "production" and record["app"] == PROD and record["site"] == "closed",
         "Demonstration check out of place.")
    timing.guard()
    digest = digest or record["digest"]
    save("checking demonstration accounts")
    end = timing.limit(time.monotonic() + 60)
    ident, generation = warning.retry(lambda: warning.machine(PROD, digest, "check", end),
                                      end, "Checking demonstration accounts")
    try:
        data = Path(__file__).with_name("second_step_check.py").read_bytes()
        raw = console_read(["ssh", "console", "--app", PROD, "--machine", ident, "--pty=false", "-C",
                            "/usr/local/bin/python - " + PROD], "FLY_API_TOKEN", data, timing=timing)
    except Exception:
        raise SystemExit("Demonstration check could not be run on the new release.") from None
    timing.guard()
    try:
        answer = json.loads(raw)
    except (ValueError, TypeError):
        answer = None
    held = answer.get("held") if isinstance(answer, dict) else None
    cause = answer.get("cause") if isinstance(answer, dict) else None
    if isinstance(cause, str) and cause.isidentifier() and len(cause) <= 60:
        # The Machine could not inspect every account. That is never a pass, and it says why.
        raise SystemExit(f"The demonstration check could not inspect every account ({cause}). Do not open. "
                         "To read the cause, run on the production console: "
                         "python manage.py second_step_demonstration check")
    need(isinstance(answer, dict) and answer.get("app") is True and type(answer.get("passed")) is bool
         and type(held) is int and 0 <= held < 10**9 and (held > 0) is not answer["passed"],
         "Demonstration check returned no usable answer.")
    # The read may have used up the first deadline, so this look has its own.
    end = timing.limit(time.monotonic() + 20)
    need(warning.machine(PROD, digest, "check", end) == (ident, generation),
         "The website changed during the demonstration check.")
    if held:
        record["demonstration_accounts"] = held
        raise SystemExit(f"{held} production account(s) hold a public demonstration secret. Do not open. "
                         "To read their names, run on the production console: "
                         "python manage.py second_step_demonstration check")
    unrecorded = answer.get("unrecorded")
    if type(unrecorded) is int and 0 < unrecorded < 10**9:
        # Accounts with a demonstration username and no set-up record. A count, and not a refusal.
        record["demonstration_names_unrecorded"] = unrecorded
    record["demonstration_check"] = "passed"
    save("demonstration accounts checked")


def open_members_discussions(record, save):
    """The release is already live. A failure here never invokes the road back or closes the site."""
    key = "members_discussions"
    record[key] = {"status": "unconfirmed"}
    save("opening members’ discussions")
    try:
        need(record["site"] == "reopened" and record["health"] == "passed",
             "Members’ discussions belong after reopening.")
        app, digest = record["app"], record["digest"]
        end = time.monotonic() + 60
        generation = warning.machine(app, digest, "live", end)
        ident = generation[0]
        data = Path(__file__).with_name("members_discussions.py").read_bytes()
        # This call writes. Do not use console_read, which retries after a timeout.
        raw = cli(["ssh", "console", "--app", app, "--machine", ident, "--pty=false", "-C",
                   "/usr/local/bin/python - " + app], "FLY_API_TOKEN", data, timeout=READ_SECONDS)
        answer = json.loads(raw)
        need(isinstance(answer, dict) and answer.get("live") is True, "Live answer missing.")
        kept = {}
        for label in ("open", "dry_run"):
            part = answer.get(label)
            need(isinstance(part, dict) and type(part.get("ok")) is bool, "Discussion answer missing.")
            count = part.get("missing")
            need(count is None or (type(count) is int and 0 <= count < 10**9), "Discussion count invalid.")
            kept[label] = {"ok": part["ok"], "missing": count}
        need(warning.machine(app, digest, "live", time.monotonic() + 60) == generation,
             "Website changed during the discussion step.")
        passed = kept["open"]["ok"] and kept["dry_run"]["ok"] and kept["dry_run"]["missing"] == 0
        record[key] = {"status": "passed" if passed else "failed", **kept}
    except BaseException as error:
        # Never print an exception's text or the command output from a live database.
        record[key] = {"status": "unconfirmed", "cause": type(error).__name__}
    save("members’ discussions checked")


def configuration(path):
    try:
        return tomllib.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise SystemExit("Database configuration file is missing or invalid.") from None


def approved():
    if STAGE == "test":
        return db.target("test")
    need(STAGE == "production", "Database stage is unknown.")
    ident = ENV.get("MPG_CLUSTER_ID", "")
    need(isinstance(ident, str) and ident.strip(), "Database approval missing. Set MPG_CLUSTER_ID for production.")
    try:
        return db.target(STAGE, "production:" + ident)
    except ValueError:
        raise SystemExit("Database approval refused. Use 8 to 32 lower-case letters or digits for MPG_CLUSTER_ID.") from None


def bound(record):
    selected = approved()
    need(record.get("stage") == STAGE and record.get("database_target") == selected.binding,
         "Database approval differs from this run. Check the stage and cluster.")
    return selected


def reviewed(config, selected):
    need(config.get("primary_region") == "lhr", "Database region must be London.")
    need(isinstance(config.get("env"), dict), "Database configuration is missing its environment.")
    need(db.APPROVAL not in config["env"], "Database approval must come from the protected stage.")
    try:
        selected.check(config["env"])
    except ValueError as error:
        raise SystemExit(f"Database configuration refused. {error}") from None


def serving_target(machine, selected, *, legacy=False):
    env = machine.get("config", {}).get("env", {})
    # Only the already-serving pre-change Machine can lack this setting.
    if legacy and db.APPROVAL not in env and selected.stage == "production":
        env = {**env, db.APPROVAL: "production:" + LEGACY_PRODUCTION}
    try:
        actual = db.checked(env)
    except ValueError as error:
        raise SystemExit(f"Database on the website Machine refused. {error}") from None
    need(actual == selected and (legacy or db.APPROVAL in env)
         and env.get("INTEVIA_POSTGRES_USER") == "intevia_web",
         "Database on the website Machine differs from the approved target or login.")


def users(record, action, *args, until=float("inf"), cluster=None):
    # ``cluster`` only for the way back's opening, which also writes on the cluster that is left (direction 811).
    cluster = cluster or bound(record).cluster
    need(STAGE == "production" and cluster, "Database login action requires a production cluster.")
    return cli(["mpg", "users", action, cluster, *args], "MPG_USERS_TOKEN", timeout=allowance(until, 40))


def accounts(record, *, until=float("inf"), cluster=None):
    if not cluster and not bound(record).cluster:
        names = test_role(record, "list", until=until).decode().split()
        if "intevia_web" not in names:
            raise UnclearAnswer("Incomplete test login list.")  # The website's own login is always there.
        return set(names)
    rows = json.loads(users(record, "list", "--json", until=until, cluster=cluster))
    if isinstance(rows, dict):
        rows = rows.get("data", rows.get("users"))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise UnclearAnswer("Incomplete login list.")
    names = set()
    for row in rows:
        fields = {k.lower(): v for k, v in row.items()}
        name = fields.get("username") or fields.get("user_name") or fields.get("name")
        if not isinstance(name, str) or not name.strip():
            raise UnclearAnswer("Incomplete login list.")
        need(name not in names, "Ambiguous login list.")
        names.add(name)
    if not {"intevia_web", "fly-user"} <= names:
        raise UnclearAnswer("Incomplete login list.")  # Both are always there. A list without them is not the list.
    return names


def issue(record, save, timing):
    import secrets
    name = record["login"]
    still_none((lambda: leftover_logins(record), "Check leftover migration login."))
    record["creation_attempt"] = now().isoformat()
    save("creating disposable login")
    if not bound(record).cluster:
        password = secrets.token_urlsafe(48)
        test_role(record, "create", password.encode())
    else:
        timing.guard()
        users(record, "create", "-u", name, "-r", "schema_admin")
        timing.guard()
        result = json.loads(users(record, "rotate-password", "-u", name, "--yes", "--json"))
        password = result.get("password") or result.get("Password")
    need(isinstance(password, str) and password.strip(), "Migration login unconfirmed.")
    if name not in asked_again(lambda: accounts(record)):
        time.sleep(2)  # One list can be behind. Look once more.
        need(name in asked_again(lambda: accounts(record)), "Migration login unconfirmed.")
    record["created"] = now().isoformat()
    save("login confirmed")
    return password


# One call to Fly while closing down, from its first byte sent to its last byte read. The 15 seconds in api
# end a silence, and an answer that kept arriving a little at a time could outlast them.
CALL_SECONDS = 15


def ended(seconds, call):
    """Make one call and stop waiting for it when the whole of it has taken this long. The call is left
    behind on its own thread, which ends with the program; its answer, if one comes, is not used."""
    answer = queue.SimpleQueue()

    def work():
        try:
            answer.put((True, call()))
        except BaseException as error:
            answer.put((False, error))

    threading.Thread(target=work, daemon=True).start()
    try:
        done, value = answer.get(timeout=seconds)
    except queue.Empty:
        raise TimeoutError(f"Fly did not finish answering within {seconds} seconds.") from None
    if done:
        return value
    raise value


# Three rounds of two commands (40 seconds each, cli) and a pause of 3.
RETIRE_SECONDS = 249


def retire(record, save):
    name = record["login"]
    selected = bound(record)
    unseen, rounds, until = False, 0, time.monotonic() + RETIRE_SECONDS
    # Three rounds. One more look, if the third was the first not to show the login and a whole round still fits.
    while rounds < 3 or (rounds == 3 and unseen and time.monotonic() + RETIRE_SECONDS / 3 <= until):
        if time.monotonic() >= until:
            break
        rounds += 1
        try:
            if unseen:
                pass  # One list did not show it. Only look again, within the same rounds and their time.
            elif not selected.cluster:
                test_role(record, "delete", until=until)
            else:
                try:
                    users(record, "delete", "-u", name, "--yes", until=until)
                except subprocess.CalledProcessError as error:
                    # A lost create/delete response can leave an already absent role.
                    remember(record, save, "delete response", error, note=True)
            names = accounts(record, until=until)
            if time.monotonic() >= until:
                break
            if name in names:
                unseen = False
            elif unseen:
                record["absent"] = now().isoformat()
                save("migration login absent")
                return
            else:
                unseen = True
        except ReportedError:
            raise
        except (Exception, SystemExit) as error:
            unseen = False
            remember(record, save, "login cleanup attempt", error, note=True)
        time.sleep(max(0, min(3, until - time.monotonic())))
    save("URGENT - deletion not confirmed")
    raise SystemExit("URGENT. Verify and delete the release login before any further release.")


def machines():
    rows = api(MACHINES, "RELEASE_TOKEN")
    # No list is not an empty list, and a list with a broken row is not the list.
    if not isinstance(rows, list) or not all(
            isinstance(m, dict) and isinstance(m.get("state"), str)
            and (m["state"] == "destroyed" or (isinstance(m.get("id"), str) and isinstance(m.get("name"), str)))
            for m in rows):
        raise UnclearAnswer("Unconfirmed Fly response.")
    return [m for m in rows if m["state"] != "destroyed"]


def log_entries(raw):
    """Return decoded objects with nonblank string messages and a reading error, or None for the error.
    Accept multiline JSON. After a decoding failure try to resume at a brace or newline.
    If no usable entry was found, return a new ValueError even if an earlier decode failed."""
    # flyctl does not promise one entry on each line: an entry may run over several. So the log is read value by
    # value. Resume after a cut prefix at the next possible object, even on the same line.
    reader, at, entries, unread = json.JSONDecoder(), 0, [], None
    try:
        text = raw.decode()
    except UnicodeDecodeError as error:
        text, unread = raw.decode(errors="surrogateescape"), error
    while at < len(text):
        if text[at].isspace():
            at += 1
            continue
        try:
            entry, at = reader.raw_decode(text, at)
        except ValueError as error:
            unread = error
            # A cut prefix may share the next object's line.
            at = min((i for i in (text.find("{", at + 1), text.find("\n", at)) if i >= 0), default=len(text))
            continue
        if isinstance(entry, dict) and isinstance(entry.get("message"), str):
            if entry["message"].strip():  # An empty line in the log is whole, and it says nothing.
                entries.append(entry)
        else:
            unread = ValueError("Not a log entry.")
    if not entries:
        unread = ValueError("No readable log entry.")
    return entries, unread


# The one line that intevia/fly_migrate.py prints when the migrations end (COUNT there).
COUNTED = re.compile(r"INTEVIA migration count\. Seconds: (?P<seconds>[\d.]{1,9})\. "
                     r"Ran: (?P<ran>\d{1,6}) of (?P<total>\d{1,6}|not known)\. Worked: (?P<worked>[\d.]{1,9} s|not seen)\. "
                     r"Stolen: (?P<stolen>[\d.]{1,9} s|not seen)\. Throttled: (?P<throttled>[\d.]{1,9} s|not seen)\.", re.ASCII)
COUNT_SECONDS = 15


def counted(entries, record):
    for entry in entries:
        found = COUNTED.fullmatch(entry["message"].strip())
        if found:
            record["migration_run"] = found.groupdict()
        said = record_picture.heard(entry["message"])
        if said and said["when"] in ("before", "after"):
            record["record_" + said.pop("when")] = said


# After migrations that went well: read their count and times from the log, for COUNT_SECONDS at most and never
# past the deadline. It is for the record alone, so nothing here stops a release.
def read_count(ident, record, deadline, wanted="migration_run"):
    record[wanted] = "not read"
    # Leave room to enter cleanup; optional evidence must not spend the last seconds of forward.
    deadline = min(deadline - 2, time.monotonic() + COUNT_SECONDS)
    while record[wanted] == "not read" and (left := deadline - time.monotonic()) > 1:
        try:
            def look(left=left):
                result = {}
                raw = cli(["logs", "--app", RELEASE, "--machine", ident, "--no-tail", "--json"], "RELEASE_TOKEN",
                          timeout=left)
                counted(log_entries(raw)[0], result)
                return result
            record.update(within(deadline, look))
        except Exception:
            pass
        if record[wanted] == "not read":
            time.sleep(min(2, max(0, deadline - time.monotonic())))


def read_failure(ident, record, save):
    # Only the release wrapper's sanitised line can be retained. Never echo a raw log.
    for turn in range(5):
        try:
            entries, unread = log_entries(cli(["logs", "--app", RELEASE, "--machine", ident, "--no-tail", "--json"],
                                              "RELEASE_TOKEN"))
        except (OSError, subprocess.SubprocessError) as error:
            entries, unread = [], error
        counted(entries, record)
        for entry in entries:
            note = NOTE.fullmatch(entry["message"].strip())
            if note:
                record["migration_note"] = dict(stopped=migration_name(note[1]) or "none",
                                                done=migration_name(note[2]) or "none",
                                                error=note[3] if note[3] in ERRORS else "none")
                if note[4]:
                    record["migration_note"]["record"] = note[4]
        for entry in reversed(entries):
            message = entry.get("message", "")
            if (message.startswith(("Forward migration failed. ", "Release check failed. "))
                    and message not in ("Forward migration failed. Check the applied head.",
                                        "Release check failed. Check the release plan.")
                    and message.isprintable()):
                # The record can be downloaded by others. A line that is not in our own words stays in Fly's log.
                record["migration_cause"] = message if OWN.fullmatch(message) else (
                    message.split(". ")[0] + ". The reason is in the log of the release Machine at Fly.")
                save("release diagnostic captured")
                return
        if unread and turn == 4:
            raise unread  # Only a log that cannot be read at the last try is unreadable.
        time.sleep(3)
    # No wrapper line is expected when the runner had to stop the process.


# A migration's name, and the one line that intevia/fly_migrate.py prints for the evidence (NOTE there).
MIGRATION = r"\w{1,60}\.\w{1,120}"
NOTE = re.compile(rf"INTEVIA migration note\. Stopped: (none|{MIGRATION})\. Last done: (none|{MIGRATION})\. "
                  r"Error type: (none|[\w.]{1,120})\.(?: Record: (not whole|not read|differs)\.)?", re.ASCII)


def exit_details(machine):
    """Read from Fly's events how the release Machine ended. Gives back a pair: the one exit, or None, and the
    problem, or None.

    An exit is given only where exactly one is listed and it has a whole number as its code. Whether that code is
    a good one is for the caller to judge. The problem is "out of memory" if any exit says so, else "requested
    stop without an exit code", else "no exit event". The last also stands for more than one exit, and for one
    without its code."""
    exits = [event for event in machine.get("events") or []
             if isinstance(event, dict) and event.get("type") == "exit"]
    details = []
    for event in exits:
        request = event.get("request")
        info = request.get("exit_event") if isinstance(request, dict) else None
        if isinstance(info, dict):
            if info.get("oom_killed"):
                return None, "out of memory"
            details.append(info)
    if any(info.get("requested_stop") and type(info.get("exit_code")) is not int for info in details):
        return None, "requested stop without an exit code"
    if len(exits) != 1 or len(details) != 1 or type(details[0].get("exit_code")) is not int:
        return None, "no exit event"
    return details[0], None


# All of stopping an interrupted receiver: a first look, made again while it tells nothing, one stop request, and
# then ten looks at most, two seconds apart. A look that tells nothing is one of the ten.
STOP_SECONDS = 60


def within(deadline, call, limit=CALL_SECONDS):
    """Make one call to Fly that ends within the time that is left: the smaller of its own limit and what
    remains before the deadline. With nothing left, no call is made."""
    deadline = min(deadline, time.monotonic() + limit)
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("No time is left for this call to Fly.")
    value = ended(left, call)
    if time.monotonic() >= deadline:
        raise TimeoutError("Fly answered too late.")
    return value


# What a call to Fly raises when no usable answer came: silence, a dropped connection, a refusal (HTTPError is
# an OSError), an answer cut short, one that is not JSON, or one that settles nothing.
NO_ANSWER = (OSError, HTTPException, ValueError, UnclearAnswer)


# One table for what a call to Fly told, by what was asked. A call that raises nothing is a clear yes. A status
# listed here, a 5xx or a missing answer is inconclusive. Retry decisions belong to the caller. In particular,
# an unanswered start is never repeated (ACC1). A creation is never asked twice: there "not clear"
# means "not sure", and only a 4xx that is not listed is a clear no.
NOT_CLEAR = {"look": (408, 429), "create": (408,), "start": (404, 408, 409, 412, 429),
             "remove": (404, 408, 409, 412, 429)}


def clear_no(asked, error):
    """Whether this error is Fly's clear refusal of what was asked. A missing answer, a 5xx and the statuses in
    NOT_CLEAR are not. For a creation, nor is any status under 400."""
    if not isinstance(error, HTTPError) or error.code in NOT_CLEAR[asked] or error.code >= 500:
        return False
    return asked != "create" or error.code >= 400


def heard(deadline, call, asked="look", statuses=None):
    """Make one call to Fly. None is a call that told nothing: Fly was silent, the connection dropped, the answer
    was cut short or unreadable, or its status settles nothing (NOT_CLEAR). A clear refusal is raised."""
    try:
        return within(deadline, call)
    except NO_ANSWER as error:
        if clear_no(asked, error):
            if statuses is not None:
                raise SystemExit(f"{UNREMOVED} Fly refused with HTTP {error.code}. Inspect the release app.") from None
            raise
        if statuses is not None and isinstance(error, HTTPError):
            statuses.append(error.code)  # The number alone: never a body or a header.
        return None


def confirmed_machine(machine, ident, digest, reason):
    """Refuse a conflicting nonempty Machine ID or image digest with reason, even on an incomplete reply.
    Otherwise return true only for a dict with an ID, digest and nonempty state. The caller judges the state."""
    if not isinstance(machine, dict):
        return False
    image = machine.get("image_ref")
    seen = image.get("digest") if isinstance(image, dict) else None
    need((not machine.get("id") or machine["id"] == ident) and (not seen or seen == digest), reason)
    return bool(machine.get("id") and seen and machine.get("state"))


def stopped_exit(ident, record, save):
    """Stop an interrupted receiver before taking its final diagnostic. Every call ends within STOP_SECONDS
    of the start: a slow answer from Fly cannot make this last longer (direction 173)."""
    url = MACHINES + "/" + ident
    deadline = time.monotonic() + STOP_SECONDS

    def inspect():
        machine = within(deadline, lambda: api(url, "RELEASE_TOKEN"))
        if not confirmed_machine(machine, ident, record["digest"], "Release Machine changed during cleanup."):
            raise UnclearAnswer("Unconfirmed Fly response.")
        return machine

    while True:
        try:
            machine = inspect()
            break
        except NO_ANSWER as error:
            # One dropped look must not keep the stop order from being sent.
            if clear_no("look", error) or time.monotonic() >= deadline:
                raise
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    if machine["state"] not in ("stopped", "stopping"):
        record["stop_attempt"] = now().isoformat()
        save("stopping interrupted release Machine")
        try:
            within(deadline, lambda: api(url + "/stop", "RELEASE_TOKEN", "POST", {}, (200, 202, 204)))
            record["stop_acknowledged"] = True
        except (Exception, UnclearAnswer) as error:
            # An exit can race the stop request. Require independent confirmation.
            remember(record, save, "stop request", error, note=True)
    for _ in range(10):
        if machine["state"] == "stopped" or time.monotonic() >= deadline:
            break
        time.sleep(min(2, max(0, deadline - time.monotonic())))
        try:
            machine = inspect()
        except NO_ANSWER as error:
            # One dropped look does not end the wait. The ten looks or the time do, and the line after the loop says so.
            if clear_no("look", error):
                raise
    need(machine["state"] == "stopped", "URGENT. Release Machine stop unconfirmed.")
    record["stopped_at"] = now().isoformat()
    info, reason = exit_details(machine)
    if reason == "out of memory" or record.get("exit_problem") == "out of memory":
        return False, "out of memory"
    if info is not None:
        record["observed_exit"] = info["exit_code"]  # Also where it came too late to prove the end: a person reads it.
    if record.get("exit_problem") or (reason and not record.get("stop_acknowledged")):
        return False, "no exit event"
    if info is None:
        return True, None  # acknowledged stop, no unique event
    # Missing and explicit false are identical. A stop request can race an exit.
    return bool(record.get("stop_attempt")) and info.get("requested_stop") is True, None


def hold(record, save, reason):
    record["machine_hold"] = reason
    record["migration_cause"] = reason
    save("URGENT - restricted Machine inspection")
    raise SystemExit(f"URGENT. {reason}. Inspect the release Machine before removal.")


# After a migration that went well this is all of removing the release Machine: every look, every request and
# every pause between. An approved window gives closing down 450 seconds (CLEANUP in ops/fly/windows.py): these
# 200, and 249 to retire the login.
# After a migration that failed it is not the whole. The first look may take these 200 seconds. The diagnosis then
# has its own limits: 60 to stop the Machine (STOP_SECONDS) and 215 to read its log (read_failure). The removal then
# has these 200 again, and the login its 249: up to 924 in all, excluding process overhead. No window holds that path
# (ops/fly/windows.py).
REMOVE_SECONDS = 200
# The release Machine: a CPU of its own where the database changes, and a shared one where it is only looked at.
OWN_CPU = {"cpu_kind": "performance", "cpus": 1, "memory_mb": 2048}
SHARED_CPU = {"cpu_kind": "shared", "cpus": 1, "memory_mb": 1024}
# US dollars a second in London while it runs, from https://docs.fly.io/about/pricing, read on 30 December 2026.
PRICES = {("performance", 1, 2048): 0.00001445, ("shared", 1, 1024): 0.00000293}


# What the release Machine cost at most: from the moment it was asked for to the moment Fly's list was seen
# without it. It ran for less than that.
def machine_cost(record):
    machine = record.get("release_machine")
    if not isinstance(machine, dict) or "asked" not in machine:
        return
    # Removal is already proved. Optional accounting must not fail the release or understate the maximum.
    try:
        lived = (datetime.fromisoformat(record["machine_removed"]) - datetime.fromisoformat(machine["asked"])).total_seconds()
        if lived < 0:
            lived = None
    except (ValueError, TypeError):
        lived = None
    size = (machine.get("cpu_kind"), machine.get("cpus"), machine.get("memory_mb"))
    price = PRICES.get(size) if type(size[0]) is str and all(type(n) is int for n in size[1:]) else None
    duration = "not known" if lived is None else math.ceil(lived)
    machine.update(gone=record["machine_removed"], lived_seconds=duration,
                   dollars_at_most="not known" if price is None or lived is None else math.ceil(lived * price * 10000) / 10000)
    cpu = size[0] if size[0] in ("performance", "shared") else "not known"
    memory = size[2] if type(size[2]) is int and size[2] > 0 else "not known"
    print(f"Release Machine: {cpu}, {memory} MB. Lived {duration} seconds. "
          f"Cost at most, in US dollars: {machine['dollars_at_most']}. Fly's list no longer shows it.", flush=True)


UNREMOVED = "Release Machine removal unconfirmed."


def unremoved(record, statuses):
    """Raise SystemExit for unconfirmed removal. If the caller collected HTTP statuses during removal
    or inspection, store the last one and include it in the message."""
    if not statuses:
        raise SystemExit(UNREMOVED)
    record["removal_last_status"] = statuses[-1]
    raise SystemExit(f"{UNREMOVED} Fly last refused with HTTP {statuses[-1]}.")


def listed(record, until, statuses):
    """The Machines in the release app, looked for again until Fly gives a clear answer or the time is spent."""
    while True:
        rows = heard(until, machines, "look", statuses)
        if rows is not None:
            return rows
        if time.monotonic() >= until:
            unremoved(record, statuses)
        time.sleep(min(2, max(0, until - time.monotonic())))


def ask_removal(ident, until, statuses):
    """Ask Fly to remove this one Machine. False is an answer that settles nothing: only a look can say more.
    "Not now" (409, 412) is asked again. "No such Machine" (404) is believed only when the release app is seen
    empty. A clear refusal ends the removal (NOT_CLEAR)."""
    def ask():
        api(MACHINES + "/" + ident + "?force=true", "RELEASE_TOKEN", "DELETE", statuses=(200, 202, 204))
        return True

    return bool(heard(until, ask, "remove", statuses))


def removal_begins(record, save, row, until, statuses):
    """Check the Machine ID and preserve an existing hold. After a send without a proved zero exit,
    require a confirmed stop. A stop error can propagate before any hold is recorded.
    Hold on a reported exit problem, unreadable log or missing diagnosis of an independent exit.
    A stop attributed to this runner can lack a failure line. After diagnosis reset the removal deadline.
    Return the ID, whether the removal request was accepted and the deadline. Absence is checked later."""
    ident = row["id"]
    need(re.fullmatch("[a-f0-9]+", ident) and record.get("machine_id", ident) == ident,
         "Release Machine identity changed.")
    if record.get("machine_hold"):
        # A recovery pass must not delete a held Machine or duplicate its fatal.
        if record.setdefault("errors", []) and any(
                item.startswith("Machine cleanup: URGENT.") for item in record["errors"]):
            report(record)
        hold(record, save, record["machine_hold"])
    if record.get("sent") and record.get("migration_exit") != 0:
        requested, problem = stopped_exit(ident, record, save)
        if problem:
            hold(record, save, problem)
        try:
            read_failure(ident, record, save)
        except Exception as error:
            remember(record, save, "release log", error, note=True)
            hold(record, save, "log unreadable")
        if not record.get("migration_cause"):
            if not requested:
                hold(record, save, "missing diagnostic after independent exit")
            record["migration_cause"] = "no failure line: timeout or interruption"
            save("no failure line: timeout or interruption")
        until = time.monotonic() + REMOVE_SECONDS  # The diagnosis had limits of its own.
    return ident, ask_removal(ident, until, statuses), until


def remove(record, save):
    """Remove this release's Machine, and say so only when the release app is seen empty twice in a row."""
    name = record["machine_name"]
    until = time.monotonic() + REMOVE_SECONDS
    statuses = []
    matches = [m for m in listed(record, until, statuses) if m["name"] == name]
    need(len(matches) <= 1, "Ambiguous release Machine.")
    # An empty list cannot settle a create request that may still be in flight.
    need(matches or not record.get("creation_unconfirmed"),
         f"URGENT. Creation unconfirmed. Check for {name} before any further release.")
    ident, accepted, empty = None, False, 0
    if matches:
        ident, accepted, until = removal_begins(record, save, matches[0], until, statuses)
    while time.monotonic() < until:
        rows = heard(until, machines, "look", statuses)
        if rows is None:
            empty = 0
        elif not rows:
            # One empty list can be wrong. Two in a row, with the pause between them, are believed.
            empty += 1
            if empty == 2:
                record["machine_removed"] = now().isoformat()
                machine_cost(record)
                save("release app empty")
                return
        else:
            empty = 0
            need(all(m["name"] == name for m in rows), "Another release Machine is there. Inspect it.")
            if ident is None:  # It shows only now.
                need(len(rows) == 1, "Ambiguous release Machine.")
                ident, accepted, until = removal_begins(record, save, rows[0], until, statuses)
            else:
                need([m["id"] for m in rows] == [ident], "Release Machine identity changed.")
                if not accepted and rows[0]["state"] != "destroying":
                    # Nothing was settled, and this same Machine is still there. Ask for it again.
                    accepted = ask_removal(ident, until, statuses)
        time.sleep(min(2, max(0, until - time.monotonic())))
    unremoved(record, statuses)


CLOSED = "The site is closed. Check Fly. Keep the site closed and contact the Human Governor."
UNKNOWN = "Closure was requested. Site status is unconfirmed. Check both addresses now."
LIVE = "The site was verified live. Report the incident to the Human Governor."
UNCLEARED = "Closure was not attempted. Check that the warning has cleared."


def return_block(record):
    if record.get("live_requested"):
        return "live"
    if record.get("interrupted") or any("interrupted" in e for e in record["errors"]):
        return "interrupted"
    if record.get("site") != "closed" or not (record.get("closed") or record.get("closed_confirmed_again")):
        return "closure"
    if record.get("second_judge") == "differs":
        return "judge"
    if record.get("record_failed") or record.get("returning"):
        return "record"
    if record.get("overrun") or record.get("overrun_or_clock_incident"):
        return "window"
    if record.get("creation_attempt") and not record.get("absent"):
        return "cleanup"
    if record.get("sent") or record.get("machine_name") or record.get("creation_unconfirmed"):
        if not (record.get("machine_removed") or record.get("stopped_at")) or not record.get("absent"):
            return "cleanup"
    history = record.get("history_result")
    if history != "same":
        return {"different": "history", "late": "late", "writers": "writers",
                "cleanup unconfirmed": "cleanup"}.get(history, "unreadable")
    prior, after = record["predecessor"], record.get("database_after")
    if not isinstance(after, dict) or not re.fullmatch(DIGEST, prior.get("digest") or ""):
        return "record"
    if (prior.get("target") != record["database_target"] or not prior.get("names")
            or prior.get("ordered_sha256") != ordered_digest(prior["names"])
            or any(prior.get(key) != after.get(key) for key in ("target", "names", "count", "sha256", "ordered_sha256"))):
        return "history"
    if not all(re.fullmatch("[a-f0-9]{64}", note.get("schema_sha256") or "") for note in (prior, after)):
        return "schema unknown"
    if prior["schema_sha256"] != after["schema_sha256"]:
        return "schema"
    plan = atomic_plan(record.get("atomicity"), record["digest"], prior["names"])
    if plan != "atomic":
        return plan
    return None


def return_older(record, save, config, operator, error):
    if record.get("stopped_on_purpose"):
        # It goes back to its backup and to nothing else: no older version is put anywhere, and no reason for a return is
        # written, because the page names part B only where the record holds none (direction 811).
        return
    if isinstance(error, (KeyboardInterrupt, GeneratorExit, InterruptedError)) or _interrupted:
        record["interrupted"] = True
    reason = return_block(record)
    if reason:
        record["return_reason"] = reason
        return
    prior = record["predecessor"]
    old = prior["digest"]
    record.update(returning=old, database_unchanged=True, return_reason="check")
    try:
        save("checking the older version")
        need(not record.get("record_failed"), "Return record unavailable.")
        head = deploy(record, save, config, old, "check", operator)
        need(head == prior["schema_head"], "The older version reported a different schema.")
        if record["stage"] == "production":
            demonstration_check(record, save, operator.timing, digest=old)
        record["return_reason"] = "cleanup"
        still_none((lambda: outstanding_machine(record, time.monotonic() + CALL_SECONDS),
                    "A release Machine may still be working."),
                   (lambda: leftover_logins(record), "A migration login remains."))
        record["return_reason"] = "record"
        need(not record.get("record_failed"), "Return record unavailable.")
        record["return_reason"] = "check"
        head = deploy(record, save, config, old, "live", operator)
        need(head == prior["schema_head"], "The older version reported a different schema.")
        if operator is not None:
            warning.save(operator.owner, operator.boot, "done")
            operator.timing.enter(None)
        record.update(return_reason="opened", older_open=True)
        save("older version verified live")
        if record.get("record_failed"):
            record["return_reason"] = "final"
    except BaseException as failure:
        if record["site"] == "reopened":
            record["return_reason"] = "final"
        elif record.get("live_requested"):
            record["return_reason"] = "opening"
        elif isinstance(failure, KeyboardInterrupt) or (isinstance(failure, SystemExit) and "interrupted" in str(failure)):
            record["return_reason"] = "interrupted"
        elif record.get("overrun"):
            record["return_reason"] = "window"
        remember(record, save, "older version", failure)
        incident(record, save)


def status_message(record):
    errors = record["errors"]
    cause = errors[0]
    state = record.get("site", "before")
    if not record.get("cleanup_verified") and any(
            e.startswith(("Machine cleanup:", "login cleanup:")) for e in errors[1:]):
        cause += " Cleanup is not confirmed. Inspect the release Machine and login before another release."
    if cause.startswith("release: "):
        cause = cause[len("release: "):]
    if record.get("repair_requested") and state in ("before", "unconfirmed"):
        return cause.replace(windows.SAFE, ""), "Repair not proved. Check both addresses before any further action."
    if record.get("return_reason"):
        return cause.replace(windows.SAFE, "").replace(" Site closure not attempted.", ""), return_words(record)
    if state == "before":
        if record.get("clearance") == "unconfirmed":
            if windows.SAFE in cause:
                cause = cause.replace(windows.SAFE, " " + UNCLEARED)
            else:
                cause += " " + UNCLEARED
        state_text = "Before closure"
    else:
        cause = cause.replace(windows.SAFE, "").replace(" Site closure not attempted.", "")
        ending = {"closed": CLOSED, "reopened": LIVE}.get(state, UNKNOWN)
        cause = cause.rstrip(".") + ". " + ending
        state_text = state
    return cause, f"{state_text} / {len(errors) - 1} additional errors. See release.json."


def confirm_wait(record, timing):
    """One diagnostic read after withdrawal. It cannot reopen the admission decision."""
    ids = record.pop("_pending", None)
    if not ids or not timing or not record["errors"] or record.get("clearance") != "confirmed":
        return
    slot = timing.slot
    cutoff = slot["cutoff"]
    cause = record["errors"][0]
    if (not cause.startswith("release: " + windows.PREFIX)
            or not ("start allowance has ended" in cause or "not enough room" in cause
                    or "inside a backup window" in cause)):
        return
    try:
        if timing.now() < cutoff or stamp(record["busy_observed"]).timestamp() >= cutoff:
            return
        sent = time.monotonic()
        url = API + "/postgres/" + bound(record).cluster + "/backups"
        pair, = warning.bounded(["cutoff evidence"], lambda _: api(url, "MPG_BACKUP_TOKEN", dated=True),
                                sent + 10)
        page, observed = pair
        timing.dated(observed, sent)
        rows = page["data"]
        if (observed.timestamp() < cutoff or set(page) != {"data"} or type(rows) is not list
                or len({row["id"] for row in rows}) != len(rows)):
            return
        if any(row["id"] in ids and row["status"] == "pending" and row["type"] in BACKUP_TYPES
               for row in rows):
            record["busy_through_cutoff"] = True
            record["busy_confirmed"] = observed.isoformat()
            record["errors"][0] = "release: " + windows.refusal("busy", cutoff, slot["target"],
                                                                slot["end"], cutoff)
    except (Exception, SystemExit):
        record["notes"].append("Busy through cutoff unproved. Timing refusal retained.")


def clear_before(record, key):
    if record.get("site") != "before" or not warning.receipt().exists():
        return
    try:
        ENV["WARNING_SIGNING_KEY"] = key
        warning.cleanup()
        record["clearance"] = "confirmed"
        print("Warning intent recorded. Absence confirmed before closure.", flush=True)
    except BaseException as error:
        record["clearance"] = "unconfirmed"
        record["errors"].append("warning clearance: " + type(error).__name__)
    finally:
        ENV.pop("WARNING_SIGNING_KEY", None)


def incident(record, save):
    # No traffic mutation is authorised by this runner on an uncertain transition.
    if record.get("site") in ("closing", "checking", "opening"):
        record["containment_required"] = True
        if not record.get("rehearsal"):
            print("::error::Invoke authorised incident containment for both addresses immediately.",
                  flush=True)
        save(record["phase"])
        if "FLY_API_TOKEN" not in ENV:
            return
        # Re-observe independently. Never issue a second deploy or infer closure from a receipt.
        try:
            end = time.monotonic() + 10
            item, = warning.inventory(record["app"], end)
            digest = item["image_ref"]["digest"]
            need(digest in (record["digest"], record.get("previous_digest"), record.get("returning")), "Unrecognised image.")
            mode = "closed"
            if record["site"] == "checking" and item.get("config", {}).get("env", {}).get("INTEVIA_MODE") == "check":
                mode = "check"
            generation = warning.machine(record["app"], digest, mode, end)
            warning.ready(record["stage"], mode, HEAD, end)
            warning.pages(record["stage"], end)
            need(warning.machine(record["app"], digest, mode, end) == generation, "Generation changed.")
        except (Exception, SystemExit):
            record["notes"].append("Independent closure inspection inconclusive.")
        else:
            record["site"] = "closed"
            record["closed_confirmed_again"] = now().isoformat()
        save(record["phase"])


class ReportedError(SystemExit):
    """The fatal causes are already in the release record."""


def remember(record, save, operation, error, *, note=False):
    if isinstance(error, ReportedError):
        return
    # Only fixed local SystemExit wording or a class name. No exception payloads.
    detail = str(error) if isinstance(error, SystemExit) else type(error).__name__
    if not isinstance(error, SystemExit) and not note:
        detail = record["phase"] + " failed (" + detail + ")."
    record.setdefault("notes" if note else "errors", []).append(operation + ": " + detail)
    save(record["phase"])


def report(record):
    cause, detail = status_message(record)
    if not record.get("return_reason") and (record.get("phase") in ("checking addresses", "recording predecessor")
                                            or cause.startswith("Database ")):
        raise ReportedError(cause) from None
    raise ReportedError(cause + "\n" + detail) from None


_cleanup_errors = None
_interrupt_index = None
_interrupted = False


def cleanup(record, save):
    # During cleanup, the signal handler only remembers where the interruption
    # belongs. Finish both actions before reporting it, even if retries succeed.
    global _cleanup_errors, _interrupt_index
    _cleanup_errors = record.setdefault("errors", [])
    try:
        cleanup_actions(record, save)
    except ReportedError:
        raise
    except BaseException as error:
        remember(record, save, "cleanup", error)
        report(record)
    finally:
        _cleanup_errors = None
        if _interrupt_index is not None:
            record.setdefault("errors", []).insert(
                _interrupt_index, "cleanup: Release interrupted. Verify cleanup.")
            _interrupt_index = None
            save(record["phase"])
            report(record)


def cleanup_actions(record, save):
    failed = False
    for label, action, started, done in (
        ("Machine cleanup", remove, "machine_name", "machine_removed"),
        ("login cleanup", retire, "creation_attempt", "absent"),
    ):
        if record.get(started) and not record.get(done):
            try:
                action(record, save)
            except BaseException as error:
                failed = True
                failed_here(record)
                remember(record, save, label, error)
    if failed:
        report(record)
    record.pop("creation_unconfirmed", None)  # The Machine was seen and is gone: nothing is left unsure.
    record["cleanup_verified"] = now().isoformat()
    record["cleanup_result"] = "release cleanup verified"
    save("release cleanup verified")
    if record.get("record_failed"):
        report(record)


# All of starting the release Machine: every start request, every look at its state and every pause between.
START_SECONDS = 90


def phase_end(timing, seconds):
    """When a wait must end, on the runner's steady clock: this many seconds from now, and on Production no
    later than the end of the phase under way. Test has no closure clock and keeps the seconds alone."""
    normal = time.monotonic() + seconds
    return timing.limit(normal) if timing else normal


def create_receiver(record, name, config, until):
    """Mark creation unconfirmed and request at most one Machine within the time left.
    Return the response for migrate to validate. A clear refusal clears the marker and propagates.
    An inconclusive request leaves the name for cleanup and stops the release.
    On success migrate checks the reply before recording the ID and clearing the marker."""
    record["creation_unconfirmed"] = name
    try:
        return within(until, lambda: api(MACHINES, "RELEASE_TOKEN", "POST",
                                         dict(name=name, region="lhr", config=config, skip_launch=True),
                                         (200, 201)))
    except NO_ANSWER as error:
        if clear_no("create", error):
            del record["creation_unconfirmed"]
            raise
        raise SystemExit("Fly did not confirm creation of the release Machine. One may exist under "
                         f"the name {name}. Check its removal before any further release.") from None


# Fly's Machine states and lifecycle. With skip_launch a new Machine can settle at stopped.
PREPARING = ("creating", "updating", "replacing")
STARTABLE = ("created", "stopped")
RUNNING = ("starting", "started")
START_STATES = PREPARING + STARTABLE + RUNNING + (
    "stopping", "restarting", "suspending", "suspended", "archived", "destroying",
    "destroyed", "failed", "launch_failed", "replaced", "migrated")


# Both readers allow the original receipt plus one bounded list on either side.
BASE_BYTES = 16384
RECORD_BYTES = BASE_BYTES + 2 * LIST_BYTES
# The most of a start's states, or of its refusals, that the record lists.
KEPT = 20


def receipt_text(record):
    """Give back the record as one line of JSON, under RECORD_BYTES, the most that is read back. Where it is too
    long, it leaves out in turn: middle entries of the three long lists, then what only the page uses, then all
    but the start of the migration's cause. What the way back needs is not left out. If it is still too long,
    OSError."""
    # Count the bytes actually written, including JSON escapes and the newline. Never lose recovery fields.
    evidence = {k: v for k, v in record.items() if k != "_pending"}
    # The extra space belongs only to the names. Keep the original trimming
    # rules for every other field, including receipts from earlier releases.
    limit = BASE_BYTES
    for key in ("predecessor", "database_after"):
        note = evidence.get(key)
        if isinstance(note, dict) and isinstance(note.get("names"), list):
            limit += min(LIST_BYTES, len(json.dumps(note["names"], separators=(",", ":"))))

    def encoded():
        return json.dumps(evidence, separators=(",", ":")) + "\n"

    text = encoded()
    for key in ("snapshot_listings", "notes", "phase_times"):
        rows = evidence.get(key, [])
        while len(text) >= limit and len(rows) > 2:
            # Promotion also reads the verified-live transition.
            index = next((i for i in range(1, len(rows) - 1)
                          if key != "phase_times" or rows[i]["phase"] != "verified live"), None)
            if index is None:
                break
            rows = evidence[key] = rows[:index] + rows[index + 1:]
            evidence[key + "_left_out"] = evidence.get(key + "_left_out", 0) + 1
            text = encoded()
    # The page must never crowd the recovery receipt out of its byte budget.
    for key in ("migration_note", "failed_time", "failed_at"):
        if len(text) >= limit and key in evidence:
            del evidence[key]
            text = encoded()
    # The reason that the migration failed is kept nowhere else, so it is shortened last.
    if len(text) >= limit and len(evidence.get("migration_cause", "")) > 160:
        evidence["migration_cause"] = evidence["migration_cause"][:160] + " [shortened]"
        text = encoded()
    if len(text) >= limit:
        raise OSError("Release evidence exceeds the read limit.")
    return text


def keep(record, key, item):
    """Add one entry to a list in the record, and hold the list to KEPT entries. A repeat of the entry before it is
    left out first, so that each change stays; with no repeat, the middle one is. The first and the last always
    stay. How many were left out is counted beside the list, under the same name with "_left_out"."""
    entries = record.setdefault(key, [])
    entries.append(item)
    if len(entries) > KEPT:
        repeat = next((i for i in range(1, len(entries) - 1) if entries[i] == entries[i - 1]), len(entries) // 2)
        del entries[repeat]
        record[key + "_left_out"] = record.get(key + "_left_out", 0) + 1


def start_state(record, machine):
    # Keep only documented state names, never a provider's free text.
    state = machine.get("state")
    state = state if state in START_STATES else "unknown"
    keep(record, "start_states", state)
    return state


# All that Fly lists for a Machine that was made and never started. It comes to rest through "update, stopped".
NEVER_STARTED = (("launch", "pending"), ("launch", "created"), ("update", "stopped"))


def read_start(url, ident, record, save, until, state, created, *, may_start=False):
    confirming = record.get("start_404_pending", False)
    try:
        machine = within(until, lambda: api(url, "RELEASE_TOKEN"), CALL_SECONDS)
    except NO_ANSWER as error:
        if isinstance(error, HTTPError) and error.code == 404:
            keep(record, "start_look_refusals", 404)
            record["start_last_status"] = 404
            record["start_404_pending"] = True
            save("starting isolated receiver")
            if not confirming:  # One further look after a missing read, never another create.
                return None
        if clear_no("look", error):
            raise SystemExit(f"Release receiver unavailable (HTTP {error.code}, last state {state}).") from None
        if isinstance(error, HTTPError):
            record["start_last_status"] = error.code
        return None
    if confirming:
        need(isinstance(machine, dict) and machine.get("id") == ident and machine.get("state") and created
             and all(created.get(k) and created[k] == machine.get(k) for k in ("id", "name", "region"))
             and (not created.get("instance_id") or created["instance_id"] == machine.get("instance_id"))
             and isinstance(machine.get("image_ref"), dict)
             and machine["image_ref"].get("digest") == created["image_ref"]["digest"],
             "Release Machine identity unconfirmed after HTTP 404.")
    if not isinstance(machine, dict):
        return None
    need(not machine.get("id") or machine["id"] == ident, f"Release Machine changed (last state {state}).")
    if not machine.get("id") or not machine.get("state"):
        check_accepted_start(machine, state)
        return None
    observed = start_state(record, machine)
    if confirming and observed not in PREPARING:
        del record["start_404_pending"]
    save("starting isolated receiver")
    if confirming and may_start and observed not in RUNNING:
        check_accepted_start(machine, observed)
        # A start event can outlive a stale stopped reading.
        events = machine.get("events")
        need(isinstance(events, list) and all(
            isinstance(event, dict) and (event.get("type"), event.get("status")) in NEVER_STARTED for event in events),
            "Prior start cannot be excluded after HTTP 404. No second start.")
    return machine


def check_accepted_start(machine, state):
    # Both the accepted reply and later reads can still show the pre-start state.
    # This receiver is new and single-use. Any exit before handover ends this attempt.
    need(not any(isinstance(event, dict) and event.get("type") == "exit"
                 for event in machine.get("events") or []),
         f"Release receiver exited before login (last state {state}).")
    need(state in STARTABLE + PREPARING + RUNNING,
         f"Release receiver unavailable (last state {state}).")


def too_late(record, state):
    """Return a SystemExit for a receiver that did not start in time. Include the last state and,
    if recorded, the last HTTP status from a start request or a subsequent look."""
    code = record.get("start_last_status")
    said = f", Fly last refused with HTTP {code}" if code else ""
    return SystemExit(f"Release receiver did not start in time (last state {state}{said}).")


# The refusals of a start after which it may be asked again, once a fresh look shows the Machine at rest with no exit
# listed: Fly itself said "not now". Any other status that is no clear refusal may come from a server in front of Fly
# that got no answer (502, 504, 520 to 524), or says that Fly gave up (408). To a start all of them are silence (ACC1).
# HTTP 500 does not establish that the start had no effect.
# A 404 additionally requires confirmation against the original create reply.
NOT_NOW = (404, 409, 412, 429, 503)


def start_receiver(url, ident, record, save, until, state="created", *, created=None):
    """Retry an explicit temporary refusal only after inspecting this single-use Machine. Silence ends the run."""
    while time.monotonic() < until:
        if state in RUNNING:
            return
        if state in STARTABLE:
            try:
                reply = within(until, lambda: api(url + "/start", "RELEASE_TOKEN", "POST", {}, (200, 202)),
                               CALL_SECONDS)
            except NO_ANSWER as error:
                if isinstance(error, HTTPError):
                    if error.code == 404:
                        record["start_404_pending"] = True
                    keep(record, "start_refusals", error.code)
                    record["start_last_status"] = error.code
                    save("starting isolated receiver")
                    need(not clear_no("start", error),
                         f"Release receiver refused to start (HTTP {error.code}, last state {state}).")
                    if error.code not in NOT_NOW:
                        raise SystemExit(f"Start unconfirmed (HTTP {error.code}). No second start. Check cleanup.") from None
                else:
                    keep(record, "start_refusals", "no answer in time")
                    save("starting isolated receiver")
                    raise SystemExit("Start unconfirmed. No second start. Check cleanup.") from None
            else:
                if isinstance(reply, dict):
                    if "state" in reply:
                        state = start_state(record, reply)
                        save("starting isolated receiver")
                    check_accepted_start(reply, state)
                return
        else:
            need(state in PREPARING, f"Release receiver not started again (last state {state}).")

        # Read errors are not POST refusals. Never resend on the strength of an old observation.
        while time.monotonic() < until:
            time.sleep(min(3, max(0, until - time.monotonic())))
            machine = read_start(url, ident, record, save, until, state, created, may_start=True)
            if machine:
                state = record["start_states"][-1]
                check_accepted_start(machine, state)
                break
    raise too_late(record, state)


# How long a release Machine may read "stopped" before its exit is listed, whether Fly answers in the meantime or not.
# Fly shows the state first. A good migration whose end is not proved costs a return to the backup (ACN2), so the wait is
# long; and it must not hold the site shut for the whole migration limit. Six slow looks fit, each of 15 seconds with its
# pause of 3.
EXIT_SECONDS = 120


def watch_receiver(url, deadline):
    """One look at the release Machine after the login. None is a look that told nothing (heard). The migration
    may be running well, so such a look is made again until the deadline and never ends the release."""
    machine = heard(deadline, lambda: api(url, "RELEASE_TOKEN"))
    return machine if isinstance(machine, dict) else None


def exit_awaited(machine, problem):
    """Return true for "no exit event" with fewer than two exit events. The caller asks when a
    matching Machine has an exit problem, including while it is still running. Two exits are never awaited."""
    exits = [event for event in machine.get("events") or []
             if isinstance(event, dict) and event.get("type") == "exit"]
    return problem == "no exit event" and len(exits) < 2


def observed_size(machine, reply):
    guest = (reply.get("config") or {}).get("guest")
    if isinstance(guest, dict):  # As Fly made it, which is what Fly bills.
        for key in OWN_CPU:
            value = guest.get(key)
            if (key == "cpu_kind" and value in ("performance", "shared") or
                    key != "cpu_kind" and type(value) is int and value > 0):
                machine[key] = value
    need(all(machine[key] in ("not known", expected) for key, expected in machine["requested"].items()),
         "Fly reported a different Machine size.")


# The trial Machine sleeps this long, then ends and destroys itself (auto_destroy). It is longer than a start may take.
TRIAL_SECONDS = 2 * START_SECONDS


# Before anything closes: have Fly make and start one Machine like the release Machine, and see it gone again.
# It has the same size, place and image, and no login, no secret, no setting and no work.
def try_machine(record, save):
    name = "trial-" + record["run"]
    untouched = ("The repair has not started. Keep the site closed." if "repair" in record else
                 "The site was not closed, and nothing was changed.")
    trial = record["trial_machine"] = dict(machine_name=name, creation_unconfirmed=name, release_machine=dict(
        requested=dict(OWN_CPU), asked=now().isoformat(), **dict.fromkeys(OWN_CPU, "not known")))

    def again(_):
        save(record["phase"])  # The trial has no phases of its own in the record.

    save("asking Fly for the release Machine")
    config = dict(image=IMAGE + "@" + record["digest"], restart={"policy": "no"}, auto_destroy=True, guest=dict(OWN_CPU),
                  processes=[dict(exec=["sleep", str(TRIAL_SECONDS)], ignore_app_secrets=True)])
    problem = None
    try:
        m = create_receiver(trial, name, config, time.monotonic() + CALL_SECONDS)
        ident = m["id"]
        need(re.fullmatch("[a-f0-9]+", ident) and m["name"] == name and m["region"] == "lhr"
             and m["image_ref"]["digest"] == record["digest"], "Wrong trial Machine or image.")
        trial["machine_id"] = ident
        observed_size(trial["release_machine"], m)
        trial.pop("creation_unconfirmed", None)
        again(None)
        url, until, state = MACHINES + "/" + ident, time.monotonic() + START_SECONDS, start_state(trial, m)
        check_accepted_start(m, state)
        created = m
        start_receiver(url, ident, trial, again, until, state, created=created)
        while True:
            state = trial["start_states"][-1]
            if time.monotonic() >= until:
                raise too_late(trial, state)
            m = read_start(url, ident, trial, again, until, state, created)
            if m:
                check_accepted_start(m, trial["start_states"][-1])
                observed_size(trial["release_machine"], m)
                if trial["start_states"][-1] == "started":
                    break
            time.sleep(min(1, max(0, until - time.monotonic())))
    except BaseException as error:
        problem = error
    if "machine_id" not in trial and "creation_unconfirmed" not in trial:  # A clear refusal: there is no Machine.
        record["trial_machine"] = dict(requested=dict(OWN_CPU), refused=problem.code)
        raise SystemExit(f"Fly refused the Machine that this release needs (HTTP {problem.code}). {untouched}") from None
    try:
        remove(trial, again)
    except (Exception, SystemExit) as error:
        problem = problem or error
    said = str(problem) if isinstance(problem, SystemExit) else type(problem).__name__ + "."
    if not trial.get("machine_removed"):
        raise SystemExit(f"The trial Machine {name} may still be there. {untouched} Look at {RELEASE} at Fly. If {name} is "
                         f"listed there, remove it before any further release. ({said})") from None
    if problem:
        if isinstance(problem, SystemExit) and "interrupted" in str(problem):
            raise problem
        raise SystemExit(f"Fly did not start the Machine that this release needs. {untouched} {said}") from None
    record["trial_machine"] = trial["release_machine"]
    record["trial_machine"].update({k: v for k, v in trial.items() if k.startswith("start_")})
    save("Fly made and removed the trial Machine")


# The record before the release and after it: INTEVIA's lineage chains and the words that they point to. The release
# Machine is the first judge, and undoes its migrations unless the two pictures match (intevia/fly_migrate.py). The
# second is the version before: its own program, in its own image, on the website's Machine while the site is closed.
JUDGE = b"""import importlib.util, os, sys
sys.path.insert(0, "/app")
if os.environ.get("FLY_APP_NAME") != sys.argv[1]:
    sys.exit(1)
if importlib.util.find_spec("intevia.record_picture") is None:
    print("INTEVIA record judge: this version has none.")
else:
    from intevia import record_picture
    record_picture.judge()
# The last removal, for the way back from a backup (capture AQX). It is read here, with the site closed, and not before.
try:
    import django
    django.setup()
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.core_removalcount') IS NOT NULL")
        if cursor.fetchone()[0]:
            cursor.execute("SELECT c.n, c.mark FROM public.core_removalcount c ORDER BY c.n DESC LIMIT 1")
            print("INTEVIA last removal: %d %s." % (cursor.fetchone() or (0, "-")))
except Exception:
    pass
"""
LAST_REMOVAL = re.compile(r"INTEVIA last removal: (\d{1,18}) ([0-9a-f]{64}|-)\.", re.ASCII)
NO_JUDGE = "INTEVIA record judge: this version has none."
NO_SECOND = "no second judge at this release"
JUDGED = ("fingerprint", "chains", "entries", "words")


def first_judge(record, kind):
    before, after = record.get("record_before"), record.get("record_after")
    before, after = (x if isinstance(x, dict) else {} for x in (before, after))
    if kind == "begin" or before.get("word") == "No record":
        record["first_judge"] = "no record before this release"
    elif kind == "code":
        record["first_judge"] = "no migration, nothing to compare"
    elif all(before.get(key) is not None and before.get(key) == after.get(key) for key in JUDGED):
        record["first_judge"] = "matches"
    else:  # It ended well, and it ends well only where the two match. Its lines did not come.
        record["first_judge"] = "ended well, its lines were not read"


def ask_judge(record, digest, mode, timing, seconds=READ_SECONDS):
    app = record["app"]
    try:
        until = phase_end(timing, seconds)
        look = lambda: warning.machine(app, digest, mode, until)
        ident, generation = warning.retry(look, until, "Reading the record")
        raw = cli(["ssh", "console", "--app", app, "--machine", ident, "--pty=false", "-C", "/usr/local/bin/python - " + app],
                  "FLY_API_TOKEN", JUDGE, timeout=allowance(until, seconds))
        need(look() == (ident, generation), "The website changed while the record was read.")
        lines = raw.decode("ascii", "replace").splitlines()
        if mode == "closed" and "judge_before" not in record and "removal_at_closing" not in record:
            # Written down once, at the first reading after the site closed and before anything is changed.
            last = [found.groups() for found in map(LAST_REMOVAL.fullmatch, lines) if found]
            if len(last) == 1:
                record["removal_at_closing"] = [int(last[0][0]), "" if last[0][1] == "-" else last[0][1]]
        if NO_JUDGE in lines:
            return NO_SECOND
        said, = [x for x in map(record_picture.heard, lines) if x and x.pop("when") == "judge"]
        return "not read" if "word" in said else said
    except (Exception, SystemExit) as error:
        if _interrupted or isinstance(error, SystemExit) and "interrupted" in str(error):
            raise
        return "not read"


def second_judge(record, save, timing, digest, mode):
    save("reading the record a second time")
    before, after = record.get("judge_before") or record.get("record_before"), "not read"
    for _ in range(3):  # A reading changes nothing. One that did not come is asked for again.
        after = ask_judge(record, digest, mode, timing)
        if after != "not read":
            break
    record["judge_after"] = after
    if after == NO_SECOND:
        verdict = NO_SECOND
    elif isinstance(before, dict) and isinstance(after, dict) and before.get("form") != after["form"]:
        verdict = NO_SECOND + ": the two versions make the picture in different ways"
    elif not isinstance(after, dict) or not isinstance(before, dict):
        verdict = "not read"
    else:
        verdict = "matches" if not after["faults"] and all(before.get(key) == after[key] for key in JUDGED) else "differs"
    record["second_judge"] = verdict
    save("record read a second time")
    print("Second judge of the record: " + verdict + ".", flush=True)
    need(verdict not in JUDGE_WORDS, JUDGE_WORDS.get(verdict, ""))


def migrate(record, save, recheck, timing):
    still_none((check_machines, "Inspect the prior release Machine first."))
    stage = record["stage"]
    record["login"] = "migrate_" + record["run"]
    try:
        selected = bound(record)
        if stage == "production":
            timing.enter("login")
            recheck("before_login")
            timing.guard()
        # Only an approved Production window can say "without a migration". Every other release migrates.
        kind = record["slot"]["kind"] if stage == "production" else "migration"
        if record.get("begin_database"):
            kind = "begin"
        if "repair" in record:
            repair.guard(runner, record, deadline=timing.limit(float("inf")) if timing else None)
            if stage == "test":
                repair.test_copy(runner, record)
        password = issue(record, save, timing)
        if timing:
            timing.guard()
        proc = dict(exec=["python", "-m", "intevia.fly_migrate"], ignore_app_secrets=True)
        config = dict(image=IMAGE + "@" + record["digest"], processes=[proc], restart={"policy": "no"},
                      guest=dict(SHARED_CPU if kind == "code" else OWN_CPU),
                      env={**selected.connection, db.APPROVAL: selected.binding,
                           "INTEVIA_POSTGRES_USER": record["login"], RELEASE_KIND: kind})
        name = "migration-" + record["run"]
        record["machine_name"] = name
        save("preparing release Machine")
        if timing:
            timing.guard()
        record["creation_unconfirmed"] = name
        record["release_machine"] = dict(requested=dict(config["guest"]), asked=now().isoformat(),
                                         **dict.fromkeys(OWN_CPU, "not known"))
        save("preparing release Machine")  # On disk too, for the cleanup step of a run that is killed here.
        m = create_receiver(record, name, config, phase_end(timing, CALL_SECONDS))
        ident = m["id"]
        need(re.fullmatch("[a-f0-9]+", ident) and m["name"] == name and m["region"] == "lhr"
             and not m["config"].get("services")
             and m["image_ref"]["digest"] == record["digest"], "Wrong release Machine or image.")
        initial = start_state(record, m)
        record["machine_id"] = ident
        observed_size(record["release_machine"], m)
        record.pop("creation_unconfirmed", None)
        check_accepted_start(m, initial)  # After the id is recorded: the Machine is known, whatever this says.
        url = MACHINES + "/" + ident
        save("starting isolated receiver")
        if timing:
            timing.guard()
        until = phase_end(timing, START_SECONDS)
        start_receiver(url, ident, record, save, until, initial, created=m)
        # Poll only. Acceptance neither restarts the clock nor permits another start.
        state = record["start_states"][-1]
        while time.monotonic() < until:
            machine = read_start(url, ident, record, save, until, state, m)
            if machine:
                state = record["start_states"][-1]
                check_accepted_start(machine, state)
                if state == "started":
                    break
            time.sleep(min(1, max(0, until - time.monotonic())))
        else:
            raise too_late(record, state)
        need(machine["image_ref"]["digest"] == record["digest"],
             f"Release receiver image changed (last state {state}).")
        need(machine.get("id") == ident and machine.get("region") == "lhr",
             "Database migration Machine or region changed. Login withheld.")
        observed_size(record["release_machine"], machine)
        reply = machine.get("config")
        reported = reply.get("env") if isinstance(reply, dict) else None
        for key, value in config["env"].items():
            need(isinstance(reported, dict) and reported.get(key) == value,
                 f"Database migration setting {key} is missing or changed. Login withheld.")
        for key in db.OVERRIDES:
            need(key not in reported, f"Database override {key} on migration Machine. Login withheld.")
        if "repair" in record:
            repair.unchanged(runner, record, login=True,
                             deadline=timing.limit(float("inf")) if timing else None)
            if stage == "test":
                repair.test_copy(runner, record)
            repair.sole_receiver(runner, record)
            record["repair"]["sole_receiver_at"] = now().isoformat()
        if stage == "production":
            recheck("before_send")
            timing.enter("forward")
        action = "Release check" if kind == "code" else "Forward migration"
        deadline = phase_end(timing, windows.CODE_FORWARD if kind == "code" else FORWARD_SECONDS)
        if timing:
            timing.guard()
        need(deadline > time.monotonic(), action + " timed out.")  # Nothing is marked sent with no time to send.
        record["sent"] = now().isoformat()
        save("sending check input" if kind == "code" else "sending migration input")
        if "repair" in record:
            need(not _interrupted and not record.get("record_failed"), "Repair handoff not recorded.")
        left = deadline - time.monotonic()
        need(left > 0, action + " timed out.")
        cli(["ssh", "console", "--app", RELEASE, "--machine", ident, "--pty=false",
             "-C", "/usr/local/bin/python /app/intevia/fly_migrate.py deliver"],
            "RELEASE_TOKEN", json.dumps(password).encode() + b"\n", timeout=min(40, left))
        del password
        save(action.lower() + " started")
        exit_end = None
        while time.monotonic() < deadline:
            if timing:
                timing.guard()
            machine = watch_receiver(url, deadline)
            confirmed = confirmed_machine(machine, ident, record["digest"], "Release Machine changed.")
            if machine and machine.get("id") == ident:
                # An incomplete look may shorten the wait or rule out success. It cannot prove success.
                if machine.get("state") == "stopped" and exit_end is None:
                    exit_end = time.monotonic() + EXIT_SECONDS
                    deadline = min(deadline, exit_end)
                exit_info, problem = exit_details(machine)
                if problem and not exit_awaited(machine, problem):
                    record["exit_problem"] = problem
                    raise SystemExit(f"{action} failed: {problem}.")
                if exit_info is not None:
                    need(exit_info["exit_code"] == 0 and not exit_info.get("requested_stop"), action + " failed.")
            if not confirmed:
                time.sleep(min(3, max(0, deadline - time.monotonic())))
                continue
            if machine["state"] == "stopped":
                if exit_info is None:
                    time.sleep(min(3, max(0, deadline - time.monotonic())))
                    continue
                record["migration_exit"] = exit_info["exit_code"]
                break
            need(machine["state"] in ("created", "starting", "started", "stopping"), "Unexpected Machine state.")
            time.sleep(min(3, max(0, deadline - time.monotonic())))
        else:
            if exit_end is not None:  # Seen stopped, and how it ended was never told.
                record["exit_problem"] = "no exit event"
                raise SystemExit(f"{action} stopped, and Fly did not say how it ended: no exit event.")
            raise SystemExit(action + " timed out.")
        read_count(ident, record, deadline, "record_before" if kind == "code" else "migration_run")
        first_judge(record, kind)
        if timing:
            timing.enter("cleanup")
    except BaseException as error:
        failed_here(record)
        operation = "release check" if (record.get("slot") or {}).get("kind") == "code" else "migration"
        remember(record, save, operation, error)
        cleanup(record, save)
        report(record)
    cleanup(record, save)


def fleet(app):
    rows = within(time.monotonic() + CALL_SECONDS, lambda: api(API + "/apps/" + app + "/machines", "FLY_API_TOKEN"))
    live = [row for row in rows if row["state"] != "destroyed"]
    need(len(live) <= 1 and all(row["region"] == "lhr" for row in live),
         "Check the website Machine count and region.")
    return live


def deploy(record, save, config, digest, mode, operator):
    app = record["app"]
    fly = str(Path(ENV["RUNNER_TEMP"]) / "flyctl")
    if record.get("rehearsal"):
        need(app == TEST and STAGE == record["stage"] == "test" and operator is not None
             and digest == record["digest"] and config == "fly.toml", "Wrong test warning deployment.")
    need(operator is not None or (app == TEST and STAGE == record["stage"] == "test"),
         "A production deployment requires the warning operator.")
    timing = operator.timing if operator is not None else None
    lag = RUNNER_LAG_SECONDS if timing or record.get("rehearsal") else 0
    if mode == "closed" and operator is not None:
        operator.authorise()
        if timing:
            timing.dispatch(preview=True)
        need(time.monotonic() < operator.close_by and
             operator.owner["target"] <= time.time() < operator.owner["expiry"] - 60 - lag,
             "Evidence expired before the closing command.")
    elif timing:
        timing.enter(mode)
    selected = bound(record)
    if "repair" in record:
        check_blockers(record, check_branch=True)
        deadline = timing.limit(float("inf")) if timing else None
        repair.guard(runner, record, deadline=deadline)
        repair.read_quiet(runner, record, deadline=deadline)
        repair.guard(runner, record, deadline=deadline)
        if timing:
            timing.guard()
    prior = record["site"]
    record["site"] = {"closed": "closing", "live": "opening", "check": "checking"}[mode]
    record[mode + "_requested"] = now().isoformat()
    try:
        save("deploying " + mode)
        if "repair" in record:
            need(not _interrupted and not record.get("record_failed"), "Repair record or run interrupted.")
        if record.get("returning"):
            need(not _interrupted, "Release interrupted.")
            need(not record.get("record_failed"), "The return could not be recorded.")
        if mode == "closed" and operator is not None:
            if timing:
                timing.dispatch()
            elif record.get("rehearsal"):
                operator.authorise()
            need(time.monotonic() < operator.close_by and
                 operator.owner["target"] <= time.time() < operator.owner["expiry"] - 60 - lag,
                 "Evidence expired before the closing command.")
        elif timing:
            timing.guard()
    except BaseException:
        record["site"] = prior
        record.pop(mode + "_requested", None)
        raise
    # Only B8's closed inspection of the selected copy may precede its opening row.
    inspect = mode == "check" and record.get("route") == "data" and selected.stage == "production"
    command([fly, "deploy", "--app", app, "--config", config, "--image", IMAGE + "@" + digest,
             *(["--env", "INTEVIA_RESTORE_CHECK=" + selected.binding] if inspect else []),
             "--env", "INTEVIA_MODE=" + mode, "--env", db.APPROVAL + "=" + selected.binding,
             "--ha=false", "--yes", "--wait-timeout", "5m"], fly=True)
    started = time.monotonic()
    check_end = timing.limit(started + 90) if timing else started + 90
    head, generation = healthy(app, digest, mode, check_end)
    end = min(started + 120, time.monotonic() + 30)
    if timing:
        end = timing.limit(end)

    if mode == "live" and record.get("rehearsal"):
        save("clearing test warning")

    def confirm():
        if mode == "live":
            if operator is not None:
                operator.reopened(end)
        else:
            warning.pages(record["stage"], end)
        need(generation == warning.machine(app, digest, mode, end), "The website changed during verification.")

    warning.retry(confirm, end, "Verifying " + mode)
    live = warning.inventory(app, end)
    need(len(live) == 1 and (live[0]["id"], live[0]["instance_id"]) == generation,
         "Database check lost the verified website Machine.")
    serving_target(live[0], selected)
    if record.get("returning"):
        need(head == record["predecessor"]["schema_head"], "The older version reported a different schema.")
    record["site"] = "reopened" if mode == "live" else "closed"
    if mode in ("closed", "live"):
        record["closed" if mode == "closed" else "reopened"] = now().isoformat()
    if mode == "closed":
        record["closure"] = repair.stamp(live[0])
    if mode == "check" and "repair" in record:
        record["repair"]["current"] = repair.stamp(live[0])
    save("verified " + mode)
    record[mode + "_verification_ms"] = int((time.monotonic() - started) * 1000)
    return head


CODE_ONLY = ("This release holds a migration, and the approved window is for a release without one. "
             "Nothing was sent and the site remains open. Approve a migration window and start again.")


def code_only_holds_no_migration(record, prior_head):
    """Before anything closes or is sent: under a code-only window, the schema this image was tested to
    must be the schema Production already has. A difference is a migration, which needs its own window.
    Each side is what its website reports (schema_evidence in intevia/fly_process.py): the newest core
    migration and a fingerprint of the newest migration of every app. So a migration in any app differs.
    An image from before the fingerprint reports core alone, and differs too: it needs a migration window."""
    need(record["slot"]["kind"] != "code" or prior_head == record["tested_schema"], CODE_ONLY)


SAME_RELEASE = ("Production already runs release {}. Write what changed at the top of core/WHAT_CHANGED.md, under a number of its own. "
                "Nothing was changed. Site remains open.")


def has_words_of_its_own(record, prior_digest):
    # From v1.0.0 on, a number comes to Production once (direction 744). The same image again and a way back to an
    # older release pass. A repair is not asked: it finishes the release that failed.
    name = what_changed.releases()[0].number
    if name and prior_digest != record["digest"]:
        end = time.monotonic() + 90
        running = warning.retry(lambda: warning.running_release(record["stage"], end), end, "Reading the running release")
        need(running != name, SAME_RELEASE.format(name))


def plan(record, production, test):
    previous = ENV["PREVIOUS_PRODUCTION_DIGEST"]
    need(previous == "initial" or re.fullmatch(DIGEST, previous), "Identify the previous production image.")
    if production:
        declaration = ENV["EVERY_ROW"]
    else:
        answer = re.fullmatch(r"([0-9a-f]{40}):(yes|no)", ENV.get("TEST_DECLARATION", ""))
        need(answer and answer[1] == ENV["GITHUB_SHA"],
             "Set TEST_DECLARATION for this announced commit and its migration impact.")
        declaration = answer[2]
    need(declaration in ("yes", "no"), "Declare the migration impact.")
    need(declaration == "no" or not production, "Every-row changes are not authorised.")
    need(ENV["WINDOW_CONFIRMED"] == "true", "Confirm the announced maintenance window.")
    record.update(previous_digest=previous, every_row=declaration, window_confirmed=True,
                  impact_declaration=record["commit"] + ":" + declaration)
    first = record["slot"].get("begin_database", False) if production else windows.begins(ENV, "test")
    current = fleet(record["app"])
    if first:
        need(not current, "Beginning a database requires no serving Machine. Nothing was changed.")
        record["begin_database"] = True
    if ENV.get("REPAIR_RUN"):
        need(current and not first, "Repair requires the failed closed site.")
        repair.begin(runner, record, current[0])
        if production:
            need(record["repair"]["receipt"] == record["slot"]["receipt"]
                 and record["predecessor"]["digest"] == previous, "Wrong approved repair predecessor.")
    elif current and current[0]["config"]["env"]["INTEVIA_MODE"] != "live":
        record["site"] = "closing"
        mode = current[0]["config"]["env"]["INTEVIA_MODE"]
        need(mode in ("closed", "check"), "Inspect the prior release.")
        digest = current[0]["image_ref"]["digest"]
        _, generation = healthy(record["app"], digest, mode)
        end = time.monotonic() + 10
        warning.pages(record["stage"], end)
        need(warning.machine(record["app"], digest, mode, end) == generation, "Prior state changed.")
        record["site"] = "closed"
        raise SystemExit("The previous release did not reopen.")
    if production:
        actual = current[0]["image_ref"]["digest"] if current else "initial"
        need(actual == previous == test["previous_digest"] and declaration == test["every_row"]
             and test["impact_declaration"] == record["impact_declaration"]
             and test["window_confirmed"] is True and test["smoke"] == (
                 "no previous production" if previous == "initial" else "passed")
             and test["smoke_digest"] == (record["digest"] if previous == "initial" else previous)
             and re.fullmatch(HEAD, test["smoke_schema"]), "Repeat test against the current production image.")
        record.update(smoke=test["smoke"], smoke_digest=test["smoke_digest"], smoke_schema=test["smoke_schema"])


    return current[0] if current else None


def healthy(app, digest, mode, deadline=None):
    end = min(deadline or float("inf"), time.monotonic() + 90)
    stage = {TEST: "test", PROD: "production"}[app]

    def observe():
        generation = warning.machine(app, digest, mode, end)
        head = warning.ready(stage, mode, HEAD, end)
        need(generation == warning.machine(app, digest, mode, end), "Website generation changed.")
        return head, generation

    return warning.retry(observe, end, "Checking " + mode)


def release(production, *, rehearsal=False):
    step_started = time.time()
    warned = production or rehearsal
    if warned:
        need(not (production and rehearsal), "Conflicting release operations.")
        if rehearsal:
            dispatch(warning.REHEARSE)
        else:
            dispatch(warning.PROMOTE)
    else:
        need(ENV["GITHUB_EVENT_NAME"] == "push", "A trial push is required.")
    if warned:
        warning_key = ENV.pop("WARNING_SIGNING_KEY", "")
        if production:
            need(warning_key, "Missing stage warning configuration.")
    need(ENV["GITHUB_REF"] == REF and ENV["GITHUB_RUN_ATTEMPT"] == "1", "Wrong branch or rerun.")
    app, config = (PROD, "fly.production.toml") if production else (TEST, "fly.toml")
    selected = approved()
    parsed = configuration(config)
    reviewed(parsed, selected)
    domain = "alpha.openintevia.app" if production else "alpha.openintevia.dev"
    need(parsed["env"]["ALLOWED_HOSTS"] == domain + "," + app + ".fly.dev"
         and parsed["env"]["CSRF_TRUSTED_ORIGINS"] == "https://" + domain + ",https://" + app + ".fly.dev",
         "Check trial domains.")
    need(parsed.get("app") == app, "Database target file is for the wrong Fly app.")
    need(parsed["env"].get("INTEVIA_POSTGRES_USER") == "intevia_web", "Database website login must be intevia_web.")
    need(parsed["deploy"] == {"strategy": "rolling"} and
         set(parsed["env"]) == set(selected.connection) | {
             "INTEVIA_POSTGRES_USER", "ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS"}
         and set(parsed) == {"app", "primary_region", "kill_signal", "kill_timeout", "env", "deploy",
                             "http_service", "vm", "restart"},
         "Check the release target.")
    fly = str(Path(ENV["RUNNER_TEMP"]) / "flyctl")
    stage = "production" if production else "test"
    need(stage == STAGE and re.fullmatch("[1-9][0-9]*", ENV["GITHUB_ACTOR_ID"]), "Check actor and stage.")
    recheck = None
    record = dict(app=app, stage=stage, database_target=selected.binding, release_app=RELEASE,
                  actor_id=int(ENV["GITHUB_ACTOR_ID"]),
                  commit=ENV["GITHUB_SHA"],
                  run=ENV["GITHUB_RUN_ID"], digest=None, backup=None, schema_head=None,
                  site="before", phase=None, health="not checked", notes=[], errors=[],
                  checklist={
                      "cleanup": "Without release cleanup verified, list stage logins by hand for migrate_ immediately.",
                      "readiness": "T2 before first release: run fly_health.py ownership query as intevia_web on both databases.",
                      "compatibility": "Before promotion check previous image accepts fly.production.toml or closure can take the site down.",
                      "restore_test": "Record both IDs. Delete only the proved restored copy by ID. Keep original.",
                      "real_recovery": "Record both IDs. Delete neither. A restored copy stays shut: read ops/backup/IF_THE_SITE_IS_A_COPY.md.",
                  })

    if rehearsal:
        started = time.monotonic()
        record.update(rehearsal=True, warning_code=warning_digest())
    timing = None

    def save(phase, *, finish=False):
        mark_phase(record, phase, finish=finish)
        try:
            tmp = RECORD.with_suffix(".tmp")
            tmp.write_text(receipt_text(record))
            tmp.replace(RECORD)
        except OSError:
            if rehearsal:
                raise SystemExit("Test warning state unavailable. Inspect both addresses.") from None
            if not record.get("record_failed"):
                record["record_failed"] = True
                record["errors"].append("Release evidence could not be persisted.")
            if _cleanup_errors is None and record.get("result") != "stopped":
                report(record)

    try:
        save("start")
        need(ENV.get("T2_ISOLATION_PROVED") == "yes", "T2 must prove stage isolation first.")
        required = ("MPG_USERS_TOKEN", "MPG_BACKUP_TOKEN") if production else (
            "TEST_PROXY_TOKEN", "TEST_DB_ADMIN")
        if not warned:
            required += ("TEST_SNAPSHOT_TOKEN",)
        for key in ("RELEASE_TOKEN", "FLY_API_TOKEN", *required):
            need(ENV.get(key, "").strip(), f"Missing protected release configuration. Check {key}.")
        if rehearsal:
            need(not any(k.startswith(("MPG_", "PRODUCTION_")) or k == "TEST_SNAPSHOT_TOKEN" for k in ENV),
                 "Unexpected rehearsal grant.")
            save("checking test key")
            probe = b"INTEVIA test warning key check"
            warning.ed25519(probe, ENV["TEST_WARNING_PUBLIC_KEY"], warning.ed25519(probe, warning_key))
            save("checking serving push")
            test = verify_test()
            need(test["site"] == "reopened" and test["reopened"] and test["checked"]
                 and test["phase_times"][-1]["phase"] == "complete"
                 and any(p["phase"] == "verified live" for p in test["phase_times"]), "Check the serving push.")
            record.update(digest=test["digest"], test_run=test["run"], tested_schema=test["schema_head"])
            check_head()
        if production:
            admitted = json.loads((Path(ENV["RUNNER_TEMP"]) / "admission.json").read_bytes())
            if ENV.get("REPAIR_RUN") or ENV.get("REPAIR_PLAN"):
                record["step_started"] = step_started
                record["slot"] = windows.repair_slot(ENV, time.time(), frozen=admitted)
                record["repair_requested"] = record["slot"]["source"]
            else:
                record["slot"] = windows.admission(ENV, time.time())
            need(admitted == record["slot"], "The admitted window changed.")
        if stop_on_purpose(ENV.get("PROVE_THE_WAY_BACK"), ENV.get("PROVE_WAY_BACK_COMMIT"), record["commit"], stage,
                           (record.get("slot") or {}).get("kind"),
                           bool(ENV.get("REPAIR_RUN") or ENV.get("REPAIR_PLAN")
                                or (record.get("slot") or {}).get("begin_database"))):
            record["stop_on_purpose"] = True
            print(STOP_AHEAD, flush=True)
        save("checking addresses")
        check_addresses(stage)
        save("addresses verified")
        if production:
            save("checking test")
            test = verify_test()
            record.update(digest=test["digest"], test_run=test["run"], tested_schema=test["schema_head"])
        elif not rehearsal:
            need(not any(k.startswith("MPG_") for k in ENV), "Unexpected production grant in test.")
            if re.fullmatch("[1-9][0-9]{0,19}", ENV.get("REPAIR_RUN", "")):
                record["repair_requested"] = ENV["REPAIR_RUN"]
            record.update(notice=TEST_NOTICE, notice_target=None, armed_at=None,
                          notice_capability_verified=False)
            volume = test_volume()
            save("building")
            command([fly, "auth", "docker"], fly=True)
            metadata = Path(ENV["RUNNER_TEMP"]) / "image.json"
            command(["docker", "buildx", "build", "--platform", "linux/amd64", "--provenance=false",
                     "--sbom=false", "--push", "--metadata-file", str(metadata),
                     "--tag", IMAGE + ":run-" + record["run"], "."])
            digest = json.loads(metadata.read_bytes())["containerimage.digest"]
            need(re.fullmatch(DIGEST, digest), "Missing pushed image digest.")
            record["digest"] = digest
        if not warned:
            command(["docker", "pull", IMAGE + "@" + record["digest"]])
            record["atomicity"] = image_atomicity(record["digest"])
        elif production:
            # The verified test receipt belongs to this commit and this exact image.
            record["atomicity"] = test.get("atomicity")
        save("checking release logins")
        if rehearsal:
            current = fleet(TEST)
            need(len(current) == 1 and current[0]["config"]["env"]["INTEVIA_MODE"] == "live"
                 and current[0]["image_ref"]["digest"] == record["digest"], "Check the live test image.")
            predecessor = current[0]
        else:
            predecessor = plan(record, production, test if production else None)
        operator = None
        if predecessor:
            serving_target(predecessor, selected, legacy=True)
        record["login"] = "migrate_" + record["run"]

        timing = Timing(record) if production else None
        closing = record["previous_digest"] if production and record["previous_digest"] != "initial" else record["digest"]
        check_blockers(record)
        save("release logins checked")
        if not rehearsal:
            save("recording predecessor")
        if "repair" in record:
            repair.unchanged(runner, record)
            prior_digest = record["predecessor"]["digest"]
            prior_head = record["predecessor"]["schema_head"]
        elif predecessor:
            prior_digest = predecessor["image_ref"]["digest"]
            prior_head, prior_generation = healthy(app, prior_digest, "live")
            if rehearsal:
                need(prior_head == test["schema_head"], "Test schema changed.")
            if production:
                has_words_of_its_own(record, prior_digest)
        if not rehearsal:
            if "repair" in record:
                names = record["predecessor"]["names"]
                record["atomic_plan"] = atomic_plan(record.get("atomicity"), record["digest"], names)
                if production:
                    code_only_holds_no_migration(record, prior_head)
                if not production or record["slot"]["kind"] != "code":
                    check_room(record, names)
            elif not predecessor:
                record["predecessor"] = "initial"
                check_room(record, [] if record.get("begin_database") else None)
            else:
                need(prior_generation == (predecessor["id"], predecessor["instance_id"])
                     and re.fullmatch(DIGEST, prior_digest) and re.fullmatch(HEAD, prior_head),
                     "Database predecessor changed before capture. Site remains open.")
                note = read_site(app, prior_generation[0], selected, named=True)
                names = note["names"]
                need(not record.get("stop_on_purpose") or WAY_BACK_NEEDS <= set(names), NO_WAY_BACK)
                record["atomic_plan"] = atomic_plan(record.get("atomicity"), record["digest"], names)
                if not (production and record["slot"]["kind"] == "code"):
                    # The version that is open reads its own record, for the time that it takes. An older one cannot.
                    seen = ask_judge(record, prior_digest, "live", None, 60)  # No phase of the closing has begun.
                    if not isinstance(seen, dict) and production:
                        seen = test.get("record_before")
                    check_room(record, names, seen.get("seconds") if isinstance(seen, dict) else None)
                record["predecessor"] = dict(note, digest=prior_digest, schema_head=prior_head)
                if production:
                    code_only_holds_no_migration(record, prior_head)
                print(f"Predecessor image={prior_digest} head={prior_head} database={selected.binding} "
                      f"migrations={note['count']} sha256={note['sha256']}", flush=True)
            save(record["phase"])
            need(not record.get("record_failed"), "Database predecessor could not be saved. Site remains open.")
            need(RECORD.stat().st_size < RECORD_BYTES,
                 f"Release record too large ({RECORD_BYTES} bytes or more). Site remains open.")
            if not (production and (record.get("slot") or {}).get("kind") == "code"):
                try_machine(record, save)
        if production and "repair" in record:
            operator = repair.prepare(runner, record, timing, warning_key, save)

            def authorise():
                repair.authorise(runner, record, timing)
        elif warned:
            if production:
                need(windows.admission(ENV, timing.now()) == timing.slot, "The admitted window changed.")
            else:
                need(time.monotonic() - started < 300, "Test warning preparation exceeded five minutes.")
                save("checking test plan")
                owner, audience = warning.plan(stage, record["commit"], prior_digest)
                need(audience == "live" and owner["expiry"] == owner["target"] + 360, "Wrong test slot.")
                record["warning_owner"] = owner
                record["arming"] = True
                save("arming test warning")
            clock = timing if production else Timing(record)
            operator = warning.arm(record, warning_key, predecessor)
            operator.timing = timing
            read_back = time.time() if production else clock.now()
            need(read_back <= operator.owner["target"] - 1020, "The warning read-back was late.")
            cutoff = timing.slot["cutoff"] if production else owner["expiry"] - 60
            record["armed_at"] = now().isoformat()

            def authorise():
                if production:
                    need(windows.admission(ENV, timing.now(), preparing=False) == timing.slot,
                         "The admitted window changed.")
                    need(operator.owner["target"] == timing.slot["target"]
                         and operator.owner["expiry"] == timing.slot["cutoff"] + 60,
                         "The announced warning changed.")
                    current = timing.now()
                    windows.actual(timing.slot, current)
                    windows.actual(timing.slot, current + RUNNER_LAG_SECONDS)
                else:
                    need(time.monotonic() - started < 55 * 60 and operator.owner == owner and owner["target"] <= clock.now()
                         and clock.now(latest=True) < cutoff, "The test warning slot changed or ended.")
                need(time.monotonic() >= operator.earliest, "The full 15-minute warning was not proved.")

            operator.authorise = authorise
            if production:
                # A fault in the backup list stops the release now, not after the wait.
                named_backup(record, save, None, timing, early=True)
            save("waiting for the announced closure")
            warning.wait(operator, clock.now)

        def close_site(deadline=float("inf"), fresh=None):
            if warned:
                authorise()
            check_blockers(record)
            if "repair" in record:
                check_head()
                if production:
                    deadline = min(deadline, time.monotonic() + timing.slot["cutoff"] - timing.now(latest=True))
                repair.unchanged(runner, record, deadline=deadline if production else None)
                if production:
                    fresh()
                    authorise()
                    timing.dispatch()
                save("verified continued closure")
                return
            if rehearsal:
                check_head()
            if warned:
                authorise()
                deadline = min(deadline, time.monotonic() + cutoff - clock.now(latest=True))
                end = min(deadline, time.monotonic() + 10,
                          time.monotonic() + operator.owner["expiry"] - 60 - time.time())
            else:
                end = time.monotonic() + 10
            if predecessor:
                need(warning.machine(app, prior_digest, "live", end) == prior_generation,
                     "The serving Machine changed during the warning." if warned
                     else "The serving Machine changed before closure.")
            else:
                need(not warning.inventory(app, end), "The empty target changed.")
            if fresh:
                fresh()
            if warned:
                try:
                    warning.final_check(operator, record, deadline)
                except SystemExit:
                    authorise()
                    raise
                finally:
                    if rehearsal:
                        record["host_seconds"] = getattr(operator, "seconds", {})
            deploy(record, save, config, closing, "closed", operator)
            if warned:
                warning.save(operator.owner, operator.boot, "closed")
            save("website closed")
            if warned:
                check_blockers(record)

        if rehearsal:
            save("final warning check")
            close_site()
        else:
            if production:
                authorise()
                recheck = named_backup(record, save, close_site, timing)
            else:
                volume_snapshot(record, save, volume, close_site)
            need(record["backup"] and re.fullmatch(SAFE, record["backup"]["id"])
                 and record["backup"]["status"] == ("completed" if production else "created"),
                 "No confirmed Fly snapshot. Migration refused.")
            print(f"Confirmed Fly snapshot ({stage}) {record['backup']['id']}", flush=True)
            if "repair" in record:
                repair.unchanged(runner, record, deadline=timing.limit(float("inf")) if timing else None)
                check_blockers(record, check_branch=True)
            judged = (record["previous_digest"] != "initial" and not record.get("begin_database")
                      and not (production and record["slot"]["kind"] == "code"))
            if production and judged:
                record["judge_before"] = ask_judge(record, record["previous_digest"], "closed", timing)
                need(record["judge_before"] != "not read", "The record could not be read before the release. Nothing was changed.")
                if record.get("stop_on_purpose"):
                    need(isinstance(record["judge_before"], dict) and "removal_at_closing" in record,
                         "The closing reading or last removal is missing. Stop before migration.")
            migrate(record, save, recheck, timing)
            need(record.get("cleanup_verified") and record.get("absent") and record.get("machine_removed")
                 and record.get("migration_exit") == 0, "Incomplete migration evidence.")
            if production and judged:
                second_judge(record, save, timing, record["previous_digest"], "closed")
            if record.get("stop_on_purpose"):
                # The one place: the changes are final, the backup is proved, and nothing of the release is left running.
                need(production and judged and record["previous_digest"] != "initial", "The stop on purpose met a release it is not for.")
                record["stopped_on_purpose"] = True
                save("stopped on purpose")
                need(False, STOPPED)
        if not warned:
            initial = record["previous_digest"] == "initial"
            old = record["digest"] if initial else record["previous_digest"]
            record["smoke_digest"] = old
            record["smoke_schema"] = deploy(record, save, config, old, "check", operator)
            record["smoke"] = "no previous production" if initial else "passed"
            save("compatibility check recorded")
            if judged:
                second_judge(record, save, timing, old, "check")
        record["schema_head"] = deploy(record, save, config, record["digest"], "check", operator)
        if warned:
            need(record["schema_head"] == test["schema_head"], "Schema changed after test.")
        if production:
            demonstration_check(record, save, timing)
        record["checked"] = now().isoformat()
        need(deploy(record, save, config, record["digest"], "live", operator) == record["schema_head"],
             "Reopened schema differs.")
        if warned:
            if "repair" not in record:
                warning.save(operator.owner, operator.boot, "done")
            record["notice_capability_verified"] = True
            if production:
                timing.enter(None)
        record["health"] = "passed"
        if "repair" in record:
            record["repair"]["verified_live"] = record["reopened"]
        if not rehearsal:
            record["members_discussions"] = {"status": "pending"}
        record["result"] = "complete"
        save("complete")
    except BaseException as error:
        failed_here(record)
        record["result"] = "stopped"
        if timing and timing.phase:
            try:
                timing.guard()
            except SystemExit:
                record["overrun_or_clock_incident"] = timing.phase
        if rehearsal:
            if record["site"] == "before":
                # The last check may have refused after persisting "closing" but before dispatch.
                save(record["phase"])
                clear_before(record, warning_key)
            else:
                incident(record, save)
            if isinstance(error, SystemExit) and str(error).startswith("Database "):
                raise
            raise SystemExit(rehearsal_error(record)) from None
        if not isinstance(error, ReportedError):
            remember(record, save, "release", error)
        if record.get("repair_requested") and record["site"] in ("before", "unconfirmed"):
            record["return_reason"] = "closure"
        if "repair" in record:
            record["repair"]["stopped_at"] = now().isoformat()
            record["repair"]["refusal"] = record["errors"][0][:256] if record["errors"] else "Interrupted"
        if production:
            clear_before(record, warning_key)
            confirm_wait(record, timing)
        incident(record, save)
        database_after(record, save)
        if ("repair" not in record and isinstance(record.get("predecessor"), dict)
                and record.get("site") != "before"):
            return_older(record, save, config, operator, error)
        record["reported"] = len(record["errors"])
        report(record)
    else:
        # Both readings and reopening precede this write. This branch is deliberately outside
        # the release's failure/return road: no failure of the last step closes a live site.
        if not rehearsal:
            open_members_discussions(record, save)
            save("complete")
    finally:
        save(record["phase"], finish=True)
        if not rehearsal:
            try:
                with open(ENV["GITHUB_STEP_SUMMARY"], "a") as summary:
                    summary.write("~~~json\n" + json.dumps({k: v for k, v in record.items()
                                                            if k not in ("migration_cause", "_pending")}, indent=2) + "\n~~~\n")
            except Exception as error:
                # A summary failure must never swallow the primary job-log refusal.
                remember(record, save, "summary", error)
                record["result"] = "stopped"
                save(record["phase"])
                report(record)


def recover():
    if not RECORD.exists():
        return
    record = json.loads(RECORD.read_bytes())
    record.setdefault("errors", [])
    record.setdefault("notes", [])
    if record.get("result") != "complete":
        failed_here(record, stopped=True)

    def save(phase, *, finish=False):
        record["result"] = "stopped"
        mark_phase(record, phase, finish=finish)
        try:
            tmp = RECORD.with_suffix(".recovery")
            tmp.write_text(receipt_text(record))
            tmp.replace(RECORD)
        except OSError:
            if not record.get("recovery_write_failed"):
                record["recovery_write_failed"] = True
                record["errors"].append("Recovery evidence could not be saved.")

    try:
        need(record["run"] == ENV["GITHUB_RUN_ID"] and record["stage"] == STAGE
             and record["release_app"] == RELEASE, "Wrong recovery owner.")
        if (record.get("site") == "closed" and
                (not record.get("reported") or not record.get("cleanup_verified"))):
            # No website grant in the recovery step. Inspect both current origins
            # before reusing a closed-state suffix from a prior process.
            try:
                end = time.monotonic() + 10
                warning.ready(STAGE, "closed", HEAD, end)
                warning.pages(STAGE, end)
            except (Exception, SystemExit):
                record["site"] = "closing"
                record["notes"].append("Recovery could not confirm the prior closed state.")
                record.pop("reported", None)
                if record["errors"]:
                    incident(record, save)
        if record.get("site") in ("closing", "checking", "opening", "closed") and not record["errors"]:
            remember(record, save, "recovery", SystemExit("Interrupted release."))
            incident(record, save)
        trial = record.get("trial_machine") or {}
        if trial.get("machine_name") and not trial.get("machine_removed"):  # Cut off while the site was open.
            remove(trial, lambda _: save(record["phase"]))
        if not record.get("creation_attempt") or record.get("cleanup_verified"):
            if record.get("recovery_write_failed") or (record.get("site") != "before" and
                                                       record["errors"] and not record.get("reported")):
                report(record)
            return
        need(record["run"] == ENV["GITHUB_RUN_ID"] and record["login"] == "migrate_" + record["run"]
             and record.get("machine_name", "migration-" + record["run"]) == "migration-" + record["run"]
             and record["stage"] == STAGE and record["release_app"] == RELEASE
             and re.fullmatch(DIGEST, record["digest"]), "Inspect the release manually.")
        selected = bound(record)
        config = "fly.production.toml" if STAGE == "production" else "fly.toml"
        try:
            parsed = configuration(config)
            need(parsed.get("app") == (PROD if STAGE == "production" else TEST), "Database configuration names the wrong app.")
            reviewed(parsed, selected)
        except SystemExit as error:
            remember(record, save, "recovery", error)
            raise ReportedError(str(error) + " Cleanup stopped. Inspect the release login and Machine.") from None
        try:
            cleanup(record, save)
        finally:
            save(record["phase"], finish=True)
        if len(record["errors"]) > record.get("reported", 0):
            report(record)
    except ReportedError:
        raise
    except BaseException as error:
        remember(record, save, "recovery", error)
        report(record)


if __name__ == "__main__":
    import signal

    def interrupted(*_):
        global _interrupt_index, _interrupted
        _interrupted = True
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if _cleanup_errors is not None:
            _interrupt_index = len(_cleanup_errors)
            return
        raise SystemExit("Release interrupted. Verify cleanup.")

    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        mode, = sys.argv[1:]
        if mode == "cleanup":
            recover()
        elif mode == "install":
            install()
        elif mode == "rehearse":
            release(False, rehearsal=True)
        elif mode == "warning-summary":
            rehearsal_summary()
        elif mode in ("test", "production"):
            release(mode == "production")
        else:
            raise SystemExit("Unknown release mode.")
    except Exception:
        raise SystemExit("Release stopped. Check the last recorded phase and restricted operator evidence.") from None
