import hashlib
import json
from pathlib import Path
import re
import time


def require(ok, reason):
    if not ok:
        raise SystemExit("Repair refused. " + reason)


def stamp(row):
    return dict(machine=row["id"], instance=row["instance_id"], image=row["image_ref"]["digest"],
                mode=row["config"]["env"]["INTEVIA_MODE"])


def recognise(old, new, observe):
    require(old.get("result") == "stopped" and old.get("site") == "closed" and old.get("closed")
            and old.get("closed_requested") and not old.get("rehearsal")
            and not any(k in old for k in ("live_requested", "reopened", "returning", "interrupted",
                                           "record_failed", "begin_database", "check_requested"))
            and not old.get("recovery_write_failed") and not any("interrupted" in e.lower() for e in old["errors"]), "No continuous failed closure.")
    require(not any(k in old for k in ("sent", "migration_exit", "machine_hold"))
            and (not old.get("creation_attempt") or old.get("cleanup_verified") is True),
            "Resolve migration or cleanup before recovery.")
    require(all(old[k] == new[k] for k in ("stage", "app", "release_app", "database_target"))
            and old["commit"] != new["commit"] and old["digest"] != new["digest"]
            and isinstance(old.get("predecessor"), dict)
            and old["predecessor"]["target"] == new["database_target"], "Wrong target or version.")
    expected = old["closure"]
    image = old["digest"] if new["stage"] == "test" else old["predecessor"]["digest"]
    require(expected["mode"] == "closed" and expected["image"] == image
            and re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            and expected["instance"] and expected["machine"], "Invalid closure evidence.")
    for _ in range(2):
        require(observe() == expected, "Closure generation changed.")
    return dict(source=old["run"], closure=expected, observations=2)


def evidence(r, record):
    env = r.ENV
    ident = env.get("REPAIR_RUN", "")
    require(re.fullmatch("[1-9][0-9]{0,19}", ident), "Identify the failed release.")
    path = Path(env["RUNNER_TEMP"]) / "incident" / "release.json"
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < r.RECORD_BYTES,
            "Missing final receipt.")
    raw = path.read_bytes()
    old = json.loads(raw)
    event = "push" if record["stage"] == "test" else "workflow_dispatch"
    runs = r.github("/actions/workflows/fly-trial.yml/runs?branch=fly-trial&per_page=2&event=" + event)
    current, source = runs["workflow_runs"]
    require(str(current["id"]) == record["run"] and current["head_sha"] == record["commit"]
            and current["workflow_id"] == source["workflow_id"]
            and str(source["id"]) == ident == old["run"] and source["path"] == r.WORKFLOW
            and source["event"] == event and source["head_branch"] == "fly-trial"
            and source["head_repository"]["full_name"] == env["GITHUB_REPOSITORY"]
            and source["run_attempt"] == 1 and source["status"] == "completed"
            and source["conclusion"] == "failure" and source["head_sha"] == old["commit"]
            and source["actor"]["id"] == old["actor_id"]
            and (event == "push" or str(old["actor_id"]) == env["HG_ID"]), "Stale or wrong source run.")
    holds = r.github("/actions/workflows/way-back.yml/runs?per_page=1")
    require(holds["total_count"] == 0 or holds["workflow_runs"][0]["created_at"] < source["created_at"],
            "Intervening recovery. Inspect before continuing.")
    return old, hashlib.sha256(raw).hexdigest()


def observe(r, record, expected, *, deadline=float("inf")):
    app = record["app"]
    mode, digest = expected["mode"], expected["image"]
    limit = min(deadline, time.monotonic() + 30)

    # Only an answer that did not come is asked for again. Another generation, mode or image refuses at once.
    def look():
        end = min(limit, time.monotonic() + 10)
        generation = r.warning.machine(app, digest, mode, end, expected_generation=(expected["machine"], expected["instance"]))
        require(generation == (expected["machine"], expected["instance"]), "Closure generation changed.")
        r.warning.ready(record["stage"], mode, r.HEAD, end)
        r.warning.pages(record["stage"], end)
        row, = r.warning.inventory(app, end)
        r.serving_target(row, r.bound(record))
        require(generation == (row["id"], row["instance_id"]), "Website changed during inspection.")
        return stamp(row)

    return r.warning.retry(look, limit, "Checking the closed site")


def begin(r, record, row):
    record["site"] = "unconfirmed"
    r.check_head()
    old, fingerprint = evidence(r, record)
    require(not old.get("stopped_on_purpose"), "That release was stopped on purpose. Nothing is to be repaired forward: part B.")
    require(stamp(row) == old.get("closure"), "Unrecorded closure.")
    proof = recognise(old, record, lambda: observe(r, record, old["closure"]))
    prior = old["predecessor"]
    require(re.fullmatch(r.HEAD, prior["schema_head"]) and re.fullmatch(r.DIGEST, prior["digest"]),
            "Missing predecessor.")
    proof.update(receipt=fingerprint, current=proof["closure"], observed_at=r.now().isoformat())
    proof.update(source_commit=old["commit"], source_image=old["digest"], closed_since=old["closed"],
                 skipped="repeat public notice" if record["stage"] == "production" else "none",
                 reason="same closed generation", source_verified=True)
    record.update(repair=proof, predecessor=prior, site="closed")
    return row


def guard(r, record, *, deadline=None):
    if "repair" in record:
        proof = record["repair"]
        require(not record.get("record_failed") and not r._interrupted, "Record or run interrupted.")
        try:
            options = {} if deadline is None else {"deadline": deadline}
            require(observe(r, record, proof["current"], **options) == proof["current"], "Lost closed generation.")
        except BaseException:
            record["site"] = "unconfirmed"
            proof["lost_at"] = r.now().isoformat()
            raise
        proof["observations"] += 1
        proof["last_verified"] = r.now().isoformat()


def unchanged(r, record, *, login=False, deadline=None):
    # The reader removes exactly the disposable login's expected catalog records,
    # not the structure fingerprint itself.
    options = {} if deadline is None else {"deadline": deadline}
    guard(r, record, **options)
    prior = record["predecessor"]
    observed = read_quiet(r, record, **options, **({"login": record["login"]} if login else {}))
    require(observed.get("schema_sha256") and observed.get("repair_sha256") and all(observed[k] == prior.get(k) for k in
            ("target", "count", "names", "sha256", "ordered_sha256", "schema_sha256", "repair_sha256")),
            "Database differs from the failed release's predecessor.")
    guard(r, record, **options)


def sole_receiver(r, record):
    rows = r.check_machines()
    require(len(rows) == 1 and rows[0]["id"] == record["machine_id"]
            and rows[0]["name"] == record["machine_name"]
            and rows[0]["state"] == "started"
            and r.leftover_logins(record) == [record["login"]], "Another writer may exist.")


def prepare(r, record, timing, key, save):
    proof = record["repair"]
    require(proof["receipt"] == timing.slot["receipt"], "Approval names another receipt.")
    r.named_backup(record, save, None, timing, early=True)
    unchanged(r, record)
    r.check_blockers(record, check_branch=True)
    slot = r.windows.repair_slot(r.ENV, timing.now(latest=True))
    require(slot["approval"] == timing.slot["approval"], "Approval changed.")
    require(slot["cutoff"] + slot["D"] < record["step_started"] + 180 * 60,
            "Safe minute exceeds this job. Keep closed and review the bounds.")
    proof.update(approval=slot["approval"], governor=record["actor_id"], trial=record["test_run"],
                 slot_selected=r.now().isoformat())
    record["slot"] = timing.slot = slot
    record.update(notice="Continuous closure proved. No second notice.", notice_target=None, armed_at=None)
    owner = dict(stage="production", run=record["run"], attempt="1",
                 target=slot["target"], expiry=slot["cutoff"] + 60)
    # The live check still makes a signed discovery and checks both hosts.
    r.warning.ed25519(r.warning.canonical(owner), key)
    operator = r.warning.Operator(owner, key)
    operator.timing = timing
    save("waiting for safe repair minute")
    while (delay := slot["target"] - timing.now()) > 0:
        time.sleep(min(delay, 5))
    return operator


def authorise(r, record, timing):
    now = timing.now()
    r.windows.repair_slot(r.ENV, now, frozen=timing.slot)
    require(record["repair"]["receipt"] == timing.slot["receipt"], "Approval changed.")
    r.windows.actual(timing.slot, now)
    r.windows.actual(timing.slot, timing.now(latest=True))


def read_quiet(r, record, *, login=None, deadline=None):
    proof = record["repair"]
    result = r.read_site(record["app"], proof["current"]["machine"],
                         r.bound(record), last=True, named=True, exclusive=True,
                         **({"repair_login": login} if login else {}),
                         **({"deadline": deadline} if deadline is not None else {}))
    proof["writers_checked"] = r.now().isoformat()
    return result


def no_competing_backup(rows):
    require(not any(row["type"] != "full" and row["status"] == "pending" for row in rows.values()),
            "Another backup is in progress.")


def test_copy(r, record):
    backup = record["backup"]
    volume = r.test_volume()
    require(volume == backup["volume"], "Test volume changed.")
    url = r.API + "/apps/intevia-test-db/volumes/" + volume + "/snapshots"
    rows = r.api(url, "TEST_SNAPSHOT_TOKEN")
    require(type(rows) is list and all(row.get("status") == "created" for row in rows)
            and len({row["id"] for row in rows}) == len(rows)
            and any(row["id"] == backup["id"] and row["created_at"] == backup["created_at"] for row in rows),
            "Test snapshot missing, busy or uncertain.")
