"""One page for a person, and one file for a machine, after a release or a way back that did not end well.

It reads the record that the run left behind. It has no token, calls nothing, and decides nothing. It shows only what
INTEVIA's own code wrote: names, times, states and fixed sentences. A line from Django or the database is never shown."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from intevia.fly_migrate import DATABASE_STOPS, EXITS, OWN, ERRORS, migration_name
from intevia.fly_notice import HOSTS

SHEET = "ops/fly/IF_A_RELEASE_FAILS.md"
UNKNOWN = "Not known"
SAFE = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
RECORD_BYTES = 65536  # release.RECORD_BYTES includes two ordered migration lists.

# Why the Machine was kept, or why there is no reason, in the script's words and in plain ones.
HELD = {"out of memory": "Fly ended the release Machine because it ran out of memory.",
        "no exit event": "The release Machine stopped without a reliable exit record.",
        "log unreadable": "The release Machine's log could not be read.",
        "missing diagnostic after independent exit": "No diagnostic was found for the observed end.",
        "no failure line: timeout or interruption": "No diagnostic was found after the stop request."}


def word(value, pattern=SAFE):
    """Give back the value where it is text and the whole of it fits the pattern, in ASCII. Anything else is None."""
    return value if isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII) else None


def sentence(value):
    """Use only for locally written script text. Return None for non-text, blank or non-printable input.
    Replace a line containing "://" or non-space text on both sides of @ with a withholding notice.
    Otherwise strip surrounding spaces and return at most 500 characters. Never use for Machine output."""
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        return None
    if "://" in value or re.search(r"\S+@\S+", value):
        return "(withheld: it holds an address)"
    return value.strip()[:500]


def when(value):
    """Give back an ISO time in plain words, in UTC. None where it is no time. A time without an offset is taken
    as the local time of the computer that runs this."""
    try:
        moment = datetime.fromisoformat(value).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None
    return moment.strftime("%H:%M:%S UTC on %d %B %Y").replace(" on 0", " on ")


def item(record, key):
    """Give back the part of the record under this key where it is a dict, and an empty dict where it is not."""
    value = record.get(key)
    return value if isinstance(value, dict) else {}


def reason(record):
    """Return diagnostic lines from migration_cause, observed_exit and the recognised error type
    in migration_note. An empty list means these fields contributed no lines. The main failure is separate."""
    lines = []
    cause = record.get("migration_cause")
    if isinstance(cause, str) and cause in HELD:
        lines.append(HELD[cause])
    elif isinstance(cause, str):
        said = OWN.fullmatch(cause)
        if said:
            lines.append(said[1])
    code = record.get("observed_exit")
    if type(code) is int and code in EXITS:
        lines.append(f"{EXITS[code]} (Exit code {code}.)")
    elif code == 1 and type(code) is int:
        lines.append("The exit alone does not show how far it got. (Exit code 1.)")
    elif type(code) is int and code == 0:
        lines.append("A zero exit was seen during cleanup. It does not prove an on-time success.")
    elif type(code) is int and code:
        lines.append(f"The release Machine ended with exit code {code}, which is not one of ours.")
    kind = item(record, "migration_note").get("error")
    if kind not in ERRORS:
        kind = None
    if kind:
        lines.append(f"Type of error: {kind}.")
    if isinstance(cause, str) and cause not in HELD:
        lines.append("Check the release Machine log at Fly for detail. Leave personal data there.")
    return lines


def history(row, target):
    """Whether this is a whole reading of the list of migrations of this very database: a count above 0, a
    fingerprint and the same target. The answer is to be read as yes or no."""
    return (type(row.get("count")) is int and row["count"] > 0 and word(row.get("sha256"), r"[a-f0-9]{64}")
            and word(target, r"test:volume|production:[a-z0-9]{8,32}") and row.get("target") == target)


# The last lines where the second judge of the record did not find it as it was. The site stays closed.
JUDGE_WORDS = {
    "differs": "The record differs from before the release. Keep the site closed. Part B, by the Human Governor's decision.",
    "not read": "The record could not be read. Read it again. Do not restore for this alone. Keep the site closed.",
}


RETURN_REASONS = {
    "judge": "The lineage record differs from before the release.",
    "history": "The recorded list of migrations changed.",
    "late": "The database reading came too late.",
    "unreadable": "The migration list or its database could not be verified.",
    "schema": "The structure or rights of the public database changed.",
    "schema unknown": "The database structure could not be verified.",
    "non-atomic": "A pending migration can commit work in parts.",
    "unknown": "The release could not prove that every pending migration was atomic.",
    "cleanup": "The release Machine or the removal of its login could not be confirmed.",
    "writers": "A Machine, migration session or prepared transaction may still be working.",
    "interrupted": "The release was interrupted.",
    "live": "A live opening was already requested.",
    "closure": "Closure could not be confirmed.",
    "record": "The previous version or the release evidence could not be verified.",
    "window": "The approved release window could not be confirmed.",
    "check": "The older version did not pass its opening checks.",
    "opening": "The older version was asked to open but the answer is uncertain.",
    "final": "The older version opened but the final release checks did not finish.",
}


def return_words(record):
    why = record.get("return_reason")
    site = record.get("site")
    if why == "opened" and site == "reopened" and record.get("older_open") is True:
        text = ("The release failed. The migration list and database structure are unchanged. "
                "The older version is open at both addresses. People can use the site. "
                "Repair the failed release before trying again.")
        if record.get("machine_hold"):
            text += " The stopped release Machine is still held for inspection."
        return text
    cause = RETURN_REASONS.get(why, "The return could not be verified.") if isinstance(why, str) else "The return is unconfirmed."
    if site == "reopened":
        action = "The site was verified open. Check both addresses and report the incident. Do not open it again."
    elif site != "closed" or record.get("live_requested"):
        action = "People may have access. Check both addresses now. Do not try another opening."
    else:
        action = "The site is closed. People cannot use it. Keep it closed and send the evidence for repair."
    return "The release failed. " + cause + " " + action


def migrations(record):
    """Give back what the record tells of the database, as a dict. "touched" is "yes", "no" or "not known".

    It is "no" for a confirmed preflight refusal, where nothing was sent, where a plan check alone was run, or where the list of migrations is
    the same and the command is proved to have ended well. After any other end, the same list is "not known": a
    change can have been made in part. The migration that stopped is taken from the Machine's own note, and is
    never worked out."""
    before, after, note = item(record, "predecessor"), item(record, "database_after"), item(record, "migration_note")
    target = record.get("database_target")
    sent = "sent" in record
    code_only = record.get("stage") == "production" and item(record, "slot").get("kind") == "code"
    complete = type(record.get("migration_exit")) is int and record["migration_exit"] == 0
    last = migration_name(after.get("last")) if history(after, target) else migration_name(note.get("done"))
    stopped = None if not sent or code_only or complete else migration_name(note.get("stopped"))
    code = record.get("observed_exit")
    refused = (type(code) is int and code in DATABASE_STOPS and not complete
               and not record.get("exit_problem") and not record.get("stop_attempt"))
    if record.get("structure_result") == "different":
        touched, words = "yes", "The structure or rights of the public database changed."
    elif record.get("structure_result") == "unreadable":
        touched, words = "not known", "The public schema could not be verified."
    elif record.get("database_unchanged") is True:
        touched, words = "no", "The ordered migration list and the public schema matched."
    elif record.get("history_result") == "different":
        touched, words = "yes", "Yes. The recorded migration history changed."
    elif not sent:
        touched, words = "no", "No release migration input was sent."
    elif refused:
        touched, words = "no", "The database check stopped the release before any migration ran."
    elif code_only:
        touched, words = "no", "No migration was run. This was a plan check only."
    elif not (history(before, target) and history(after, target)):
        touched, words = "not known", "Not known. No verified comparison is available. Treat it as changed."
    elif (after["count"], after["sha256"]) != (before["count"], before["sha256"]):
        touched, words = "yes", "Yes. The recorded migration history changed."
    elif complete:
        touched, words = "no", "No change in recorded migration history. The migration command succeeded."
    else:
        touched, words = "not known", ("Not known. Its list of migrations is as it was before the release. "
                                       "That does not rule out partial changes. Treat it as changed.")
    return dict(touched=touched, touched_words=words, last_done=last, stopped=stopped, stopped_worked_out=False,
                sent=sent, code_only=code_only, nothing_under_way=not sent or code_only or refused or complete)


def backup_proved(record):
    """Whether the record tells of its backup all that the way back to the backup asks: a completed full backup of
    this release's own database, with a size, that began after the moment it had to and did not end before it
    began. It reads the record alone. Whether Fly still has the backup is not looked at."""
    b = item(record, "backup")
    cluster = word(b.get("cluster"), r"[a-z0-9]{8,32}")
    if not (cluster and cluster == record.get("cluster") == record.get("restore_original_id")
            and record.get("database_target") == "production:" + cluster
            and b.get("type") == "full" and b.get("status") == "completed" and word(b.get("id"))
            and type(b.get("size_bytes")) is int and b["size_bytes"] > 0):
        return False
    try:
        dates = [b.get("accepted_at"), b.get("started_at"), b.get("finished_at"), record.get("backup_verified_at")]
        if not all(word(t, r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)") for t in dates):
            return False
        accepted, start, finish, _ = [datetime.fromisoformat(t).astimezone(timezone.utc) for t in dates]
        return accepted < start <= finish
    except (ValueError, OverflowError):
        return False


def backup(record):
    """Give back what the record says of its backup, for the page, or None where it names none. It is given also
    where it is not proved. Only a proved one has "until", ten days from its start. Fly may drop it sooner."""
    b = item(record, "backup")
    ident = word(b.get("id"))
    if not ident:
        return None
    size = b.get("size_bytes")
    made = b.get("finished_at") or b.get("created_at")
    found = dict(id=ident, made=when(made), size_bytes=size if type(size) is int else None, until=None,
                 cluster=word(b.get("cluster")), type=word(b.get("type")))
    try:
        if backup_proved(record):
            found["until"] = when((datetime.fromisoformat(b["started_at"]) + timedelta(days=10)).isoformat())
    except (TypeError, ValueError, OverflowError):
        pass
    return found


def left_on_fly(record):
    """Return the cleanup lines and a flag based only on the record. A possibly present Machine or
    login makes the flag false. After a login creation attempt the flag also requires cleanup_verified."""
    left, sure = [], True
    machine = " ".join(x for x in (word(record.get("machine_name")), word(record.get("machine_id"))) if x)
    if record.get("machine_removed"):
        left.append("The release Machine: gone. Fly showed none.")
    elif machine:
        sure = False
        left.append(f"**The release Machine may still be there:** {machine}, in {word(record.get('release_app')) or 'the release app'}.")
    login = word(record.get("login"))
    if record.get("absent"):
        left.append("The migration login: gone.")
    elif record.get("creation_attempt"):
        sure = False
        left.append(f"**The migration login may still be there:** {login or UNKNOWN}.")
    if not left:
        left.append("No release Machine or login attempt is recorded.")
    return left, sure and (not record.get("creation_attempt") or bool(record.get("cleanup_verified")))


SITE = {"before": "This run has no recorded closure request. Check both addresses.",
        "closed": "Closed at the last check.",
        "reopened": "Open at the last check.",
        "closing": "**Not certain.** The script had asked for it to close.",
        "checking": "**Not certain.** The script had begun to check a version behind the closed page.",
        "opening": "**Not certain.** The script had asked for it to open."}


def next_step(record, state, database, clean):
    """Return the name and wording of one next step without changing the site.
    A possible opening rules out a return. Closing or checking requires inspecting both addresses first.
    Before closure, refer the first release to the Vision Chamber. For a closed site, use the recorded
    predecessor, database and cleanup evidence to suggest a route or explain why to stop.
    The way back still checks the source run, receipt, approvals and live state."""
    stage, run = record.get("stage"), word(record.get("run")) or UNKNOWN
    vision = "send this page to the Vision Chamber. Change nothing on Fly before it answers."
    look = "Open both addresses now, and write down what each shows. "
    opening = record.get("live_requested") or record.get("failed_at") == "deploying live" or record.get("phase") == "deploying live"
    if state == "opening" or (opening and state != "reopened"):
        # A later closed observation does not exclude intervening writes.
        return "look", (look + "People may have been let in for a while, and may have written something that is not in the "
                        "backup. So do not go back yet: " + vision)
    if state in ("closing", "checking"):
        _, then = next_step(record, "closed", database, clean)
        return "look", (look + "**If one lets people in,** tell the Vision Chamber at once, and stop. "
                        "**If both show the closed page:** " + then)
    if state == "reopened":
        return "report", "Do not go back and do not start another release. Open both addresses, look at them, and " + vision
    if state == "before" and record.get("predecessor") == "initial":
        return ("nothing" if clean else "inspect"), "This was the first release. No opening is recorded. Start no other release, and " + vision
    if state == "before":
        if clean:
            return "nothing", "No closure request is recorded. Check both addresses, then " + vision
        return "inspect", "Check both addresses. Start no other release, and " + vision
    if state != "closed":
        return "look", "Open both addresses now, write down what each shows, and " + vision
    if record.get("predecessor") == "initial":
        return "forward", "Keep the site closed. This was the first release, so there is no older version to go back to. Then " + vision
    if not item(record, "predecessor"):
        return "earlier", ("Keep the site closed. This run found it closed, or closed it with no older version on record. "
                           "Look for the page of the release before it, and " + vision)
    old = item(record, "predecessor")
    if not (stage in ("test", "production") and word(run, r"[0-9]+") and history(old, record.get("database_target"))
            and old["target"].startswith(stage + ":") and record.get("app") == "intevia-alpha-" + stage
            and word(old.get("schema_head"), r"[a-zA-Z0-9_]+(?:,[a-zA-Z0-9_]+)*")
            and word(old.get("digest"), r"sha256:[0-9a-f]{64}") and word(record.get("digest"), r"sha256:[0-9a-f]{64}")
            and (stage == "test" or old["digest"] == record.get("previous_digest"))):
        return "blocked", "Keep the site closed. The previous version or database is not proved. So " + vision
    name = "migration-" + run
    identified = (record.get("creation_attempt") and record.get("absent")
                  and record.get("machine_name") == name and record.get("release_app") == "intevia-alpha-release-" + stage
                  and (word(record.get("machine_id"), r"[a-f0-9]+")
                       or (record.get("creation_unconfirmed") == name and "machine_id" not in record)))
    if database["sent"] and not database["code_only"]:
        if stage == "production" and not backup_proved(record):
            return "blocked", "Keep the site closed. The source and full backup are not proved. So " + vision
        if (not record.get("cleanup_verified") and stage == "production" and identified and record.get("machine_id")):
            return "inspect, then restore", (
                f"Keep the site closed. Check the release Machine first: part C, step 3, of {SHEET}. "
                f"Only once it is proved gone, go back to the backup: part B. The ID of this run is {run}.")
        if not record.get("cleanup_verified") or not clean:
            return "blocked", ("Keep the site closed. **The script will refuse the way back without proof of cleanup.** "
                               "Check the Machine and login now, then " + vision)
        if stage == "test":
            if database["touched"] == "no":
                return "way back", (f"Open the older version again on the same database: part A of {SHEET}. "
                                    f"The ID of this run is {run}.")
            return "forward", "Keep the test site closed. The script cannot yet restore the test database. So " + vision
        return "restore", (f"Keep the site closed, and go back to the backup: part B of {SHEET}. "
                           f"The ID of this run is {run}.")
    if not clean and identified and not any(k in record for k in ("sent", "machine_hold", "migration_exit")):
        return "inspect", (f"Keep the site closed. Check the release app in part C, step 3 of {SHEET}. "
                           "Only if it is empty, use part A. The script checks again. Otherwise " + vision)
    if not clean:
        return "blocked", "Keep the site closed. The release Machine or its login is not proved gone. So " + vision
    return "way back", (f"Open the older version again on the same database: part A of {SHEET}. "
                        f"The ID of this run is {run}.")


def release_facts(record):
    """Build the release page facts. Select the first usable local error and up to five more.
    Use the failed phase if recorded, otherwise the current one. Derive the migration, backup and cleanup
    answers and the next step from the available fields."""
    errors = [s for s in map(sentence, record["errors"] if isinstance(record.get("errors"), list) else []) if s]
    phase = record.get("failed_at") or record.get("phase")
    phases = [p for p in record.get("phase_times") or [] if isinstance(p, dict) and p.get("phase") == phase]
    state = word(record.get("site")) or UNKNOWN
    database, saved = migrations(record), backup(record)
    left, clean = left_on_fly(record)
    key, words = next_step(record, state, database, clean)
    if record.get("return_reason"):
        key, words = "report", return_words(record)
    if (judged := record.get("second_judge")) in JUDGE_WORDS and state != "reopened" and not record.get("live_requested"):
        key, words = "report", (JUDGE_WORDS[judged] + f" How to read it again stands in part C, step 5, of {SHEET}."
                                if judged == "not read" else JUDGE_WORDS[judged]) + " Send this page to the Vision Chamber."
    if record.get("stopped_on_purpose") is True:
        # The stop on purpose has one road. Where the record does not prove that road, nobody is sent down another.
        if key == "restore":
            words = ("**This release was stopped on purpose, after its changes were made final, to prove the way back from "
                     "the backup (capture AQX). The site is closed. Nothing is wrong.** Go back to the backup: part B of "
                     f"{SHEET}. Do not use part A or part C. The ID of this run is {word(record.get('run')) or UNKNOWN}.")
        else:
            key, words = "blocked", ("Keep the site closed. This release was to stop on purpose, and its record does not "
                                     "prove the road back to its backup. So send this page to the Vision Chamber. "
                                     "Change nothing on Fly before it answers.")
    return dict(kind="release", stage=word(record.get("stage")), run=word(record.get("run")),
                commit=word(record.get("commit")), image=word(record.get("digest")),
                failed=re.sub(r"^(release check|release|migration|recovery|cleanup): ", "", errors[0]) if errors else None,
                also=errors[1:6], reason=reason(record),
                step=sentence(phase), step_began=when(phases[0].get("started_at")) if len(phases) == 1 else None,
                stopped_at=when(record.get("failed_time")), site=state, database=database, backup=saved,
                left_on_fly=left, clean=clean, next=key, next_words=words,
                first=record.get("predecessor") == "initial")


def way_back_facts(record):
    """Give back everything that the page of a way back shows, as one dict that can be saved as JSON. Where the
    site may have been opened, the next step says never to start that opening again."""
    state = word(record.get("site")) or UNKNOWN
    vision = "send this page to the Vision Chamber."
    if state in ("opening", "reopened") or record.get("live_requested") or record.get("phase") == "deploying live":
        key, words = "look", ("Open both addresses now, and write down what each shows. The site may be open and people may be "
                              "writing to it. **Never start this opening again.** Then " + vision)
    elif state in ("closing", "checking"):
        key, words = "look", "Open both addresses now, and write down what each shows. Then " + vision
    elif state == "closed":
        key, words = "hold again", ("Check both addresses. Only if both are closed and the cause is mended, hold again "
                                    f"on the same route using the original release ID. Follow {SHEET}. "
                                    "Do not restore twice. Never use Re-run.")
    else:
        key, words = "read", "Check both addresses. No opening is recorded. Read what failed, and " + vision
    return dict(kind="way back", stage=word(record.get("stage")), run=word(record.get("run")),
                commit=word(record.get("commit")), image=word(record.get("digest")),
                failed=sentence(record.get("cause")), also=[], reason=[], step=sentence(record.get("phase")),
                step_began=None, stopped_at=when(record.get("finished")), site=state,
                database=dict(target=word(record.get("database_target"))),
                backup=dict(id=word(record["backup"]), made=None, size_bytes=None, until=None, cluster=None, type=None)
                if word(record.get("backup")) else None,
                release_run=word(record.get("release_run")), hold_run=word(record.get("hold")),
                left_on_fly=[], clean=None, next=key, next_words=words)


def nothing_kept(kind, run):
    """Give back the facts for a run without a record that can be used. The next step is to look at both
    addresses, and to start nothing."""
    return dict(kind=kind, run=word(run), stage=None, failed=None, record="missing", next="look", next_words=(
        "Open both addresses now, and write down what each shows. Then send this page to the Vision Chamber. "
        "Start no other release, and no way back."))


def early_facts(record):
    """Give back the facts from the copy that a cancelled run kept before its cleanup. They tell what had happened
    by then. The next step is always to look at both addresses and to start nothing, and "clean" is always False."""
    return dict(release_facts(record), record="early", clean=False, next="look", next_words=(
        "Open both addresses now, and write down what each shows. Then send this page to the Vision Chamber. Start no other "
        "release and no way back. **This is an early copy only. Never use this copy for the way back.** The release Machine "
        "and its login may still be there. Check the final job and artifacts."))


def size_words(size):
    """Give back a size in words, in bytes and, from 1,048,576 bytes, in MB of that many. "Not known" for None or
    0."""
    return UNKNOWN if not size else f"{size:,} bytes" if size < 1048576 else f"{size / 1048576:,.1f} MB ({size:,} bytes)"


def page(f, link=SHEET):
    """Give back the page as Markdown: the one next step first, then what failed, what is known, what was left on
    Fly, and any other errors. ``link`` is where the words that name the sheet lead. Where there is no record, the
    page is short and says so."""
    name = "way back" if f["kind"] == "way back" else "release"
    where = {"production": "Production", "test": "the test site"}.get(f["stage"], "")
    out = [f"# This {name} did not end well" + (f": {where}" if where else ""), "",
           "## The one next step", "", f["next_words"].replace(SHEET, f"[{SHEET}]({link})"), ""]
    if f.get("record") == "missing":
        if where:
            out += [" and ".join(HOSTS[f["stage"]]), ""]
        out += ["## What is known", "", "**No usable record is available here.** Check the job steps and artifacts. "
                "A failed download does not prove that nothing ran or that the record was lost. "
                "The site may be open or closed. Check for a release Machine and login now.", ""]
        return "\n".join(out)
    hosts = " and ".join(HOSTS.get(f["stage"], ()))
    out += ["## What failed", "", f["failed"] or "No cause is recorded here. Check the job steps, including cleanup and upload.", ""]
    out += [f"- {line}" for line in f["reason"]] + ([""] if f["reason"] else [])
    rows = [("Step", f["step"] or UNKNOWN), ("When", f["stopped_at"] or (
        f"Not known. The step began at {f['step_began']}" if f["step_began"] else UNKNOWN))]
    rows.append(("The site", SITE.get(f["site"], UNKNOWN) if name == "release" or f["site"] not in ("before", "reopened")
                 else {"before": "No opening recorded.", "reopened": "**Not certain.** It may be open."}[f["site"]]))
    rows.append(("The two addresses", hosts or UNKNOWN))
    if name == "release":
        d = f["database"]
        rows += [("Was the database changed?", d["touched_words"]),
                 ("Last recorded migration", d["last_done"] or ("None by this release" if not d["sent"] else UNKNOWN)),
                 ("Last migration seen without completion", d["stopped"] or ("None" if d["nothing_under_way"] else UNKNOWN))]
    else:
        rows += [("For release run", f["release_run"] or UNKNOWN), ("Hold run", f["hold_run"] or "None"),
                 ("Database approved", f["database"]["target"] or UNKNOWN)]
    b = f["backup"]
    rows.append(("Recorded backup", "None recorded" if not b else b["id"]))
    if b and name == "release":
        rows += [("Finished or created", b["made"] or UNKNOWN), ("Size", size_words(b["size_bytes"]))]
        if b["until"]:
            rows.append(("Ten days from start, check availability on Fly", b["until"]))
    out += ["## What is known", "", "| | |", "|---|---|"] + [f"| {a} | {b} |" for a, b in rows] + [""]
    if f["left_on_fly"]:
        out += ["## Cleanup at the last check", ""] + [f"- {line}" for line in f["left_on_fly"]] + [""]
    if f["also"]:
        out += ["## Other recorded errors", ""] + [f"- {line}" for line in f["also"]] + [""]
    out += [f"Run {f['run'] or UNKNOWN} · commit {(f['commit'] or UNKNOWN)[:12]} · image {(f['image'] or UNKNOWN)[:19]}", ""]
    return "\n".join(out)


def load(file, run, stage, *, early=False):
    """Load a record or unwrap before_cleanup for an early copy. Return None for a missing or non-file
    path, a link at the file or immediate parent, a file at least RECORD_BYTES long, invalid JSON, a different run
    or an unknown stage name. Require the supplied stage when nonempty. Read errors can propagate."""
    if file.parent.is_symlink() or file.is_symlink() or not file.is_file() or file.stat().st_size >= RECORD_BYTES:
        return None
    try:
        data = json.loads(file.read_bytes())
    except ValueError:
        return None
    record = item(data, "before_cleanup") if early and isinstance(data, dict) else data
    if (not isinstance(record, dict) or record.get("run") != run or record.get("stage") not in HOSTS
            or (stage and stage != record["stage"])):
        return None
    return record


def snapshot(folder, env):
    """For a usable release record, write early.json under before_cleanup and print a labelled page
    to the job log. Omit actor_id, checklist, notes, snapshot_listings and phase_times. This is a diagnostic
    copy only. If load returns None, write nothing."""
    record = load(folder / "release.json", env["GITHUB_RUN_ID"], env.get("STAGE"))
    if record:
        early = folder / "record-early"
        early.mkdir(exist_ok=True)
        # Do not give this file the name, shape or actor binding of a recovery receipt.
        for key in ("actor_id", "checklist", "notes", "snapshot_listings", "phase_times"):
            record.pop(key, None)
        (early / "early.json").write_text(json.dumps({"before_cleanup": record}, separators=(",", ":")))
        print("PRE-CLEANUP SNAPSHOT ONLY. Never use this for recovery.", flush=True)
        # The job log can outlive cancellation even when the upload cannot finish.
        print(page(early_facts(record)), flush=True)


def read(kind, folder, run, stage=None, *, full=True, fallback=True):
    """Return facts from a usable full record, otherwise from an eligible early release copy,
    otherwise a missing-record dict. Skip files whose transfer failed. A raised error goes to the caller."""
    file = folder / ("failed.json" if kind == "way back" else "release.json")
    record = load(file, run, stage) if full else None
    if record:
        return way_back_facts(record) if kind == "way back" else release_facts(record)
    if fallback and kind == "release":
        early = folder.with_name(folder.name + "-early")
        record = load(early / "early.json", run, stage, early=True)
        if record:
            return early_facts(record)
    return dict(nothing_kept(kind, run), stage=stage if stage in HOSTS else None)


def main(argv, env):
    """In snapshot mode call snapshot directly. Otherwise build the evidence page and facts.
    If reading or rendering raises an ordinary exception, use a short page with the next step.
    Write the two evidence files, append the page to the summary and print it. Output errors propagate."""
    if argv[0] == "snapshot":
        return snapshot(Path(argv[1]), env)
    kind = {"release": "release", "way-back": "way back"}[argv[0]]
    folder, run = Path(argv[1]), env["GITHUB_RUN_ID"]
    try:
        facts = read(kind, folder, run, env.get("STAGE"),
                     full=env.get("FULL_DOWNLOAD", "success") == "success",
                     fallback=env.get("EARLY_DOWNLOAD", "success") == "success")
        link = f"https://github.com/{env['GITHUB_REPOSITORY']}/blob/{env['GITHUB_SHA']}/{SHEET}"
        text = page(facts, link)
    except Exception as error:
        # The collecting must not become a second failure to read about.
        facts = dict(nothing_kept(kind, run), record="unreadable")
        text = ("# This run did not end well\n\n## The one next step\n\n" + facts["next_words"] + "\n\n"
                f"The record of this run could not be read ({type(error).__name__}).\n")
    out = Path(env["RUNNER_TEMP"]) / "evidence"
    out.mkdir(exist_ok=True)
    (out / "EVIDENCE.md").write_text(text, encoding="utf-8")
    (out / "evidence.json").write_text(json.dumps(facts, indent=1) + "\n", encoding="utf-8")
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(text)
    print(text, flush=True)


if __name__ == "__main__":
    main(sys.argv[1:], os.environ)
