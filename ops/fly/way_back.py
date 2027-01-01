"""Governor-only hold and single-use opening on the previous Fly image."""
import hashlib, json, os, re, signal, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ops.fly import release as r, warning as w
from ops.fly.release import need

env = os.environ
NUMBER = r"[1-9][0-9]{0,19}"
# The one place that says which of Fly's roles the login of an opening is given (question 6 of return 805). Writer is
# the least of Fly's three that can add a row. The database's own rule, and not this role, says who may write an opening.
OPENING_ROLE = "writer"
LAST_LINE = r"(0|[1-9][0-9]{0,17}) ([0-9a-f]{64}|-)"
ANSWERS = (("backup", "Do the full backup record, closure and migration history agree?"),
           ("record", "Does the record read exactly as it did before the release?"),
           ("removals", "Is the last removal the one that the release wrote down, and the last line of the off-site list?"))
SHUT = " The restored database stays shut."


def request():
    q = json.loads(env["REQUEST"])
    stage = q["stage"]
    need(stage in ("production", "test") and stage == r.STAGE, "Wrong recovery stage.")
    r.dispatch(w.PROMOTE if stage == "production" else w.REHEARSE)
    need(re.fullmatch("(hold|open)-(code|data)|try-login", q["action"]), "Choose hold or open and one return.")
    need(stage != "test" or not q["action"].endswith("data"), "Restored test database unavailable until C1-1335.")
    q["hold_run"] = q.get("hold_run") or ""
    q["last_removal"] = (q.get("last_removal") or "").strip()
    if q["action"] == "try-login":
        need(stage == "production" and not q["hold_run"], "The trial of the opening's login is for Production, and needs no hold.")
        r.check_head()
        return q
    need(not q["last_removal"] or q["action"] == "open-data", "The last line of the off-site list belongs to open-data alone.")
    need(q["action"] != "open-data" or re.fullmatch(LAST_LINE, q["last_removal"]),
         "Give last_removal: the number and the mark of the last line of the newest list of removals in the off-site store, "
         "with one space between them. Where that list has no line, give: 0 -")
    need(re.fullmatch(NUMBER, q["release_run"]) and
         re.fullmatch(NUMBER if q["action"].startswith("open") else "", q["hold_run"]), "Check release and hold IDs.")
    r.check_head()
    return q


# How GitHub ends a run that was stopped part way.
STOPPED_EARLY = ("cancelled", "timed_out")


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
    # A cancelled or timed-out release is taken no more easily than a failed one: execute holds its record to
    # the same check.
    need(run["conclusion"] == "success" or (kind == "release" and run["conclusion"] in ("failure", *STOPPED_EARLY)),
         "Unconfirmed " + kind + " run.")
    file = Path(env["RUNNER_TEMP"]) / kind / ("way-back.json" if hold else "release.json")
    need(file.is_file() and not file.is_symlink(), f"Missing or expired {kind} record. Retention is 90 days.")
    need(file.stat().st_size < r.RECORD_BYTES,
         f"The {kind} record is too large to read ({r.RECORD_BYTES} bytes or more). Keep the site as it is.")
    raw = file.read_bytes()
    item = json.loads(raw)
    need(item.get("stage") == stage, f"Wrong stage for {kind} record.")
    need(item["run"] == ident and item["commit"] == run["head_sha"]
         and item["actor_id"] == run["actor"]["id"], "Mismatched " + kind + " receipt.")
    item["run_conclusion"] = run["conclusion"]  # From GitHub, never from the file.
    return item, hashlib.sha256(raw).hexdigest()


def cleaned(release, record, route="code"):
    """Return true without a fresh look if no login creation was attempted or cleanup was verified.
    Otherwise require a matching Machine name and release app, a recorded ID or unconfirmed creation,
    and an absent login. For the same database, sent, machine_hold and migration_exit must all be absent.
    The restored route allows those keys. Return false for insufficient record evidence.
    On the fresh-check path require two empty lists. Any Machine stops the return and lookup errors propagate."""
    if not release.get("creation_attempt") or release.get("cleanup_verified"):
        return True
    name = "migration-" + release["run"]
    never_confirmed = release.get("creation_unconfirmed") == name and "machine_id" not in release
    if not (release.get("machine_name") == name and (never_confirmed or release.get("machine_id"))
            and release.get("absent") and release.get("release_app") == r.RELEASE
            and (route == "data" or not any(k in release for k in ("sent", "machine_hold", "migration_exit")))):
        return False
    record["phase"] = "looking for the release Machine"
    names = [m["name"] for m in r.ended(r.CALL_SECONDS, r.machines)]
    if not names:  # One empty list can be wrong: look again after a pause.
        time.sleep(2)
        names = [m["name"] for m in r.ended(r.CALL_SECONDS, r.machines)]
    need(name not in names, f"The release Machine {name} was made after all and is still there. It was never started. "
                            "It must be removed before the way back." if never_confirmed else
         f"The release Machine {name} is still there. It was held for inspection, or its removal was not confirmed. Keep "
         "what it says of the migration, then remove it before the way back." if release.get("sent") else
         f"The release Machine {name} is still there. No login was sent to it. It must be removed before the way back.")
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
            need(live == history, "The database has changed since the previous version. Repair it forward with a new release. "
                 "Do not use a restored copy here: it stays shut, but for the release's own backup by four proofs (part B). "
                 "Read ops/backup/IF_THE_SITE_IS_A_COPY.md.")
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


def whole(found):
    return all(found.get(key) == "yes" for key, _ in ANSWERS)


def sent(app, machine, program, given, label, *, once=False):
    # Send one small program to the website's Machine with what it is given, and give back the one line that it says.
    # ``once`` is for a program that may write: it is never sent a second time by this function.
    payload = b"GIVEN = " + repr(json.dumps(given)).encode() + b"\n" + Path(__file__).with_name(program).read_bytes()
    args = ["ssh", "console", "--app", app, "--machine", machine, "--pty=false", "-C", "/usr/local/bin/python -"]
    try:
        raw = r.cli(args, "FLY_API_TOKEN", payload, timeout=60) if once else r.console_read(args, "FLY_API_TOKEN", payload)
        said = [line[len(label):] for line in raw.decode("ascii", "replace").splitlines() if line.startswith(label)]
        return json.loads(said[0]) if len(said) == 1 else None
    except (Exception, SystemExit):
        return None  # Nothing of the failure is passed on: it could hold what was sent.


def three_answers(q, record, release, machine, selected, note):
    number, mark = q["last_removal"].split()
    kept = ("backup", "predecessor", "live_requested", "reopened", "closed", "site", "judge_before", "record_before",
            "removal_at_closing")
    given = dict(app=record["app"], host=selected.host, backup=record["backup"],
                 history=dict(count=note["count"], sha256=note["sha256"]), offsite=[int(number), "" if mark == "-" else mark],
                 record={key: release[key] for key in kept if key in release})
    found = sent(record["app"], machine, "opening_read.py", given, "INTEVIA opening answers: ")
    need(isinstance(found, dict) and all(isinstance(found.get(key), str) and found[key] for key, _ in ANSWERS)
         and isinstance(found.get("removal"), list) and len(found["removal"]) == 2
         and (not whole(found) or isinstance(found.get("reading"), dict)),
         "The three answers could not be read on the restored database." + SHUT)
    # The record includes the duration of each read. Compare all evidence, excluding elapsed time.
    if isinstance(found.get("reading"), dict):
        found["reading"].pop("seconds", None)
    return {key: found[key] for key in ("backup", "record", "removals", "reading", "removal")}


def show(record, found):
    lines = ["## The three answers, before the restored database may open", ""]
    lines += [f"{n}. {asked} **{found[key]}**" for n, (key, asked) in enumerate(ANSWERS, 1)]
    lines += ["", f"Release {record['release_run']}, backup {record['backup']}, from {record['source']} to {record['database_target']}. "
              f"The last removal there has the number {found['removal'][0]}.", "",
              "**All three are yes. The job \"Open the restored database\" now waits for your approval. "
              "Approve only after you confirm that Fly restored this copy from this backup (B3–B5) and check these answers.**"
              if whole(found) else "**Not all three are yes. The restored database stays shut, and nothing opens it.**"]
    print("WAY BACK", *lines, sep="\n", flush=True)
    try:
        with open(env["GITHUB_STEP_SUMMARY"], "a") as page:
            page.write("\n".join(lines) + "\n")
    except (KeyError, OSError):
        need(False, "The three answers could not be put on the run's page." + SHUT)


def answered(record, rh):
    # The record of this run's first job, which asked the three answers. Its own run, its own release, and not old.
    file = Path(env["RUNNER_TEMP"]) / "answered" / "way-back.json"
    need(file.is_file() and not file.is_symlink() and file.stat().st_size < r.RECORD_BYTES, "The first job of this run left no record." + SHUT)
    first = json.loads(file.read_bytes())
    need(first.get("result") == "answered" and first.get("run") == record["run"] and first.get("commit") == record["commit"]
         and first.get("actor_id") == record["actor_id"] and first.get("release") == rh and first.get("route") == "data"
         and first.get("hold") == record["hold"] and isinstance(first.get("answers"), dict) and whole(first["answers"])
         and 0 <= time.time() - first.get("answered_at", 0) <= 3600,
         "The three answers of this run's first job are missing, old, or not all yes." + SHUT)
    asked = r.github("/actions/runs/" + record["run"] + "/approvals")
    # GitHub must have asked twice in this run: once for each job. One approval alone means that it did not hold this job.
    need(isinstance(asked, list) and len(asked) >= 2 and all(
        isinstance(one, dict) and one.get("state") == "approved" and str((one.get("user") or {}).get("id")) == env["HG_ID"]
        and [place.get("name") for place in one.get("environments") or []] == ["fly-production"] for one in asked),
        "GitHub does not show a second approval by the Human Governor for this run." + SHUT)
    return first


def make_login(record, cluster, name):
    rows = r.asked_again(lambda: r.accounts(record, cluster=cluster))
    need(not [n for n in rows if n.startswith(("opening_", "migrate_"))], "A login of an opening or of a release is already there." + SHUT)
    record.setdefault("logins", []).append(cluster)
    r.users(record, "create", "-u", name, "-r", OPENING_ROLE, cluster=cluster)
    result = json.loads(r.users(record, "rotate-password", "-u", name, "--yes", "--json", cluster=cluster))
    password = result.get("password") or result.get("Password")
    need(isinstance(password, str) and password.strip(), "The login of the opening is unconfirmed." + SHUT)
    return password


def drop_login(record, cluster, name):
    # Delete the login, and see it gone in two looks that follow each other.
    unseen = 0
    for _ in range(4):
        try:
            if not unseen:
                try:
                    r.users(record, "delete", "-u", name, "--yes", cluster=cluster)
                except subprocess.CalledProcessError:
                    pass  # A lost answer can leave a login that is already gone. The looks decide.
            unseen = unseen + 1 if name not in r.accounts(record, cluster=cluster) else 0
            if unseen == 2:
                return True
        except (Exception, SystemExit):
            unseen = 0
        time.sleep(3)
    return False


def with_logins(record, clusters, work):
    # Make the login of this one run on each cluster, do the work, and drop every login whatever happened.
    name, passwords = "opening_" + record["run"], {}
    try:
        for cluster in clusters:
            passwords[cluster] = make_login(record, cluster, name)
        return work(name, passwords)
    finally:
        passwords.clear()
        gone, cancelled = [], False
        for cluster in record.get("logins", []):
            try:
                gone.append(drop_login(record, cluster, name))
            except KeyboardInterrupt:
                # The signal handler has masked further cancellations. Finish both cleanups, never deploy.
                cancelled = True
                gone.append(drop_login(record, cluster, name))
        record["logins_gone"] = all(gone)
        need(all(gone), "URGENT. The login " + name + " is not proved gone. Delete it on both clusters before anything else." + SHUT)
        if cancelled:
            raise KeyboardInterrupt


def open_by_proofs(q, record, release, first, source, selected, save):
    app, machine = record["app"], first["generation"][0]
    save("asking the three answers again")
    again = three_answers(q, record, release, machine, selected, release["predecessor"])
    need(again == first["answers"], "The three answers are no longer those that were approved." + SHUT)
    run, note = record["run"], release["predecessor"]
    rows = dict(before=[note["count"], note["sha256"]],
                opening=dict(release_run=str(release["run"]), backup=record["backup"], from_home=source.binding, home=selected.binding,
                             reading={key: again["reading"][key] for key in ("form", "fingerprint", "chains", "entries", "words")},
                             removal=again["removal"], approved_by=record["actor_id"], approval_run=run),
                leaving=dict(release_run=str(release["run"]), from_home=source.binding, home=selected.binding, approval_run=run))

    def work(name, passwords):
        def ask(target, act, times=1):
            said = None
            for _ in range(times):  # Only a row that is written once whoever asks twice is asked for a second time.
                said = sent(app, machine, "opening_write.py", dict(rows, act=act, login=name, password=passwords[target.cluster],
                            host=target.host, here=target.binding), "INTEVIA opening write: ", once=True)
                if said not in (None, "not known"):
                    break
            return said
        save("trying the login on both databases")
        for target in (source, selected):
            trial = ask(target, "try")
            need(trial == "refused by the rule" or (target == source and trial == "left before"),
                 "The login of the opening could not be tried on " + target.binding + "." + SHUT)
        said = ask(selected, "rehearse")
        need(said == "taken", "The rehearsal was not confirmed. Check any earlier attempt." + SHUT
             + (" " + said if isinstance(said, str) and said.startswith("SITE_OPENING: ") else ""))
        save("marking the old database as left")
        said = ask(source, "leave", 2)
        need(said in ("left", "left before"), "The departure is unconfirmed. The old database may already be marked as left. Do not restore again (capture ARB2)." + SHUT
             + (" " + said if isinstance(said, str) and said.startswith("SITE_OPENING: ") else ""))
        record["left"] = source.binding
        save("writing the opening")
        said = ask(selected, "open", 2)
        need(said in ("opened", "opened before"), "The old database is marked as left, and the opening is unconfirmed. The website is still in check mode. "
             "Do not restore again. Send this page to the Vision Chamber."
             + (" " + said if isinstance(said, str) and said.startswith("SITE_OPENING: ") else ""))
        record["opening_written"] = selected.binding

    with_logins(record, (source.cluster, selected.cluster), work)
    save("opening written, logins gone")


def try_login(record):
    # Before the evening: can a login of OPENING_ROLE add a row to the table of openings? Asked of the database that is
    # approved now, with a row that it is sure to refuse, in a transaction that is taken back. Nothing is changed.
    app, selected = r.PROD, r.approved()
    record.update(app=app, database_target=selected.binding, errors=[], phase="trying the login of an opening")
    need(env.get("T2_ISOLATION_PROVED") == "yes", "Check isolation.")
    rows = r.fleet(app)
    need(len(rows) == 1, "Cannot prove a single website Machine.")
    r.serving_target(rows[0], selected, legacy=True)
    record["digest"] = rows[0]["image_ref"]["digest"]

    def work(name, passwords):
        return sent(app, rows[0]["id"], "opening_write.py", dict(act="try", login=name, password=passwords[selected.cluster],
                    host=selected.host, here=selected.binding), "INTEVIA opening write: ", once=True)

    said = with_logins(record, (selected.cluster,), work)
    record.update(said=said if isinstance(said, str) else "no answer", role=OPENING_ROLE)
    need(said == "refused by the rule", f"A login with Fly's role {OPENING_ROLE} could not add a row to the table of openings "
         f"({record['said']}). Nothing was changed, and the login is gone.")
    print(f"WAY BACK A login with Fly's role {OPENING_ROLE} can add a row to the table of openings. The row was refused "
          "by the rule, as it must be, and nothing was kept. The login is gone.", flush=True)
    record.update(result="tried")


def execute(q, record, second=False):
    if q["action"] == "try-login":
        return try_login(record)
    stage, route = q["stage"], q["action"].split("-")[1]
    need(not second or q["action"] == "open-data", "Only a restored database is opened by a second approval.")
    app, config = (r.PROD, "fly.production.toml") if stage == "production" else (r.TEST, "fly.toml")
    need(env.get("T2_ISOLATION_PROVED") == "yes" and env.get("WARNING_SIGNING_KEY"), "Check isolation and warning key.")
    need(stage != "test" or not any(env.get(k) for k in ("MPG_CLUSTER_ID", "MPG_USERS_TOKEN")), "Production grant on test.")
    key = env.pop("WARNING_SIGNING_KEY")
    record.update(app=app, login="migrate_"+record["run"], rehearsal=stage == "test", errors=[],
                  release_run=q["release_run"], hold=q["hold_run"], phase="reading release evidence")
    release, rh = evidence("release", q["release_run"], stage)
    proof = release.get("repair")
    if release.get("repair_requested") or proof is not None:
        need(isinstance(proof, dict) and proof.get("source_verified") is True
             and proof.get("source") == release["repair_requested"]
             and re.fullmatch(NUMBER, proof["source"]) and re.fullmatch("[a-f0-9]{64}", proof["receipt"])
             and proof["observations"] >= 2 and "lost_at" not in proof
             and release["site"] in ("closed", "reopened"), "Unconfirmed repair. Inspect both addresses.")
        if "live_requested" in release:
            need(route == "code" and release["site"] == "reopened" and proof.get("verified_live")
                 and release.get("result") == "complete" and release["run_conclusion"] == "success",
                 "A live opening was requested. Preserve possible writes and inspect.")
        else:
            need(release["site"] == "closed", "Unconfirmed repair state.")
        record["repair_source"] = proof["source"]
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
    need(cleaned(release, record, route), "Release, image or cleanup differs." if release.get("run_conclusion") not in STOPPED_EARLY else
         "The release was cancelled or timed out, and its record does not show that its Machine and its login are gone.")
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
        need(not release.get("stopped_on_purpose"), "This release was stopped on purpose after its changes were final. "
             "The older version must not open on that database. Use hold-data: part B.")
        need(source == selected, "Code-only return requires the recorded database.")
        check_only = stage == "production" and (release.get("slot") or {}).get("kind") == "code"
        if "sent" in release and not check_only:
            exit_code = release.get("migration_exit")
            need(type(exit_code) is int and exit_code == 0,
                 "Migration end unproved. Do not reopen on this database. Review recovery or repair forward.")
            # ACN2 covers a failed release even when its migration itself exited cleanly.
            need(stage != "production" or (release.get("run_conclusion") == "success" and release.get("result") == "complete"),
                 "Production release did not finish after migration input. Use hold-data and restore the pre-release backup.")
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

    allowed = {release["digest"], old}
    if proof:
        binding["repair_source"] = proof["source"]
        if "live_requested" not in release:
            allowed.add(proof["current"]["image"])
    if q["hold_run"]:
        record["phase"] = "checking the hold receipt"
        held, _ = evidence("hold", q["hold_run"], stage)
        need(held["result"] == "held" and held["app"] == app and held["actor_id"] == record["actor_id"]
             and all(held[k] == v for k, v in binding.items()) and held["mode"] in ("closed", "check")
             and held["digest"] in allowed and 0 <= time.time()-held["held_at"] <= 3600,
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
        if proof and "live_requested" not in release:
            need(mode in ("closed", "check") and r.repair.stamp(rows[0]) == proof["current"],
                 "Repair generation changed. Inspect before recovery.")
        elif proof:
            need(mode == "live", "Cannot prove the previously opened site.")
        need(mode in ("live", "closed", "check") and (digest == release["digest"] or (mode != "live" and digest in allowed)),
             "Unexpected serving mode or image.")
        need(mode != "live" or selected == source, "Hold the live source before approving a restore.")
        on_copy = mode == "check" and digest == old and rows[0]["config"]["env"].get(r.db.APPROVAL) == selected.binding
        current = selected if on_copy else source
        record.update(digest=digest, serving=current.binding)
        mode, generation = close(record, mode, digest, config, current, save, key, history)
        if proof and "live_requested" not in release:
            need(generation == [proof["current"]["machine"], proof["current"]["instance"]],
                 "Repair generation changed during hold.")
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
    # A restored database opens by four proofs (step B8a). The first job puts the older version on it, closed, and asks
    # the three answers. The second job, after his own approval, finds it there and goes on from the check.
    first = answered(record, rh) if route == "data" and second else None
    if first:
        need(first["database_target"] == selected.binding and first["digest"] == old and len(first["generation"]) == 2,
             "The first job left another database or version than this one." + SHUT)
        previous = (old, "check", selected, first["generation"])
        record.update(generation=first["generation"])
    for mode in ("check", "live"):
        if first and mode == "check":
            continue
        r.check_blockers(record, check_branch=True)
        observe(app, *previous)
        record["site"] = "closed"
        if mode == "live":
            # Read the checked generation after the final blocker checks, before the hold expiry check.
            need(r.read_site(app, previous[-1][0], selected, row) == dict(history, target=selected.binding),
                 "Migration history changed. Do not open.")
        if proof:
            reading = r.read_site(app, previous[-1][0], previous[2], last=True, named=True, exclusive=True)
            if route == "code":
                need(reading.get("schema_sha256") and reading.get("repair_sha256") and all(reading[k] == note.get(k) for k in
                     ("names", "ordered_sha256", "sha256", "count", "target", "schema_sha256", "repair_sha256")),
                     "Database changed after repair. Do not open the older version.")
            observe(app, *previous)
        if first:
            # The rows are written only where the site can still be opened inside the hold's hour.
            need(0 <= time.time()-held["held_at"] <= 3000, "Too little of the hold's hour is left. Nothing was written. "
                 "Hold again (B7), then open again (B8).")
            open_by_proofs(q, record, release, first, source, selected, save)
        need(0 <= time.time()-held["held_at"] <= 3600, "Hold expired. Hold again.")
        need(r.deploy(record, save, config, old, mode, op) == head, "Wrong previous schema head.")
        seen, generation, _ = observe(app, old, mode, selected)
        need(seen == head and generation != previous[-1], "Image generation or old head unconfirmed.")
        record["generation"] = generation
        if mode == "live":
            need(r.read_site(app, generation[0], selected, row) == dict(history, target=selected.binding),
                 "Migration history changed after live deployment.")
        previous = (old, mode, selected, generation)
        if route == "data" and not second:
            need(r.read_site(app, generation[0], selected, row) == dict(history, target=selected.binding),
                 "This is not the list of migrations from before the release, or the known row is not there." + SHUT)
            found = three_answers(q, record, release, generation[0], selected, note)
            record.update(answers=found, answered_at=time.time(), mode="check", serving=selected.binding, result="answered")
            show(record, found)
            need(whole(found), "Not all three answers are yes." + SHUT + " " + " ".join(
                found[key] for key, _ in ANSWERS if found[key] != "yes"))
            return
    observe(app, *previous)
    record.update(result="opened")


def main():
    record = dict(site="before", stage=r.STAGE, run=env["GITHUB_RUN_ID"], commit=env["GITHUB_SHA"],
                  actor_id=int(env["GITHUB_ACTOR_ID"]), started=r.now().isoformat())
    try:
        q = request()
        if sys.argv[1:] == ["validate"]:
            return
        need(sys.argv[1:] in (["run"], ["open"]), "Unknown way-back command.")
        execute(q, record, second=sys.argv[1:] == ["open"])
        record["finished"] = r.now().isoformat()
        if record["result"] == "opened":
            # The key of the stop on purpose (capture AQX). Left set, it holds every other release back before it begins.
            record["prove_way_back_commit"] = "still set" if env.get("PROVE_WAY_BACK_COMMIT", "").strip() else "not set"
            print("WAY BACK PROVE_WAY_BACK_COMMIT is " + record["prove_way_back_commit"] + "." + (
                " Delete it now. Until it is gone, every release but the one that it names refuses to begin."
                if record["prove_way_back_commit"] == "still set" else ""), flush=True)
        (r.RECORD.parent/"way-back.json").write_bytes(w.canonical(record))
        print("WAY BACK", record["result"], record["run"], record.get("digest", ""), record.get("database_target", ""), record.get("backup", ""))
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
