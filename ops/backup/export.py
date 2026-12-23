"""INTEVIA encrypted copy. Only the B2 request helpers also run on GitHub."""
import base64
import hashlib
import http.client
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


def database():
    sys.path.insert(0, str(HERE))
    import fly_database as db
    wanted = db.target("production", "production:3x9jv028vzp06qp7")
    for name in db.OVERRIDES:
        need(name not in os.environ, "Remove " + name)
    for name, value in {**wanted.connection, db.APPROVAL: wanted.binding,
                        "FLY_REGION": "lhr", "INTEVIA_POSTGRES_USER": "intevia_backup"}.items():
        need(os.getenv(name) == value, "Missing or invalid " + name)
    db.checked(os.environ)
    need(os.access(db.CA, os.R_OK), "Check INTEVIA_POSTGRES_SSLROOTCERT")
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
    cmd = recipient()
    env = database()
    # Before any upload, and before the writer key is used at all.
    populated(env)
    run = setting("BACKUP_RUN", "[1-9][0-9]*-[1-9][0-9]*")
    monthly = setting("BACKUP_MONTHLY", "[01]")
    month = setting("BACKUP_MONTH", time.strftime("%Y-%m", time.gmtime()))
    call = authorize("WRITER", {"writeFiles"})
    ids = set()
    with tempfile.TemporaryFile(dir="/tmp") as out:
        # An empty dump would still encrypt to a file that is not empty, so the dump's own bytes are counted.
        need(encrypt(out, cmd, env) > 0, "pg_dump sent no bytes. Nothing was uploaded")
        size = out.tell()
        need(0 < size <= LIMIT, "Ciphertext empty or over 5 GB single-upload limit")
        out.seek(0)
        sha = hashlib.file_digest(out, "sha1").hexdigest()
        for folder in (["daily", "monthly"] if monthly == "1" else ["daily"]):
            name = f"copies/{folder}/{month}/{run}.dump.age"
            upload = call("b2_get_upload_url")
            out.seek(0)
            r = request(upload["uploadUrl"], upload["authorizationToken"], out, {
                "Content-Length": str(size), "Content-Type": "application/octet-stream",
                "X-Bz-File-Name": name, "X-Bz-Content-Sha1": sha})
            ident = r.get("fileId")
            need(isinstance(ident, str) and ident.strip() and ident not in ids and
                 r.get("fileName") == name and r.get("contentLength") == size and
                 r.get("contentSha1") == sha and r.get("action") == "upload" and
                 r.get("bucketId") == setting("B2_BUCKET_ID"), folder + " B2 upload receipt mismatch")
            ids.add(ident)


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
