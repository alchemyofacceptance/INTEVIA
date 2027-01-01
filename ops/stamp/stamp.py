"""INTEVIA hourly stamp: the list of every chain's newest link, checked against the list before it, timestamped and published.
Once a day the same run then reads the whole record as well: every link is made again from its entry."""
import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
import urllib.request

HERE = Path(__file__).resolve().parent
PSQL = "/usr/lib/postgresql/17/bin/psql"
NAME = "[a-z][a-z0-9_]*"
UUID = "[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
SERVICE = "[a-z0-9]{1,20}(-[a-z0-9]{1,20}){0,3}"  # The one form of a service's name. verify.sh holds the same (NAME).
WHOLE_EVERY = 24  # Hours from one reading of the whole record to the next. Every other hour reads the newest links alone.
SILENT_AFTER = 3  # Lists in a row for which it was asked and gave no "ok", after which one service is called silent. The website and verify.sh read the word, and have no number of their own.
WHOLE_LIMIT = 1200  # Seconds for all the parts of one whole reading together: it has ended before the next hour's run begins.
NEWEST = "LEFT JOIN LATERAL (SELECT sequence,l1_commitment FROM public.{2} WHERE {3}=a.id ORDER BY sequence DESC LIMIT 1) e ON true"


class Overtaken(SystemExit):
    """Another run published a list after this run began. This run's list names an older one, so it can take no place in the line."""


def need(ok, why):
    if not ok:
        raise SystemExit(why)


def cause(error):
    # The tool's own first line of error: psql, openssl, curl and git put no password, key or line of the record there.
    lines = [line for line in error.splitlines() if line.strip() and not line.startswith("Cloning into")]
    return ": " + lines[0][:200] if lines else ""


def rows(sql, limit=900):
    # psql takes the login from the standard PG* settings. The database itself ends a statement at the limit too. A run that
    # was stopped may still be read there until then.
    sql = f"SET statement_timeout={max(1, int(limit * 1000))};\n" + sql
    # The Machine has the one version its image pins. Another PC has its own.
    psql = PSQL if Path(PSQL).exists() else shutil.which("psql") or PSQL
    done = sp.run([psql, "-XqAt", "-F", "\t", "-v", "ON_ERROR_STOP=1"], input=sql, capture_output=True, text=True, timeout=limit + 5)
    need(done.returncode == 0, "Database read failed" + cause(done.stderr))
    return [line.split("\t") for line in done.stdout.splitlines()]


def pause():
    # Why no list may be made now, or nothing. A list from between a release's first migration and its verdict could never be taken back.
    # A site that gives no answer is no site that is closed for a release: the hour is stamped as always.
    site = os.environ.get("STAMP_SITE", "")
    need(re.fullmatch(r"[a-z0-9.-]+", site), "Missing or invalid STAMP_SITE")
    for wait in (0, 5, 15):
        time.sleep(wait)
        try:
            with urllib.request.urlopen(f"https://{site}/_ready", timeout=20) as answer:
                if answer.read(16) == b"closed":
                    return "the site is closed for a release"
                return "a release is checking the site" if answer.headers.get("X-Intevia-Mode") == "check" else None
        except OSError as error:
            said = type(error).__name__
    print(f"The site did not say whether it is open ({said}). The hour is stamped as always", file=sys.stderr, flush=True)
    return None


def kinds(limit=900):
    found = rows("SELECT anchor_token,identity_col,event_table,fk_col FROM public.s015_anchor_map() ORDER BY 1;", limit)
    need(all(len(row) == 4 and all(re.fullmatch(NAME, value) for value in row) for row in found)
         and len(found) == len({row[0] for row in found}) == len({row[2] for row in found}) == 13,
         "Unexpected chain map")
    return found


def code(key, token, identity):
    return hmac.new(key, f"{token}:{identity}".encode(), hashlib.sha256).hexdigest()[:32]


def read(key):
    # One snapshot: every line of one list describes the same instant.
    found = kinds()
    tables = ",".join(f"'{name}'" for row in found for name in (row[0], row[2]))
    sql = ["BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;",
           """SELECT 'B',to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');""",
           "SELECT 'S',c.relname,a.attname,format_type(a.atttypid,a.atttypmod) FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid"
           f" WHERE c.relnamespace='public'::regnamespace AND c.relname IN ({tables}) AND a.attnum>0 AND NOT a.attisdropped;"]
    sql += [("SELECT 'C','{0}',a.{1},coalesce(e.sequence,0),coalesce(e.l1_commitment,'none') FROM public.{0} a " + NEWEST + ";").format(*row)
            for row in found]
    # Check the words in the same snapshot as the heads. Only affected owners leave the database.
    sql.append("SELECT 'V',owner FROM public.cv_stamp_faults() AS owner;")
    out = rows("\n".join(sql + ["COMMIT;"]))
    need(all(row and len(row) == {"B": 2, "S": 4, "C": 5, "V": 2}.get(row[0]) for row in out), "Unexpected database output")
    need({row[1] for row in out if row[0] == "S"} == {name for row in found for name in (row[0], row[2])},
         "Incomplete table layout")
    boundary = [row[1] for row in out if row[0] == "B"]
    need(len(boundary) == 1 and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", boundary[0]), "No boundary time")
    shape = sorted("\t".join(row) for row in found + [row for row in out if row[0] == "S"])
    chains, where = [], {}
    for _, token, identity, length, head in (row for row in out if row[0] == "C"):
        need(re.fullmatch(UUID, identity) and re.fullmatch("none|s015r1:[0-9a-f]{64}", head), "Unexpected chain row")
        chains.append((code(key, token, identity), int(length), head))
        where[chains[-1][0]] = (next(row for row in found if row[0] == token), identity)
    changed = []
    for _, owner in (row for row in out if row[0] == "V"):
        reference = code(key, "core_livingorganism", owner)
        need(reference in where, "Unexpected Collective voice owner")
        changed.append("rewritten " + reference)
    return boundary[0], hashlib.sha256("\n".join(shape).encode()).hexdigest(), chains, where, sorted(changed)


def stamped(previous):
    """Read only a complete public list. Never copy free text from it into a later list or fault."""
    problem = "The stamp list is incomplete or has an unexpected field"
    need(previous.isascii() and previous.endswith(b"\n"), problem)
    lines = previous[:-1].decode("ascii").split("\n")
    need(len(lines) >= 6 and lines[0] == "intevia-stamp 1", problem)
    period = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z"
    need(re.fullmatch("period " + period, lines[1])
         and re.fullmatch(r"boundary [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z", lines[2])
         and lines[1][7:20] == lines[2][9:22] and re.fullmatch(r"schema [0-9a-f]{64}", lines[4])
         and lines[5] == f"chains {len(lines) - 6}", problem)
    prior = lines[3]
    need(prior == "previous opening" or (re.fullmatch("previous " + period + " [0-9a-f]{64}", prior)
         and prior[9:29] < lines[1][7:]), problem)
    try:
        datetime.strptime(lines[2][9:], "%Y-%m-%dT%H:%M:%S.%fZ")
        if prior != "previous opening":
            datetime.strptime(prior[9:29], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise SystemExit(problem) from None
    found, last = {}, ""
    for line in lines[6:]:
        need(re.fullmatch(r"chain [0-9a-f]{32} (0 none|[1-9][0-9]{0,18} s015r1:[0-9a-f]{64})", line), problem)
        _, c, n, head = line.split(" ")
        need(c > last, problem)
        found[c], last = (int(n), head), c
    return found


def manifest(boundary, schema, chains, previous=None):
    period, last = boundary[:13] + ":00:00Z", "opening"
    need(len({c for c, _, _ in chains}) == len(chains), "Two chains share a code")
    if previous is not None:
        stamped(previous)
        before = previous.decode().splitlines()[1].split(" ")[1]
        need(before < period, "The list before is not earlier than this hour")
        last = before + " " + hashlib.sha256(previous).hexdigest()
    lines = ["intevia-stamp 1", "period " + period, "boundary " + boundary, "previous " + last, "schema " + schema,
             f"chains {len(chains)}"] + [f"chain {c} {n} {head}" for c, n, head in sorted(chains)]
    data = ("\n".join(lines) + "\n").encode()
    stamped(data)
    return data


def links(previous, where):
    # One read for each stamped chain: the link now stored at the position that was its head.
    sql = []
    for c, (n, _) in stamped(previous).items():
        if n and c in where:
            (token, identity, events, fk), value = where[c]
            sql.append(f"SELECT '{c}',e.l1_commitment FROM public.{token} a JOIN public.{events} e ON e.{fk}=a.id"
                       f" AND e.sequence={n} WHERE a.{identity}='{value}';")
    return dict(rows("\n".join(sql))) if sql else {}


def check(previous, chains, found):
    now, faults = {c: (n, value) for c, n, value in chains}, []
    for c, (n, head) in sorted(stamped(previous).items()):
        if c not in now:
            faults.append("gone " + c)
        elif now[c][0] < n:
            faults.append("shorter " + c)
        elif n and (found.get(c) != head or (now[c][0] == n and now[c][1] != head)):
            faults.append("rewritten " + c)
    return faults


def write(root, data):
    period = data.split(b"\n")[1].decode().split(" ")[1]
    folder = Path(root, "stamps", period[:4], period[5:7], period[8:10], period[11:13])
    need(not folder.exists(), "This hour already has its list. Nothing is written over")
    folder.mkdir(parents=True)
    (folder / "manifest.txt").write_bytes(data)
    return folder


def full():
    # Every link made again from its entry, and every entry's pointer to the link and the position before it.
    # Returns the chains that do not hold, as (kind, reference). A chain's own row gone leaves no reference.
    # WHOLE_LIMIT is for all the parts together. A reading that does not end in it has failed, and says nothing of the record.
    start, broken = time.monotonic(), []
    for token, identity, events, fk in kinds(WHOLE_LIMIT):
        n = wrong = loose = heads = 0
        left = WHOLE_LIMIT - (time.monotonic() - start)
        need(left > 0, f"The whole record was not read in {WHOLE_LIMIT} seconds")
        for value, count, changed, apart, bad_head in rows(
                f"SELECT coalesce(a.{identity}::text,'-'),count(*),count(*) FILTER (WHERE e.l1_commitment IS DISTINCT FROM"
                f" public.s015_0022_digest('s015r1',public.s015_0022_l1_preimage('public.{events}'::regclass,to_jsonb(e)))),"
                "count(*) FILTER (WHERE e.predecessor_l1_commitment IS DISTINCT FROM p.l1_commitment"
                " OR e.predecessor_id IS DISTINCT FROM p.id OR e.sequence IS DISTINCT FROM coalesce(p.sequence,0)+1),0"
                f" FROM public.{events} e LEFT JOIN public.{events} p ON p.id=e.predecessor_id AND p.{fk}=e.{fk}"
                f" LEFT JOIN public.{token} a ON a.id=e.{fk} GROUP BY 1"
                # Read the anchors in the same statement, including those with no surviving entries.
                f" UNION ALL SELECT a.{identity}::text,0,0,0,1 FROM public.{token} a"
                f" JOIN public.s015_anchor_map() m ON m.anchor_token='{token}'"
                f" LEFT JOIN LATERAL (SELECT id FROM public.{events} WHERE {fk}=a.id ORDER BY sequence DESC LIMIT 1) h ON true"
                " WHERE (h.id IS NULL AND NOT m.empty_chain_permitted)"
                " OR (to_jsonb(a)->>m.head_col) IS DISTINCT FROM h.id::text;", left):
            n, wrong, loose = n + int(count), wrong + int(changed), loose + int(apart)
            heads += int(bad_head)
            if int(changed) or int(apart) or int(bad_head) or value == "-":
                broken.append((token, value))
        print(f"{events}: {n} entries, {wrong} links that do not recompute, {loose} that do not follow the entry before, {heads} invalid heads", flush=True)
    left = WHOLE_LIMIT - (time.monotonic() - start)
    need(left > 0, f"The whole record was not read in {WHOLE_LIMIT} seconds")
    broken.extend(("core_livingorganism", owner) for owner, in rows("SELECT * FROM public.cv_stamp_faults();", left))
    print(f"The whole record was read in {time.monotonic() - start:.1f} seconds", flush=True)
    return list(dict.fromkeys(broken))


def published(root):
    # Each hour's own words, newest first: (hour, the words of its status, the words of its whole reading's result).
    for folder in sorted(Path(root).glob("stamps/*/*/*/*/"), reverse=True):
        hour = "{}-{}-{}T{}:00:00Z".format(*folder.parts[-4:])
        need(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z", hour), "Unexpected hour folder")
        try:
            datetime.strptime(hour, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            raise SystemExit("Unexpected hour folder") from None
        pages = []
        for name in ("status.txt", "whole.txt"):
            path = folder / name
            lines = path.read_text(errors="replace").splitlines() if path.exists() else []
            words = lines[0].split() if len(lines) == 1 else []
            pages.append(words if words[:1] == [hour] else [])
        yield (hour, *pages)


def last_whole(root):
    # The newest hour whose run read the whole record to its end, or None. One begun, or failed, does not count.
    return next((hour for hour, _, whole in published(root)
                 if whole == [hour, "whole=match"] or whole[1:2] == ["whole=mismatch"]), None)


def mismatches(root):
    # Every hour with a mismatch, newest first. Each later list names the newest, so that nobody who was away misses it.
    return [hour for hour, said, whole in published(root) if "result=mismatch" in said or "whole=mismatch" in whole]


def between(first, last):
    hour = "%Y-%m-%dT%H:%M:%SZ"
    return datetime.strptime(last, hour) - datetime.strptime(first, hour)


def due(last, period):
    return last is None or between(last, period) >= timedelta(hours=WHOLE_EVERY)


def answers(root, period):
    # What each list published before this hour says of the services that were asked for it, newest first: (hour, {service: its word}). An hour with no
    # list is not here. It ends before the first list whose status is damaged or lost, and where the lists themselves show that one is
    # gone: nobody can say whether a service answered then.
    follows = None
    for hour, said, _ in published(root):
        if hour >= period:
            continue
        results = [word for word in said if word.startswith("result=")]
        whole = (len(said) > 3 and said[:2] == [hour, "checked"] and len(results) == 1
                 and results[0] in ("result=stamped", "result=incomplete", "result=mismatch"))
        end = next((place for place, word in enumerate(said) if word.startswith("previous=")), 0)
        words = [re.fullmatch(f"({SERVICE})=(ok|missing|invalid|unnamed)", word) for word in said[3:end]]
        if follows not in (None, hour) or not whole or not words or not all(words):
            return
        replies = {word[1]: word[3] for word in words}
        if len(replies) != len(words):
            return
        yield hour, replies
        try:
            follows = Path(root, "stamps", *re.split("[-T]", hour[:13]), "manifest.txt").read_text(errors="replace").splitlines()[3].split(" ")[1]
        except (OSError, IndexError):
            return


def silent(root, state, period):
    # Each service that gave nothing good for SILENT_AFTER lists in a row, this one among them: (its name, the hour of the first of them).
    # An hour with no list, and a list for which the service was not asked, neither count nor end the row. That first hour stays the same
    # as long as the silence lasts, so INTEVIA Support knows one silence by it. After a status that is damaged or lost the row begins
    # again, with another hour: Support then hears of one silence twice, and never misses the second of two.
    rows = {name: [period] for name, said in state.items() if said != "ok"}
    waiting = set(rows)
    for hour, said in answers(root, period):
        waiting -= {name for name in waiting if said.get(name) == "ok"}
        for name in waiting & set(said):
            rows[name].append(hour)
        if not waiting:
            break
    return [(name, hours[-1]) for name, hours in sorted(rows.items()) if len(hours) >= SILENT_AFTER]


def read_whole(key):
    # Whatever goes wrong here is an answer, "failed", and never the end of the run.
    try:
        broken = full()
    except (SystemExit, Exception) as failed:
        print(f"The whole record could not be read: {type(failed).__name__} {failed if isinstance(failed, SystemExit) else ''}", file=sys.stderr)
        return "failed", []
    return "mismatch" if broken else "match", sorted({"broken " + ("-" if value == "-" else code(key, token, value)) for token, value in broken})


def tool(*args):
    try:
        done = sp.run(args, capture_output=True, text=True, errors="replace", timeout=120)
    except (sp.TimeoutExpired, OSError):
        print(args[0] + " could not finish", file=sys.stderr)
        return False
    if done.returncode:
        print(args[0] + " failed" + cause(done.stderr), file=sys.stderr)
    return done.returncode == 0


def named(root, name, period):
    # Is this a service that services.txt names for this hour, by its certificate's file? verify.sh counts no other.
    try:
        lines = Path(root, "services.txt").read_bytes().decode("ascii", "replace").split("\n")
        printed = hashlib.sha256(Path(root, "certs", name + ".pem").read_bytes()).hexdigest()
    except OSError:
        return False
    shape = re.compile(f"({SERVICE}) (\\d{{4}}-\\d\\d-\\d\\dT\\d\\d:00:00Z) ([0-9a-f]{{64}}) https://[!-~]+", re.A)
    found = [line for line in map(shape.fullmatch, lines) if line]
    return any(line[1] == name and line[3] <= period and line[4] == printed for line in found)


def receipts(folder, issuers, certs):
    # One request goes to every issuer. A reply is kept as a receipt only after openssl has checked it against this list.
    listed, request = str(folder / "manifest.txt"), str(folder / "request.tsq")
    need(tool("openssl", "ts", "-query", "-data", listed, "-sha256", "-cert", "-out", request), "No timestamp request")
    state = {}
    for name, url in issuers.items():
        need(re.fullmatch(SERVICE, name) and ("demo" in url) == ("demo" in name.split("-")), "Demo in a service's address and name go together")
        # A demo service alone may be checked against its published signing certificate. A real one needs its root.
        loose = ("-partial_chain",) if "demo" in name.split("-") else ()
        reply = folder / (name + ".tsr")
        # curl itself asks again, twice at most, and only when no reply came back.
        got = tool("curl", "-sS", "--fail", "--max-time", "30", "--retry", "2", "--retry-connrefused", "-H",
                   "Content-Type: application/timestamp-query", "--data-binary", "@" + request, "-o", str(reply), url)
        if not got or not reply.exists():
            reply.unlink(missing_ok=True)
            state[name] = "missing"
        elif tool("openssl", "ts", "-verify", "-data", listed, "-in", str(reply), "-CAfile", str(Path(certs, name + ".pem")), *loose):
            state[name] = "ok"
        else:
            reply.rename(folder / (name + ".rejected"))
            state[name] = "invalid"
    return state


def status(data, state, faults, opening, begins=False, last=None, wrong=(), quiet=()):
    # Published with the receipts, before any whole reading: so it says that one begins, and never what it found.
    # No hour's status says "match". Only whole.txt does, once every entry was read.
    period, boundary = (line.split(" ")[1] for line in data.decode().splitlines()[1:3])
    signed = state and all(v == "ok" for v in state.values())
    words = [period, "checked", boundary] + [f"{name}={state[name]}" for name in sorted(state)]
    words += ["previous=" + ("mismatch" if faults else "opening" if opening else "held"), "whole=" + ("begun" if begins else "not-read"),
              "last-whole=" + (last or "never")]
    if wrong:
        words += [f"mismatched-hours={len(wrong)}", "last-mismatch=" + wrong[0]]
    words += [f"silent={name}:{since}" for name, since in quiet]
    words.append("result=" + ("mismatch" if faults else "stamped" if signed else "incomplete"))
    return " ".join(words + [fault.replace(" ", ":") for fault in faults]) + "\n"


def only_adds(porcelain, folder):
    lines = porcelain.splitlines()
    need(lines and all(line.startswith("A  " + folder + "/") for line in lines), "The commit would touch a published file. Refused")


def git(root, *args):
    try:
        done = sp.run(("git", "-C", str(root)) + args, capture_output=True, text=True, timeout=300)
    except (sp.TimeoutExpired, OSError):
        raise SystemExit("git " + args[0] + " could not finish") from None
    need(done.returncode == 0, "git " + args[0] + " failed" + cause(done.stderr))
    return done.stdout


def newest(root):
    # The newest list that is published, as its bytes, or None.
    hours = sorted(Path(root).glob("stamps/*/*/*/*/"))
    if not hours:
        return None
    path = hours[-1] / "manifest.txt"
    need(path.is_file(), "The newest hour has no list")
    data = path.read_bytes()
    stamped(data)
    need(data.splitlines()[1].decode() == "period {}-{}-{}T{}:00:00Z".format(*hours[-1].parts[-4:]),
         "The newest list is under another hour")
    return data


def publish(root, folder, files, message, after=...):
    # Adds these files to the hour's folder and to nothing else. Where someone else's commit came first, the files are put on
    # top of it, once. A file that is already published is never written over.
    # after: the list that this hour's list names as the one before it. If that is no longer the newest one, this list
    # would leave a line that does not follow, for ever, and nothing is published.
    place = folder.relative_to(root).as_posix()
    for again in (False, True):
        if after is not ... and newest(root) != after:
            raise Overtaken("Another run published a list meanwhile. This run's list no longer follows, and takes no place among the lists")
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            need(not (folder / name).exists(), "This hour already has its " + name + ". Nothing is written over")
            (folder / name).write_bytes(data)
        git(root, "add", "--all")
        staged = git(root, "status", "--porcelain")
        only_adds(staged, place)
        need(set(staged.splitlines()) == {f"A  {place}/{name}" for name in files},
             "Git did not stage the exact files of this hour. Nothing published")
        git(root, "-c", "user.name=INTEVIA stamp", "-c", "user.email=stamp@openintevia.org", "commit", "--quiet", "-m", message)
        try:
            return git(root, "push", "--quiet", "origin", "HEAD")
        except SystemExit:
            git(root, "fetch", "--quiet", "--depth", "1", "origin", "HEAD")
            # A lost acknowledgement can follow a successful push. Compare commits before retrying.
            if git(root, "rev-parse", "HEAD") == git(root, "rev-parse", "FETCH_HEAD"):
                return
            if again:
                raise
            git(root, "reset", "--quiet", "--hard", "FETCH_HEAD")


def keep_apart(root, folder, period):
    # An overtaken list and its receipts were honestly made and signed, so they are kept, outside the line of hours.
    made = folder / "manifest.txt"
    moment = re.sub(r"\D", "", made.read_text().splitlines()[2].split(" ")[1])[10:]
    last = newest(root).decode().splitlines()[1].split(" ")[1]
    why = (f"{period} overtaken: another run published the list of {last} while this one was at work. "
           "This copy is outside stamps/. Check its receipts separately.\n")
    files = {path.name: path.read_bytes() for path in sorted(folder.iterdir())} | {"why.txt": why.encode()}
    publish(root, root / "late" / folder.relative_to(folder.parents[3]) / moment, files, "Overtaken list " + period)


def run(key, again=False):
    issuers = dict(pair.split("=", 1) for pair in os.environ.get("STAMP_ISSUERS", "").split())
    need(issuers, "Missing STAMP_ISSUERS")
    need(len(issuers) == len(os.environ["STAMP_ISSUERS"].split()), "Two services have the same name")
    work = Path(tempfile.mkdtemp())
    (work / "key").touch(0o600)
    (work / "key").write_bytes(base64.b64decode(os.environ.get("STAMP_DEPLOY_KEY", "")))
    os.environ["GIT_SSH_COMMAND"] = (f"ssh -i {work / 'key'} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes"
                                     f" -o UserKnownHostsFile={HERE / 'known_hosts'}")
    git(work, "clone", "--quiet", "--depth", "1", os.environ.get("STAMP_REPOSITORY", ""), "r")
    root = work / "r"
    previous = newest(root)
    boundary, schema, chains, where, changed = read(key)
    faults = check(previous, chains, links(previous, where)) if previous else []
    faults.extend(fault for fault in changed if fault not in faults)
    data = manifest(boundary, schema, chains, previous)
    period = boundary[:13] + ":00:00Z"
    last, wrong = last_whole(root), mismatches(root)
    begins = due(last, period)
    # The receipts are gathered beside the repository, and go into it together with their list and its status.
    folder = write(work / "hour", data)
    state = receipts(folder, issuers, root / "certs")
    # A receipt from a real service that services.txt does not name is kept, and is not called good: the public check does not count it.
    state = {name: "unnamed" if said == "ok" and "demo" not in name.split("-") and not named(root, name, period) else said for name, said in state.items()}
    line = status(data, state, faults, previous is None, begins, last, wrong, silent(root, state, period))
    (folder / "status.txt").write_bytes(line.encode("ascii"))
    place = root / folder.relative_to(work / "hour")
    need(not place.exists(), "This hour already has its list. Nothing is written over")
    try:
        publish(root, place, {path.name: path.read_bytes() for path in sorted(folder.iterdir())}, "Stamp " + period, after=previous)
    except Overtaken as overtaken:
        latest = newest(root)
        need(latest is not None, "The preceding list disappeared during publishing")
        later = latest.splitlines()[1].decode().split(" ")[1] > period
        keep_apart(root, folder, period)
        need(not place.exists(), "This hour already has its list. Nothing is written over")
        # Where only an earlier hour came in between, this hour is still without a list: it is made afresh, once.
        if later or again:
            raise Overtaken(f"{overtaken}. It is kept in late/") from None
        print(f"{overtaken}. It is kept in late/, and this hour's list is made afresh", file=sys.stderr, flush=True)
        return run(key, True)
    print(line, end="", flush=True)
    whole = "not-read"
    if begins:
        # The hour is published. Whatever stops the run from here on costs it nothing, and the next hour publishes first as well.
        whole, broken = read_whole(key)
        found = " ".join([period, "whole=" + whole] + [fault.replace(" ", ":") for fault in broken]) + "\n"
        publish(root, place, {"whole.txt": found.encode()}, "Whole reading " + period)
        print(found, end="")
    need("result=stamped" in line.split() and whole in ("not-read", "match"), "Published, and something is wrong: see the lines above")


def without_psql(script, organisation, cursor):
    # record.sql, run as psql runs it: each statement in turn. \gset keeps the one value as :lo, and \gexec runs what the
    # statement wrote. The file is the same one, so the two ways cannot come to differ.
    text = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("--"))
    text, lo, lines = text.replace(":'org'", f"'{organisation}'"), None, []

    def ask(sql):
        cursor.execute(sql.encode())
        return [["" if value is None else value for value in row] for row in cursor.fetchall()] if cursor.description else []
    for sql, ending in re.findall(r"(.+?)(;|\\gset|\\gexec)[ \t]*(?:--[^\n]*)?(?:\n|\Z)", text, re.S):
        if lo:
            sql = re.sub(r"(?<!:):lo\b", lo, sql)
        found = ask(sql)
        if ending == "\\gset":
            need(len(found) == 1, "No organisation has that reference")
            lo = str(int(found[0][0]))
        elif ending == "\\gexec":
            for made, in found:
                lines += [row[0] for row in ask(made)]
        else:
            lines += [row[0] for row in found]
    return lines


def record(key, organisation, target):
    # On his own PC only: the file holds people's words. It is written once, never over another file.
    organisation = organisation.lower()
    need(re.fullmatch(UUID, organisation), "Give the organisation's reference")
    script, psql = Path(__file__).with_name("record.sql"), shutil.which("psql")
    if psql:
        done = sp.run([psql, "-XqAt", "-v", "ON_ERROR_STOP=1", "-v", "org=" + organisation, "-f", str(script)],
                      capture_output=True, encoding="utf-8", timeout=3600, env={**os.environ, "PGCLIENTENCODING": "UTF8"})
        need("no rows returned" not in done.stderr, "No organisation has that reference")
        need(done.returncode == 0, "Database read failed" + cause(done.stderr))
        lines = done.stdout.split("\n")[:-1]
    else:
        try:
            import psycopg
        except ImportError:
            need(False, "This PC has neither psql nor INTEVIA's own Python packages. Use the Python that runs INTEVIA's tests")
        with psycopg.connect(autocommit=True, client_encoding="utf8") as connection, connection.cursor() as cursor:
            lines = without_psql(script.read_text(encoding="utf-8"), organisation, cursor)
    with open(target, "x", encoding="utf-8", newline="\n") as out:
        for line in lines:
            part = line.split("\t")
            out.write(line + ("\t" + code(key, part[1], part[2]) if part[0] == "chain" else "") + "\n")


def main():
    args = sys.argv[1:]
    need(args in (["full"], ["run"]) or (len(args) == 3 and args[0] == "record"), "Use: stamp.py full | run | record <organisation> <new file>")
    need(os.environ.get("PGSSLMODE") == "verify-full" or os.environ.get("INTEVIA_FLY_STAGE") == "test",
         "Only the test stage may reach its database without verify-full")
    if sys.argv[1] == "full":
        return need(not full(), "MISMATCH")
    key = bytes.fromhex(os.environ.get("STAMP_CODE_KEY", ""))
    need(len(key) == 32, "Missing or invalid STAMP_CODE_KEY")
    if args[0] == "record":
        return record(key, *args[1:])
    if why := pause():
        return print(f"No list for this hour: {why}. The next hour's run makes one", flush=True)
    run(key)


if __name__ == "__main__":
    main()
