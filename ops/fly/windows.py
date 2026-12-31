"""The production admission step contains a verbatim copy. No checkout or secrets."""
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time


PREFIX = "Production release not started. "
SAFE = " Nothing was changed."
AGAIN = " Announce a new slot and start again."
MISSING = PREFIX + "No approved slot is recorded for this release." + SAFE
WRONG = PREFIX + "This commit is not the one approved for today's slot." + SAFE
SETTING = "Check the reviewed backup setting and measured closure bounds."
CLOCK = "The backup evidence arrived late or the provider clock is uncertain."
PHASES = ("close", "copies", "login", "forward", "cleanup", "check", "live")
# The longest a migration may take from sending the login to seeing its end: 120 seconds to receive
# the login, 95 to check it, 1,260 to migrate (the receiver's three limits, intevia/fly_migrate.py)
# and 25 to look for the end. The runner waits this long and no longer (FORWARD_SECONDS in
# ops/fly/release.py). An approved window for a migration must give "forward" at least this.
FORWARD = 1500
# A release with no migration runs none. It still sends the login and waits for the end: 120 seconds to
# receive, 95 to check, 95 to read the plan across every app and find it empty (PLAN_SECONDS in
# intevia/fly_migrate.py; its time is loading the application, as the check's is) and 25 to look for the
# end. The runner waits this long and no longer for such a release.
CODE_FORWARD = 335
# Closing down after a release that went well, read to the ends of both actions in ops/fly/release.py.
# Removing the release Machine: 200 seconds for all of it, every look, every request and every pause
# (REMOVE_SECONDS). Retiring the login: 249 seconds (RETIRE_SECONDS), which is three rounds, each a delete
# and a list (40 seconds each) and a pause of 3. A fourth look is made only where a whole round still fits
# inside them. Together 449. Starting and ending the programs is not in it. A release that failed keeps the
# site shut for a person, and is not held here.
CLEANUP = 450
# What an approved window must give, by the kind of release. The check is in calculate, at admission.
LIMITS = {"migration": {"forward": FORWARD, "cleanup": CLEANUP}, "code": {"forward": CODE_FORWARD, "cleanup": CLEANUP}}
LIMIT_WORDS = {"migration": ("a migration", {"forward": "to send the login, check it, migrate and see the end",
                                             "cleanup": "to remove the release Machine and retire its login"}),
               "code": ("a release without a migration", {"forward": "to send the login, check it and see the end",
                                                          "cleanup": "to remove the release Machine and retire its login"})}
SHA = r"[0-9a-f]{40}"


def require(ok, cause=SETTING):
    if not ok:
        raise SystemExit(cause)


def pairs(entries):
    result = dict(entries)
    if len(entries) != len(result):
        raise ValueError
    return result


def parse(raw, cause):
    try:
        data = json.loads(raw, object_pairs_hook=pairs)
        require(type(data) is dict, cause)
        return data
    except Exception:
        raise SystemExit(cause) from None


def utc(value, minute=False):
    return datetime.fromtimestamp(value, timezone.utc).strftime(
        "%H:%M UTC on %Y-%m-%d" if minute else "%H:%M:%S UTC on %Y-%m-%d")


def whole(x):
    return type(x) is int and 0 < x <= 86400


def seconds(x):
    require(type(x) in (float, int) and 0 < x <= 86400)
    return math.ceil(x)


def epoch(x):
    return type(x) is int and 10**9 <= x < 10**10


def gaps(t, widths):
    # A repeating UTC day. Extra days cover even the largest admitted widths.
    midnight = t - t % 86400
    blanks = []
    for hour in range(-96, 121):
        event = midnight + 3600 * hour
        kind = "full" if hour % 24 == 0 else "diff" if hour % 6 == 0 else "incr"
        left = event - widths["lead"]
        right = event + 300 + widths[kind] + widths["trail"]
        if blanks and left <= blanks[-1][1]:
            blanks[-1][1] = max(blanks[-1][1], right)
        else:
            blanks.append([left, right])
    return [(a[1], b[0]) for a, b in zip(blanks, blanks[1:])
            if a[1] < midnight + 86400 and b[0] > midnight]


def refusal(cause, instant, t, boundary, cutoff):
    if cause == "blank":
        body = f"The proposed closure at {utc(instant)} is inside a backup window."
    elif cause == "room":
        body = (f"At {utc(instant)} there is not enough room before the next backup "
                f"window at {utc(boundary)}.")
    elif cause == "early":
        return PREFIX + f"This release cannot start before the announced time of {utc(t, True)}." + SAFE
    elif cause == "busy":
        body = f"Fly was still busy with a backup at {utc(cutoff)[:8]} UTC."
    else:
        body = (f"It is {utc(instant)}. This release was announced for {utc(t, True)}. "
                "The start allowance has ended.")
    return PREFIX + body + SAFE + AGAIN


def begins(env, stage):
    word = env.get("BEGIN_DATABASE", "")
    if not word:
        return False
    sha = env.get("GITHUB_SHA", "")
    require(re.fullmatch(SHA, sha) and word == f"{stage}:{sha}:begin",
            "Check BEGIN_DATABASE for this site and commit. Nothing was changed.")
    return True


def repair_slot(env, now, *, frozen=None, log=False):
    fields = env.get("REPAIR_PLAN", "").split("|")
    reason = "Check the incident, Governor approval, confirmed schedule and repair scope."
    require(len(fields) == 11 and not env.get("BEGIN_DATABASE") and not env.get("WARNING_PLAN"), reason)
    run, receipt, commit, image, trial, previous, kind, cluster, bounds, expiry, ruling = fields
    require(ruling == "schedule-confirmed-and-approved" and env.get("EVERY_ROW") == "no"
            and env.get("WINDOW_CONFIRMED") == "true" and kind in LIMITS and kind == env["RELEASE_KIND"]
            and re.fullmatch(SHA, commit) and commit == env["GITHUB_SHA"]
            and re.fullmatch(r"[1-9][0-9]{0,19}", run) and run == env["REPAIR_RUN"]
            and re.fullmatch(r"[a-f0-9]{64}", receipt)
            and re.fullmatch(r"[1-9][0-9]{0,19}", trial) and trial == env["TEST_RUN"]
            and cluster and cluster == env["MPG_CLUSTER_ID"]
            and image == env["REQUEST_DIGEST"] and previous == env["PREVIOUS_PRODUCTION_DIGEST"]
            and image != previous and all(re.fullmatch(r"sha256:[a-f0-9]{64}", x) for x in (image, previous))
            and bounds == hashlib.sha256(env["BACKUP_WINDOWS"].encode()).hexdigest()
            and re.fullmatch("[0-9]{10}", expiry) and now < int(expiry), reason)
    picked = frozen["picked"] if frozen is not None else now
    require(picked <= now, CLOCK)
    slot = calculate(env, now, None, None, kind, False, log, ready=picked)
    require(slot["cutoff"] + slot["D"] <= int(expiry), "Repair approval expires too soon.")
    slot.update(picked=picked, source=run, receipt=receipt, approval=hashlib.sha256(
        env["REPAIR_PLAN"].encode()).hexdigest())
    require(frozen is None or slot == frozen, "The repair slot changed.")
    return slot


def admission(env, now, *, preparing=True, log=False):
    if env.get("REPAIR_PLAN") or env.get("REPAIR_RUN"):
        return repair_slot(env, now, log=log)
    # GitHub supplies dispatch identity, the protected environment supplies A's
    # announcement. No second release manifest or generated approval is needed.
    plan = env.get("WARNING_PLAN", "").split("|")
    require(len(plan) == 5 and re.fullmatch(SHA, plan[0])
            and re.fullmatch(r"initial|sha256:[0-9a-f]{64}", plan[1])
            and all(re.fullmatch("[0-9]{10}", x) for x in plan[2:4])
            and epoch(int(plan[2])) and int(plan[2]) % 60 == 0
            and plan[4] == ("empty-proved" if plan[1] == "initial" else "live"), MISSING)
    require(plan[0] == env.get("GITHUB_SHA"), WRONG)
    require(plan[1] == env.get("PREVIOUS_PRODUCTION_DIGEST"), MISSING)
    kind = env.get("RELEASE_KIND")
    require(kind in ("code", "migration") and (plan[1] != "initial" or kind == "migration"),
            "Select the release kind. First installation requires the migration allowance.")
    require(env.get("EVERY_ROW") == "no" and env.get("WINDOW_CONFIRMED") == "true",
            "Check maintenance clearance and impact. Every-row changes are not authorised.")
    try:
        first = begins(env, "production")
        require(not first or (plan[1] == "initial" and kind == "migration"),
                PREFIX + "Beginning a database requires an empty site and a migration window." + SAFE)
        result = calculate(env, now, int(plan[2]), int(plan[3]), kind, preparing, log)
        if first:
            result["begin_database"] = True
        return result
    except Exception:
        raise SystemExit(SETTING) from None


def calculate(env, now, t, announced_cutoff, kind, preparing, log, *, ready=None):
    w = parse(env["BACKUP_WINDOWS"], SETTING)
    require(set(w) == set("setting version approved measured exceeded valid_from expires widths "
                          "code migration reserve dispatch_ms".split())
            and w["setting"] == "T-23477" and re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", w["version"])
            and w["approved"] is w["measured"] is True and w["exceeded"] is False
            and epoch(w["valid_from"]) and epoch(w["expires"]) and w["valid_from"] <= now < w["expires"]
            and set(w["widths"]) == {"lead", "trail", "full", "diff", "incr"}
            and whole(w["dispatch_ms"]) and w["dispatch_ms"] < 10000)
    # Round each allowance outwards.
    w["widths"] = {k: seconds(v) for k, v in w["widths"].items()}
    w["reserve"] = seconds(w["reserve"])
    for name in ("code", "migration"):
        p = w[name] = {k: seconds(v) for k, v in w[name].items()}
        require(set(p) == set(PHASES) and p["copies"] + p["login"] + w["reserve"] < 600)
    phases = w[kind]
    d = sum(phases.values()) + w["reserve"]
    if ready is not None:
        first = math.ceil(ready / 60) * 60
        # Include the following day when the step could span midnight. Use the same gap model.
        candidates = sorted(set(gaps(first, w["widths"]) + gaps(first + 180 * 60, w["widths"])))
        choices = ((max(first, (left + 59) // 60 * 60), right)
                   for left, right in candidates if right > first)
        choice = next(((minute, right) for minute, right in choices
                       if minute + d + w["dispatch_ms"] / 1000 + 0.1 < right), None)
        require(choice, "No safe repair minute. Keep closed and review the measured bounds.")
        t, boundary = choice
        announced_cutoff = min(t + 300, boundary - d)
    available = gaps(t, w["widths"])
    longest = max((end - start for start, end in available), default=0)
    if log:
        print(f"UTC {utc(t, True)} / {kind} / {w['version']} / longest safe gap {longest}s / D {d}s",
              flush=True)
    require(any((start + 59) // 60 * 60 + d < end for start, end in available),
            PREFIX + "No announced minute fits the complete release in any safe gap." + SAFE)
    slot = next(((l, r) for l, r in available if l <= t < r), None)
    require(slot, refusal("blank", t, t, t, t))
    start, end = slot
    cutoff = min(t + 300, end - d)
    require(t + d < end, refusal("room", t, t, end, cutoff))
    # Room to finish. Every later check of the time left counts the approved phases, so the phases
    # must hold the release's own limits. Said here, before anything closes.
    for phase, needed in LIMITS[kind].items():
        require(phases[phase] >= needed,
                PREFIX + f"The approved window is too short for {LIMIT_WORDS[kind][0]}. It gives {phases[phase]} "
                f"seconds {LIMIT_WORDS[kind][1][phase]}. The release needs {needed} seconds." + SAFE
                + " Approve a longer window and start again.")
    require(cutoff + d <= w["expires"])
    require(whole(w["reserve"]) and w["dispatch_ms"] < (cutoff - t) * 1000,
            "The measured dispatch margin cannot fit before the cutoff.")
    require(announced_cutoff == cutoff, "The warning cutoff differs from this safe gap.")
    result = dict(target=t, cutoff=cutoff, start=start, end=end, D=d, longest=longest,
                  version=w["version"], widths=w["widths"], reserve=w["reserve"], kind=kind,
                  dispatch_ms=w["dispatch_ms"], phases=phases)
    if log:
        print(f"Reviewed gap {utc(start)} to {utc(end)} exclusive / cutoff {utc(cutoff)} / reserve {w['reserve']}s",
              flush=True)
    if preparing:
        require(now >= t - 2700, PREFIX + "It is too early to prepare this release. "
                "Start within 45 minutes of the announcement." + SAFE)
        if now >= t:
            actual(result, now)
        require(now <= t - 1020, PREFIX + "There is too little time to arm the full warning." + SAFE + AGAIN)
    return result


def actual(slot, instant, *, busy=False):
    t, end, cutoff = slot["target"], slot["end"], slot["cutoff"]
    if busy and instant >= cutoff:
        reason = "busy"
    elif instant < t:
        reason = "early"
    elif instant >= t + 300:
        reason = "late"
    elif instant >= end:
        reason = "blank"
    elif instant + slot["D"] >= end:
        reason = "room"
    else:
        return
    raise SystemExit(refusal(reason, instant, t, end, cutoff))


if __name__ == "__main__":
    result = admission(os.environ, time.time(), log=True)
    with (Path(os.environ["RUNNER_TEMP"]) / "admission.json").open("x") as out:
        json.dump(result, out)
