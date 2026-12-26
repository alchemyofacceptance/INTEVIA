"""Governor-only hold and single-use opening on the previous Fly image."""
import hashlib, json, os, re, signal, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ops.fly import release as r, warning as w
from ops.fly.release import need

env = os.environ
NUMBER = r"[1-9][0-9]{0,19}"


def request():
    q = json.loads(env["REQUEST"])
    stage = q["stage"]
    need(stage in ("production", "test") and stage == r.STAGE, "Wrong recovery stage.")
    r.dispatch(w.PROMOTE if stage == "production" else w.REHEARSE)
    need(re.fullmatch("(hold|open)-(code|data)", q["action"]), "Choose hold or open and one return.")
    need(stage != "test" or not q["action"].endswith("data"), "Restored test database unavailable until C1-1335.")
    q["hold_run"] = q.get("hold_run") or ""
    need(re.fullmatch(NUMBER, q["release_run"]) and
         re.fullmatch(NUMBER if q["action"].startswith("open") else "", q["hold_run"]), "Check release and hold IDs.")
    r.check_head()
    return q


def evidence(kind, ident, stage):
    run = r.github("/actions/runs/" + ident)
    hold = kind == "hold"
    path = ".github/workflows/way-back.yml" if hold else r.WORKFLOW
    manual = hold or stage == "production"
    need(str(run["id"]) == ident and run["path"] == path and run["run_attempt"] == 1
         and run["head_repository"]["full_name"] == env["GITHUB_REPOSITORY"]
         and run["head_branch"] == "fly-trial" and run["status"] == "completed"
         and run["event"] == ("workflow_dispatch" if manual else "push")
         and (not manual or str(run["actor"]["id"]) == env["HG_ID"]), "Wrong source run for " + kind + ".")
    if hold:
        need(run["run_number"] + 1 == int(env["GITHUB_RUN_NUMBER"]) and run["head_sha"] == env["GITHUB_SHA"],
             "Stale or reused hold. Only the next dispatch can open.")
    # A cancelled release is taken no more easily than a failed one: execute holds its record to the same check.
    need(run["conclusion"] == "success" or (kind == "release" and run["conclusion"] in ("failure", "cancelled")),
         "Unconfirmed " + kind + " run.")
    file = Path(env["RUNNER_TEMP"]) / kind / ("way-back.json" if hold else "release.json")
    need(file.is_file() and not file.is_symlink() and file.stat().st_size < 8192,
         f"Missing or expired {kind} record. Retention is 90 days.")
    raw = file.read_bytes()
    item = json.loads(raw)
    need(item["stage"] == stage and item["run"] == ident and item["commit"] == run["head_sha"]
         and item["actor_id"] == run["actor"]["id"], "Mismatched " + kind + " receipt.")
    item["run_conclusion"] = run["conclusion"]  # From GitHub, never from the file.
    return item, hashlib.sha256(raw).hexdigest()


def cleaned(release, record):
    """Is the stopped release's Machine gone, and its login with it? The record says so itself ("release cleanup
    verified"), or there was nothing to clean. One other record is taken: Fly never confirmed making the Machine,
    and closing down found none. That record cannot be sure, so the release app is looked at afresh, now. Nobody
    types an assurance. The login must be proved gone, and nothing may ever have been sent."""
    if not release.get("creation_attempt") or release.get("cleanup_verified"):
        return True
    name = "migration-" + release["run"]
    if not (release.get("creation_unconfirmed") == release.get("machine_name") == name and release.get("absent")
            and release.get("release_app") == r.RELEASE
            and not any(k in release for k in ("machine_id", "sent", "machine_hold", "migration_exit"))):
        return False
    record["phase"] = "looking for the release Machine"
    names = [m["name"] for m in r.ended(r.CALL_SECONDS, r.machines)]
    need(name not in names, f"The release Machine {name} was made after all and is still there. It was never started. "
                            "It must be removed before the way back.")
    need(not names, "Another release Machine is there. Inspect it before the way back.")
    print("WAY BACK No release Machine is there. Fly was asked just now.", flush=True)
    return True


def observe(app, digest, mode, selected, generation=None):
    head, seen = r.healthy(app, digest, mode)
    end = time.monotonic() + 20
    if mode != "live":
        w.pages(r.STAGE, end)
    need(seen == w.machine(app, digest, mode, end) and (not generation or list(seen) == generation),
         "Website generation changed. Inspect both addresses.")
    rows = w.inventory(app, end)
    need(len(rows) == 1 and (rows[0]["id"], rows[0]["instance_id"]) == seen, "Website changed during inspection.")
    r.serving_target(rows[0], selected, legacy=True)
    return head, list(seen), rows[0]


def close(record, mode, digest, config, selected, save, key, history):
    app = record["app"]
    clock = r.Timing(record)
    _, generation, current = observe(app, digest, mode, selected)
    if mode != "live":
        minute = int(clock.now()//60)*60
        record.update(boot=None, owner=dict(stage=r.STAGE, run=record["run"], attempt="1",
                      target=minute, expiry=minute+360))
        return mode, generation
    if record["route"] == "code":
        try:
            live = r.read_site(app, generation[0], selected)
        except SystemExit as error:
            print("WAY BACK", error, "Holding anyway. The check before opening is still required.", flush=True)
        else:
            need(live == history, "The database has changed since the previous version. Use the restored return or repair forward.")
    owner, audience = w.plan(r.STAGE, record["commit"], digest)
    need(audience == "live", "Wrong warning audience or window.")
    record.update(arming=True, warning_owner=owner, generation=generation)
    r.RECORD.write_bytes(w.canonical(record))
    try:
        op = w.arm(record, key, current)
        op.timing = None
        need(owner == op.owner, "Warning plan changed.")
        need(clock.now() <= owner["target"]-1020, "Warning read-back too late. Do not close.")
        w.wait(op, clock.now)
        r.check_blockers(record, check_branch=True)
        observe(app, digest, mode, selected, generation)

        def authorise():
            need(owner["target"] <= clock.now(latest=True) < owner["expiry"]-60, "Warning slot ended.")
        op.authorise = authorise
        w.final_check(op, record)
        need(w.machine(app, digest, mode, min(op.close_by, time.monotonic()+10)) == tuple(generation),
             "Serving generation changed at closure.")
        r.deploy(record, save, config, digest, "closed", op)
        w.save(owner, op.boot, "closed")
    except BaseException:
        r.clear_before(record, key)
        if record.get("clearance") == "unconfirmed":
            print("WAY BACK Warning withdrawal unconfirmed. Inspect both addresses.", flush=True)
        raise
    record.update(boot=op.boot, owner=owner)
    return "closed", observe(app, digest, "closed", selected)[1]


def execute(q, record):
    stage, route = q["stage"], q["action"].split("-")[1]
    app, config = (r.PROD, "fly.production.toml") if stage == "production" else (r.TEST, "fly.toml")
    need(env.get("T2_ISOLATION_PROVED") == "yes" and env.get("WARNING_SIGNING_KEY"), "Check isolation and warning key.")
    need(stage != "test" or not any(env.get(k) for k in ("MPG_CLUSTER_ID", "MPG_USERS_TOKEN")), "Production grant on test.")
    key = env.pop("WARNING_SIGNING_KEY")
    record.update(app=app, login="migrate_"+record["run"], rehearsal=stage == "test", errors=[],
                  release_run=q["release_run"], hold=q["hold_run"], phase="reading release evidence")
    release, rh = evidence("release", q["release_run"], stage)
    note = release.get("predecessor")
    need(note != "initial", "First release. There is no previous image to restore.")
    need(isinstance(note, dict) and type(note.get("count")) is int and note["count"] > 0
         and re.fullmatch("[a-f0-9]{64}", note.get("sha256", "")), "Missing predecessor evidence.")
    history = {k: note[k] for k in ("target", "count", "sha256")}
    old, head = note["digest"], note["schema_head"]
    source, selected = r.db.target(stage, note["target"]), r.approved()
    need(release["app"] == app and release["database_target"] == source.binding
         and re.fullmatch(r.DIGEST, old) and re.fullmatch(r.HEAD, head) and re.fullmatch(r.DIGEST, release["digest"])
         and (stage == "test" or release["previous_digest"] == old), "Release, image or cleanup differs.")
    need(cleaned(release, record), "Release, image or cleanup differs." if release.get("run_conclusion") != "cancelled" else
         "The release was cancelled, and its record does not show that its Machine and its login are gone.")
    row = ""
    if route == "data":
        row = env.get("WAY_BACK_ROW", "")
        need(re.fullmatch(r"[a-z][a-z0-9_]{0,62} [a-z][a-z0-9_]{0,62} [0-9]{1,19} [a-z][a-z0-9_]{0,62} [0-9]{1,19}", row),
             "Set WAY_BACK_ROW to table key number field value for a restored return.")
        b = release.get("backup") or {}
        need(b.get("type") == "full" and re.fullmatch(r.SAFE, b["id"]) and r.measured(b)
             and b["cluster"] == release["cluster"] == release["restore_original_id"] == source.cluster
             and r.timed(release["backup_verified_at"]) and r.stamp(b["accepted_at"]) < r.stamp(b["started_at"]),
             "Wrong named full backup or source.")
        record["backup"] = b["id"]
        need(not q["hold_run"] or source != selected, "Approve a different restored cluster before opening.")
    else:
        need(source == selected, "Code-only return requires the recorded database.")
    binding = dict(release=rh, previous=old, route=route, source=source.binding, database_target=selected.binding)
    record.update(binding, phase="checking configuration")
    parsed = r.configuration(config)
    need(parsed.get("app") == app, "Wrong stage configuration.")
    r.reviewed(parsed, source)

    def save(phase):
        record["phase"] = phase
        (r.RECORD.parent/"failed.json").write_bytes(w.canonical(dict(record, result="interrupted")))
        print("WAY BACK", phase, flush=True)
        if phase == "deploying live":
            print("WAY BACK If interrupted now, live is uncertain. Inspect immediately. Never repeat.", flush=True)

    if q["hold_run"]:
        record["phase"] = "checking the hold receipt"
        held, _ = evidence("hold", q["hold_run"], stage)
        need(held["result"] == "held" and held["app"] == app and held["actor_id"] == record["actor_id"]
             and all(held[k] == v for k, v in binding.items()) and held["mode"] in ("closed", "check")
             and held["digest"] in (release["digest"], old) and 0 <= time.time()-held["held_at"] <= 3600,
             "Wrong or stale hold. Hold again.")
        need(held["owner"]["run"] == held["run"] and held["owner"]["stage"] == stage
             and held["owner"]["attempt"] == "1" and len(held["generation"]) == 2
             and all(held["generation"]) and (held["boot"] is None or held["warning_seconds"] >= 900),
             "Hold warning or Machine evidence differs.")
    save("checking stage access and writer isolation")
    r.check_addresses(stage)
    r.check_blockers(record, check_branch=True)
    save("checking previous image availability")
    r.command([str(r.RECORD.parent/"flyctl"), "auth", "docker"], fly=True)
    r.command(["docker", "pull", r.IMAGE+"@"+old])
    save("checking serving generation")
    if not q["hold_run"]:
        rows = r.fleet(app)
        need(len(rows) == 1, "Cannot prove a single website Machine.")
        mode, digest = rows[0]["config"]["env"]["INTEVIA_MODE"], rows[0]["image_ref"]["digest"]
        need(mode in ("live", "closed", "check") and (digest == release["digest"] or (mode != "live" and digest == old)),
             "Unexpected serving mode or image.")
        need(mode != "live" or selected == source, "Hold the live source before approving a restore.")
        on_copy = mode == "check" and digest == old and rows[0]["config"]["env"].get(r.db.APPROVAL) == selected.binding
        current = selected if on_copy else source
        record.update(digest=digest, serving=current.binding)
        mode, generation = close(record, mode, digest, config, current, save, key, history)
        record.update(mode=mode, generation=generation, held_at=time.time(), result="held", site="closed")
        return
    current = r.db.target(stage, held["serving"])
    need(current == source or (current == selected and held["mode"] == "check" and held["digest"] == old),
         "Held database differs.")
    previous = (held["digest"], held["mode"], current, held["generation"])
    record.update(digest=old, generation=held["generation"])
    if selected != source:
        text = Path(config).read_text()
        need(text.count(source.host) == 1, "Check the original database host.")
        config = "way-back.toml"
        Path(config).write_text(text.replace(source.host, selected.host))
        r.reviewed(r.configuration(config), selected)
    op = w.Operator(held["owner"], key, held["boot"])
    op.timing = None
    for mode in ("check", "live"):
        r.check_blockers(record, check_branch=True)
        observe(app, *previous)
        record["site"] = "closed"
        need(0 <= time.time()-held["held_at"] <= 3600, "Hold expired. Hold again.")
        need(r.deploy(record, save, config, old, mode, op) == head, "Wrong previous schema head.")
        seen, generation, _ = observe(app, old, mode, selected)
        need(seen == head and generation != previous[-1], "Image generation or old head unconfirmed.")
        record["generation"] = generation
        need(r.read_site(app, generation[0], selected, row) == dict(history, target=selected.binding),
             "Migration history changed. Do not open.")
        previous = (old, mode, selected, generation)
    observe(app, *previous)
    record.update(result="opened")


def main():
    record = dict(site="before", stage=r.STAGE, run=env["GITHUB_RUN_ID"], commit=env["GITHUB_SHA"],
                  actor_id=int(env["GITHUB_ACTOR_ID"]), started=r.now().isoformat())
    try:
        q = request()
        if sys.argv[1:] == ["validate"]:
            return
        need(sys.argv[1:] == ["run"], "Unknown way-back command.")
        execute(q, record)
        record["finished"] = r.now().isoformat()
        (r.RECORD.parent/"way-back.json").write_bytes(w.canonical(record))
        print("WAY BACK", record["result"], record["run"], record["digest"], record["database_target"], record.get("backup", ""))
    except (Exception, SystemExit, KeyboardInterrupt) as error:
        cause = str(error) if isinstance(error, SystemExit) else type(error).__name__ + " during " + record.get("phase", "validation")
        state = record["site"]
        if state in ("opening", "reopened"):
            cause += " Live result uncertain. Writes may have resumed. Inspect both addresses now. Never retry."
        else:
            cause += " Last state: " + state + ". Stop. Inspect both addresses before further action."
        record.update(result="failed", cause=cause, finished=r.now().isoformat())
        (r.RECORD.parent/"failed.json").write_bytes(w.canonical(record))
        raise SystemExit("WAY BACK STOP " + cause) from None


if __name__ == "__main__":
    def interrupted(*_):
        # A second cancellation signal must not cut short the warning withdrawal.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    main()
