"""INTEVIA encrypted copy. Only the B2 request helpers also run on GitHub."""
import base64
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess as sp
import sys
import tempfile
import time
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
DUMP = "/usr/lib/postgresql/17/bin/pg_dump"
PSQL = "/usr/lib/postgresql/17/bin/psql"
AGE = "/usr/bin/age"
LIMIT = 5_000_000_000
# What the list of removals is written from. Release 3 makes these six. Older tables are read too.
REMOVALS = ("core_removalstep", "core_removalground", "core_removedtext", "core_supportrequest",
            "core_removalcount", "core_keptname")
# Every list is padded to a whole number of these before it is locked. Its size would otherwise say when somebody was
# removed. One block holds about two hundred removals.
BLOCK = 65536
# The website. It alone knows which database is open (intevia/fly_health.py).
SITE = "intevia-alpha-production.fly.dev"
NO_TABLES = "No list of removals: this database has no removals tables yet. The copy is still made."


def need(ok, why):
    if not ok:
        raise SystemExit(why)


def setting(name, pattern=r"\S+"):
    value = os.getenv(name, "")
    need(re.fullmatch(pattern, value), "Missing or invalid " + name)
    return value


def request(url, auth, body=None, headers=None):
    """No proxy, redirects, token-bearing exception text or raw response in logs."""
    u = urlsplit(url)
    need(u.scheme == "https" and re.fullmatch(r"[a-z0-9-]+\.backblaze(b2)?\.com", u.netloc)
         and not u.query and not u.fragment, "Unexpected B2 endpoint")
    conn = http.client.HTTPSConnection(u.netloc, timeout=90)
    try:
        fields = {"Authorization": auth, **(headers or {})}
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            fields["Content-Type"] = "application/json"
        conn.request("GET" if body is None else "POST", u.path, body, fields)
        response = conn.getresponse()
        need(response.status == 200, f"B2 {u.path.split('/')[3]} HTTP {response.status}")
        return json.load(response)
    except Exception as exc:
        raise SystemExit("B2 transport or reply failed: " + type(exc).__name__) from None
    finally:
        conn.close()


def authorize(role, capabilities):
    bucket = setting("B2_BUCKET_ID", "[a-zA-Z0-9]+")
    key = setting("B2_" + role + "_ID") + ":" + setting("B2_" + role + "_KEY")
    doc = request("https://api.backblazeb2.com/b2api/v4/b2_authorize_account",
                  "Basic " + base64.b64encode(key.encode()).decode())
    api = doc["apiInfo"]["storageApi"]
    scope = api["allowed"]
    need([b["id"] for b in scope["buckets"] or []] == [bucket]
         and set(scope["capabilities"]) == capabilities and scope["namePrefix"] == "copies/",
         "Check B2_" + role + "_KEY scope and B2_BUCKET_ID")

    def call(operation, **args):
        return request(api["apiUrl"] + "/b2api/v4/" + operation, doc["authorizationToken"],
                       {"bucketId": bucket, **args})
    return call


def recipient():
    try:
        key = (HERE / "recipient.txt").read_text("ascii").strip()
    except (OSError, UnicodeError):
        raise SystemExit("Check recipient.txt") from None
    need(re.fullmatch("age1[a-z0-9]{58}", key), "Replace recipient.txt with one public age recipient")
    cmd = [AGE, "-r", key]
    need(sp.run(cmd, input=b"", stdout=sp.DEVNULL, stderr=sp.DEVNULL, env={}).returncode == 0,
         "age refused recipient.txt")
    return cmd


def joined(db):
    """Which database the website says it is joined to, or "" where it does not say. Open or shut, it answers."""
    for wait in (0, 5, 15):
        time.sleep(wait)
        conn = http.client.HTTPSConnection(SITE, timeout=20)
        try:
            conn.request("GET", "/_ready")
            answer = conn.getresponse()
            need(answer.read(16) != b"closed" and answer.getheader("X-Intevia-Mode") != "check",
                 "The site is closed for a release. Nothing was copied. Start the copy again when it is open")
            said = answer.getheader(db.HOME_HEADER) or ""
            if re.fullmatch("[a-z]+:[a-z0-9]{1,40}", said):
                return said
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
    return ""


def database():
    """The one database to copy: the cluster this Machine is set to, and only while the website is joined to the same."""
    sys.path.insert(0, str(HERE))
    import fly_database as db
    try:
        wanted = db.target("production", os.getenv(db.APPROVAL))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    # The host follows from the cluster's ID, so that a move changes one setting and never two that can differ.
    os.environ["INTEVIA_POSTGRES_HOST"] = wanted.host
    for name in db.OVERRIDES:
        need(name not in os.environ, "Remove " + name)
    for name, value in {**wanted.connection, db.APPROVAL: wanted.binding,
                        "FLY_REGION": "lhr", "INTEVIA_POSTGRES_USER": "intevia_backup"}.items():
        need(os.getenv(name) == value, "Missing or invalid " + name)
    db.checked(os.environ)
    need(os.access(db.CA, os.R_OK), "Check INTEVIA_POSTGRES_SSLROOTCERT")
    said = joined(db)
    need(said, "The website did not say which database it is joined to. Nothing was copied")
    need(said == wanted.binding, f"The website is joined to {said} and this backup is set to {wanted.binding}. "
                                 f"Set {db.APPROVAL} on the backup to the website's own. Nothing was copied")
    return dict(PGHOST=wanted.host, PGPORT="5432", PGDATABASE="intevia", PGUSER="intevia_backup",
                PGPASSWORD=setting("INTEVIA_POSTGRES_PASSWORD", r"(?s).*\S.*"),
                PGSSLMODE="verify-full", PGSSLROOTCERT=db.CA, PGGSSENCMODE="disable",
                PGCONNECT_TIMEOUT="15")


def populated(env):
    """Refuse a database that is not INTEVIA's own: no organisations table, or no applied migration of its core app."""
    def answer(sql):
        done = sp.run([PSQL, "-XAtqw", "-v", "ON_ERROR_STOP=1", "-c", sql], env=env, stdout=sp.PIPE, stderr=sp.DEVNULL)
        need(done.returncode == 0, f"psql failed ({done.returncode}). Check reader grants and TLS")
        return done.stdout.decode("ascii", "replace").strip()

    need(answer("SELECT to_regclass('public.django_migrations') IS NOT NULL"
                " AND to_regclass('public.core_livingorganism') IS NOT NULL") == "t",
         "This database has no INTEVIA tables. Nothing was copied")
    # Any project built on the same framework has migration rows. Only INTEVIA has applied ones for its own core app.
    need(answer("SELECT EXISTS (SELECT FROM public.django_migrations"
                " WHERE app = 'core' AND applied IS NOT NULL)") == "t",
         "This database has no applied migration history. Nothing was copied")


def removals(env):
    """The list of removals carried out: (its bytes, None), (None, None) before its tables exist, or (None, why not).

    It is read after pg_dump has ended, so it is never older than its copy. It never raises for a failed list: the copy
    is worth keeping without it, and copy() ends the run as a failure. It names no line of the list in any message."""
    def ask(*query):
        """Run psql once. Gives back (what it printed, None), or (None, why not) where it could not run, took too
        long or failed. What psql said of the error is not kept."""
        try:
            done = sp.run([PSQL, "-XAtqw", "-v", "ON_ERROR_STOP=1", *query], env=env, stdout=sp.PIPE,
                          stderr=sp.DEVNULL, timeout=300)
        except (OSError, sp.TimeoutExpired) as exc:
            return None, "psql " + type(exc).__name__
        return (done.stdout, None) if done.returncode == 0 else (None, f"psql failed ({done.returncode}). Check reader grants")

    there, why = ask("-c", "SELECT count(*) FROM unnest(ARRAY[" + ",".join(f"'public.{t}'" for t in REMOVALS)
                     + "]) AS t(name) WHERE to_regclass(name) IS NOT NULL")
    if why:
        return None, why
    if there.strip() == b"0":
        return None, None
    if there.strip() != str(len(REMOVALS)).encode():
        return None, "some of its tables are missing"
    sys.path.insert(0, str(HERE))
    from fly_database import APPROVAL, FIRST_HOME
    home = os.getenv(APPROVAL, "")
    text, why = ask("-v", "home=" + home, "-v", "first=" + FIRST_HOME, "-f", str(HERE / "removals_list.sql"))
    if why:
        return None, why
    # The first line says how many follow. A list cut short is no list.
    lines = text.splitlines()
    try:
        first = json.loads(lines[0])
        whole = (first["list"] == "intevia-removals-carried-out" and first["lines"] == len(lines) - 1
                 and bool(home) and first["home"] == home and bool(first["site"]))
        shut = first["opened"] == "NOT_CLEARED"
    except (IndexError, KeyError, TypeError, ValueError):
        whole = shut = False
    if not whole:
        return None, "it was cut short or could not be read"
    if shut:
        return None, "this database is a restored copy, and stays shut"
    return text + b" " * (-(len(text) + 1) % BLOCK) + b"\n", None


def end(child):
    # End a child that may never finish, and wait for it briefly, so that this program can exit.
    if child.poll() is None:
        child.kill()
    try:
        child.wait(timeout=10)
    except sp.TimeoutExpired:
        pass


def encrypt(out, cmd, env):
    # Pass pg_dump's bytes to age and count them. Both children are ended however this is left.
    sent = 0
    dump = sp.Popen([DUMP, "-Fc", "-w"], env=env, stdout=sp.PIPE, stderr=sp.DEVNULL, bufsize=0)
    try:
        age = sp.Popen(cmd, stdin=sp.PIPE, stdout=out, stderr=sp.DEVNULL, env={}, bufsize=0)
        try:
            # Look every few seconds, so that encryption failing first is seen while pg_dump is silent.
            while age.poll() is None:
                if not select.select([dump.stdout], [], [], 5)[0]:
                    continue
                chunk = os.read(dump.stdout.fileno(), 1 << 20)
                if not chunk:
                    break
                sent += len(chunk)
                try:
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(age.stdin.fileno(), view):]
                except BrokenPipeError:
                    break
            try:
                age.stdin.close()
            except BrokenPipeError:
                pass
            rc = age.wait()
        finally:
            end(age)
        need(rc == 0, f"age encryption failed ({rc})")
        dump.stdout.close()
        need(dump.wait() == 0, f"pg_dump failed ({dump.returncode}). Check reader grants and TLS")
    finally:
        # The 20-minute alarm, or a failure above, leaves by this line: pg_dump is ended, never waited for without limit.
        dump.stdout.close()
        end(dump)
    return sent


def copy():
    """Make one encrypted copy of the database and send it to B2, for the day and, where asked, for the month,
    and then the list of removals.

    The settings, the public key, the database and the key for writing are checked before anything is sent.
    Where the removals tables are not there yet, it says so and ends well without a list. Any failure ends the
    run with SystemExit or another error. A copy that was sent before it stays."""
    cmd = recipient()
    env = database()
    # Before any upload, and before the writer key is used at all.
    populated(env)
    run = setting("BACKUP_RUN", "[1-9][0-9]*-[1-9][0-9]*")
    monthly = setting("BACKUP_MONTHLY", "[01]")
    month = setting("BACKUP_MONTH", time.strftime("%Y-%m", time.gmtime()))
    call = authorize("WRITER", {"writeFiles"})
    ids = set()

    def send(name, out, what):
        """Send one encrypted file to B2 under this name. SystemExit where it is empty or too large, or where B2's
        receipt does not match its name, size, SHA-1, bucket or action, or repeats an id."""
        size = out.seek(0, 2)
        need(0 < size <= LIMIT, "Ciphertext empty or over 5 GB single-upload limit")
        out.seek(0)
        sha = hashlib.file_digest(out, "sha1").hexdigest()
        upload = call("b2_get_upload_url")
        out.seek(0)
        r = request(upload["uploadUrl"], upload["authorizationToken"], out, {
            "Content-Length": str(size), "Content-Type": "application/octet-stream",
            "X-Bz-File-Name": name, "X-Bz-Content-Sha1": sha})
        ident = r.get("fileId")
        need(isinstance(ident, str) and ident.strip() and ident not in ids and
             r.get("fileName") == name and r.get("contentLength") == size and
             r.get("contentSha1") == sha and r.get("action") == "upload" and
             r.get("bucketId") == setting("B2_BUCKET_ID"), what + " B2 upload receipt mismatch")
        ids.add(ident)

    with tempfile.TemporaryFile(dir="/tmp") as out:
        # An empty dump would still encrypt to a file that is not empty, so the dump's own bytes are counted.
        need(encrypt(out, cmd, env) > 0, "pg_dump sent no bytes. Nothing was uploaded")
        # After pg_dump has ended, so that the list is never older than its copy.
        text, why = removals(env)
        for folder in (["daily", "monthly"] if monthly == "1" else ["daily"]):
            send(f"copies/{folder}/{month}/{run}.dump.age", out, folder)
    if text is not None:
        try:
            done = sp.run(cmd, input=text, stdout=sp.PIPE, stderr=sp.DEVNULL, env={}, timeout=300)
            why = None if done.returncode == 0 and done.stdout else f"age encryption failed ({done.returncode})"
        except (OSError, sp.TimeoutExpired) as exc:
            why = "age " + type(exc).__name__
    elif why is None:
        print(NO_TABLES, flush=True)
        return
    # The copy is safe by now. Without its list the run is still a failed run.
    need(why is None, f"The copy was made. Its list of removals was not: {why}")
    # In its own folder, under its copy's own month and run, so that neither is ever taken for the other.
    send(f"copies/removals/{month}/{run}.jsonl.age", io.BytesIO(done.stdout), "The copy was made. Its list of removals:")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--check-recipient"]:
            recipient()
        else:
            need(len(sys.argv) == 1, "Unexpected backup arguments")
            signal.signal(signal.SIGALRM, lambda *_: sys.exit("Backup exceeded 20 minutes"))
            signal.alarm(1200)
            copy()
    except Exception as exc:
        raise SystemExit("Backup configuration, tool or I/O failure: " + type(exc).__name__) from None
