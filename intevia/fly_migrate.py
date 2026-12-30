"""One bounded forward migration in the dedicated London release Machine."""

import json
import math
from pathlib import Path
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import sys
from urllib.parse import quote, quote_plus


def failure_heading(kind):
    return "Release check failed. " if kind == "code" else "Forward migration failed. "


# One line of our own for the runner, beside the sentence with the reason. It holds two names and a type of error.
NOTE = "INTEVIA migration note. Stopped: {stopped}. Last done: {done}. Error type: {error}."
# Public diagnostics use a closed vocabulary. Printed words and exception class names can be personal data.
ERRORS = ("IntegrityError", "ValueError", "RuntimeError", "TypeError", "KeyError", "TimeoutError", "OSError",
          "MemoryError", "KeyboardInterrupt", "PermissionError", "ModuleNotFoundError", "ImportError",
          "django.db.migrations.exceptions.InconsistentMigrationHistory", "django.core.exceptions.ImproperlyConfigured",
          "psycopg.errors.UniqueViolation", "psycopg.errors.ForeignKeyViolation", "psycopg.OperationalError",
          "django.db.utils.IntegrityError", "django.db.utils.ProgrammingError", "django.db.utils.DataError",
          "django.db.utils.OperationalError", "django.db.utils.DatabaseError", "django.db.utils.NotSupportedError")
# Release Machine only. No object names or driver messages cross the process boundary.
DATABASE_STOPS = {
    49: "The database has a migration history table. Nothing was changed in the database.",
    50: "The database contains a table, view, sequence or other relation. Nothing was changed in the database.",
    51: "The database contains a function or procedure. Nothing was changed in the database.",
    52: "The database contains a type. Nothing was changed in the database.",
    53: "The database contains an extra schema. Nothing was changed in the database.",
    54: "The database contains an unexpected extension or object. Nothing was changed in the database.",
    55: "No recorded migration was found. This release needs an existing database. Nothing was changed in the database.",
    56: "The database contents could not be verified. Nothing was changed in the database.",
}


# What Fly puts into every database of its managed cluster. Its page docs.fly.io/postgres/extensions.md names
# pg_stat_monitor and pgaudit as always on. The pooler's schema is inferred from the _pgbouncer login's search path.
MANAGED = ("pg_stat_monitor", "pgaudit", "pg_stat_statements")
POOLER = "pgbouncer"
# PostgreSQL reserves OIDs below FirstNormalObjectId for initial objects. Never exempt
# a name prefix or a role. Admit Fly's extensions by membership, and the pooler's schema
# only with what the first superuser (OID 10) owns there. No login of ours can own that.
CONTENTS = """
WITH allowed AS (
    SELECT oid FROM pg_catalog.pg_extension WHERE extname = 'plpgsql' OR extname = ANY(%s)
), pooler AS (
    SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = ANY(%s) AND nspowner = 10
), objects(classid, objid, refusal) AS (
    SELECT 'pg_catalog.pg_class'::regclass, oid, 50 FROM pg_catalog.pg_class
        WHERE relowner <> 10 OR relnamespace NOT IN (SELECT oid FROM pooler)
    UNION ALL SELECT 'pg_catalog.pg_proc'::regclass, oid, 51 FROM pg_catalog.pg_proc
        WHERE proowner <> 10 OR pronamespace NOT IN (SELECT oid FROM pooler)
    UNION ALL SELECT 'pg_catalog.pg_type'::regclass, oid, 52 FROM pg_catalog.pg_type
        WHERE typowner <> 10 OR typnamespace NOT IN (SELECT oid FROM pooler)
    UNION ALL SELECT classid, objid, 54 FROM pg_catalog.pg_depend
        WHERE refclassid = 'pg_catalog.pg_namespace'::regclass
          AND classid <> 'pg_catalog.pg_extension'::regclass
          AND refobjid NOT IN (SELECT oid FROM pooler)
)
SELECT CASE
  WHEN EXISTS (SELECT FROM pg_catalog.pg_class WHERE relname = 'django_migrations') THEN 49
  WHEN EXISTS (SELECT FROM pg_catalog.pg_namespace
               WHERE nspname NOT IN ('public','pg_catalog','information_schema','pg_toast')
                 AND nspname !~ '^pg_(toast_)?temp_[0-9]+$' AND oid NOT IN (SELECT oid FROM pooler)) THEN 53
  WHEN EXISTS (SELECT FROM pg_catalog.pg_extension WHERE oid NOT IN (SELECT oid FROM allowed)) THEN 54
  ELSE (SELECT min(refusal) FROM objects o WHERE objid >= 16384 AND NOT EXISTS (
        SELECT FROM pg_catalog.pg_depend d WHERE d.classid = o.classid AND d.objid = o.objid
          AND d.refclassid = 'pg_catalog.pg_extension'::regclass AND d.deptype = 'e'
          AND d.refobjid IN (SELECT oid FROM allowed)))
END
"""


def database_check(cursor, begin, production):
    if begin:
        cursor.execute(CONTENTS, [list(MANAGED), [POOLER]] if production else [[], []])
        return cursor.fetchone()[0] or 0
    # A stray object or an empty recorder cannot authorise an ordinary bootstrap.
    cursor.execute("""SELECT EXISTS (SELECT FROM pg_catalog.pg_class c
                      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                      WHERE n.nspname = 'public' AND c.relname = 'django_migrations'
                        AND c.relkind = 'r' AND pg_catalog.pg_table_is_visible(c.oid))""")
    if not cursor.fetchone()[0]:
        return 55
    cursor.execute("SELECT EXISTS (SELECT FROM public.django_migrations)")
    return 0 if cursor.fetchone()[0] else 55


def preflight():
    import django
    from django.db import connection, transaction
    django.setup()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("SELECT current_user, session_user, current_database()")
        if cursor.fetchone() != ("schema_admin", os.environ["INTEVIA_POSTGRES_USER"], "intevia"):
            sys.exit("RoleError: The migration session did not enter schema_admin.")
        try:
            stop = database_check(cursor, os.environ[KIND] == "begin", os.environ["INTEVIA_FLY_STAGE"] == "production")
        except Exception:
            return 56
        if not stop and os.environ[KIND] != "code":
            # How many are to run. It is for the log alone, so nothing here stops a release.
            try:
                from django.db.migrations.executor import MigrationExecutor
                plan = MigrationExecutor(connection)
                print("PLAN", len(plan.migration_plan(plan.loader.graph.leaf_nodes())), flush=True)
            except Exception:
                pass
        return stop


REFUSALS = (
    *DATABASE_STOPS.values(),
    "Wrong release app or stage.",
    "Release region must be London.",
    "Unexpected app secrets on receiver.",
    "Wrong migration login.",
    "Unknown kind of release.",
    "Remove the database connection override.",
    "Database target belongs to a different stage.",
    "Pooled hosts and database URLs are forbidden. Use the direct host.",
    "Database host does not match the approved cluster.",
    "Database host is not the approved direct endpoint.",
    "Unexpected CA setting on the private test volume.",
    "Unknown database stage.",
    "Check INTEVIA_DATABASE_TARGET. Test uses only its private volume.",
    "Set INTEVIA_DATABASE_TARGET for production.",
    "Check INTEVIA_DATABASE_TARGET. Expected the production stage.",
    "Check INTEVIA_DATABASE_TARGET. Use one cluster ID of 8 to 32 lower-case letters or digits.",
    "Wrong database region. Use London.",
    "RoleError: The migration session did not enter schema_admin.",
    "PlanError: This release holds a migration, and it was approved as a release without one.",
    "The reason is in the log of the release Machine at Fly.",
)
OWN = re.compile(r"(?:Forward migration|Release check) failed\. ("
                 + "|".join(map(re.escape, REFUSALS))
                 + r"|Wrong database setting\. Check INTEVIA_(?:DATABASE_TARGET|FLY_STAGE|DATABASE_ENGINE|"
                 r"POSTGRES_(?:DB|HOST|PORT|SSLMODE|SSLROOTCERT))\."
                 r"|(?:Release check|Migration) process exited with status -?[0-9]{1,4}\."
                 r"|(?:Release check preflight|Migration(?: preflight)?|Reading the migration plan) exceeded the [0-9]{1,4}-second limit\."
                 r"|Cannot launch (?:migration|release check) process \(OS error (?:\d{1,4}|None)\)\.)"
                 r"(?: Error type: (" + "|".join(map(re.escape, ERRORS)) + r")\.)?", re.ASCII)


def migration_name(value):
    """Return the name only for core followed by a dot, four digits, an underscore and 1 to 115 ASCII
    word characters, with a corresponding Python file in this checkout. Otherwise return None."""
    if isinstance(value, str) and re.fullmatch(r"core\.[0-9]{4}_\w{1,115}", value, re.ASCII):
        try:
            if (Path(__file__).resolve().parents[1] / "core/migrations" / (value[5:] + ".py")).is_file():
                return value
        except OSError:
            pass
    return None


# How the release Machine ended, as its exit code. Fly lists it with the Machine's events, so it can be read when
# the log cannot. An unclassified exit does not locate the failure.
EXITS = {**DATABASE_STOPS,
         41: "The check before the migration failed.",
         42: "The check before the migration ran over its time.",
         43: "The migration command failed.",
         44: "The migration ran over its time.",
         45: "A child process on the release Machine ended on a signal.",
         46: "An operating system error interrupted the command or its launch.",
         47: "The release was approved as one without a migration. Its plan could not be read, or it holds one.",
         48: "Reading the migration plan ran over its time."}


class Ended(SystemExit):
    """A bad end with an exit code of its own. ``status`` is one of the codes in EXITS. Python alone would end
    with 1: the block at the foot of this file prints the words and ends with ``status``."""

    def __init__(self, message, status):
        """Keep the words of the refusal, and the exit code beside them."""
        super().__init__(message)
        self.status = status


def log_failure(stderr, env, fallback, kind="migration", stdout=None):
    """Print the progress note, optional detail and cause to standard error. The note keeps the last
    recognised error type. Only the fallback cause gets a type suffix.

    Replace the listed forms of the configured values before scanning stderr.
    Use the last eligible detail, skipping uppercase labels, File and Traceback. Limit printable detail to
    800 characters and withhold the body on a sensitive match. Omit detail equal to the cause. The detail
    may still contain personal data and stays on Fly. An empty configured value checked here discards stderr.
    The caller supplies the final closing line separately."""
    text = (stderr or b"").decode("utf-8", "replace")
    for key in ("INTEVIA_POSTGRES_PASSWORD", "DJANGO_SECRET_KEY",
                "INTEVIA_APPLICATION_LINK_SIGNING_KEY", "INTEVIA_SECOND_STEP_KEY"):
        if key == "INTEVIA_SECOND_STEP_KEY" and key not in env:
            continue
        value = env[key]
        if not value:
            text = ""
            break
        variants = {value, repr(value)[1:-1], json.dumps(value)[1:-1],
                    quote(value, safe=""), quote_plus(value), value.replace("'", "''"),
                    value.replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")}
        if key == "INTEVIA_SECOND_STEP_KEY":
            variants.add(value.split(":", 1)[-1])
        for variant in sorted(variants, key=len, reverse=True):
            text = text.replace(variant, "[redacted]")
    # Ignore source, traceback frames, database detail, connection strings and context.
    cause, kind_of_error, detail = fallback, "none", None
    for line in text.splitlines():
        match = re.fullmatch(r"((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*): (.+)", line)
        if not match or match[1].isupper() or match[1] in ("File", "Traceback"):
            continue
        if re.search(r"(?i)://|authorization|bearer |(?:password|passfile|secret|token|key)\s*[:=]|"
                     r"\b(?:SELECT|INSERT|UPDATE|DELETE|ALTER|CREATE|DROP)\s", match[2]):
            detail = match[1] + " (sensitive detail withheld)"
        elif line.isprintable():
            detail = line[:800]
        if OWN.fullmatch(failure_heading(kind) + line):
            cause = line
        if match[1] in ERRORS:
            kind_of_error = match[1]  # A later line that is no type of error does not take this away.
    done, stopped = progress(stdout)
    print(NOTE.format(stopped=stopped, done=done, error=kind_of_error), file=sys.stderr, flush=True)
    if detail and detail != cause:
        print("Detail, kept in this log alone: " + detail, file=sys.stderr, flush=True)
    typed = f" Error type: {kind_of_error}." if kind_of_error != "none" and cause == fallback else ""
    print(failure_heading(kind) + cause + typed, file=sys.stderr, flush=True)


def progress(stdout):
    """Return the last inferred completion and the last start without a matching OK, in that order.
    A new Applying line implies the previous step finished. For the final start, look for an OK line
    in the remaining output. Return "none" for missing or unrecognised names. This is diagnostic output."""
    done, stopped = "none", "none"
    text = (stdout or b"").decode("utf-8", "replace")
    found = list(re.finditer(r"^ *Applying (\w{1,60}\.\w{1,120})\.\.\.", text, re.MULTILINE))
    if found:
        *before, last = found
        done = before[-1][1] if before else "none"  # The next one begins only after this one ended well.
        if re.search(r"^ OK\r?$", text[last.end():], re.MULTILINE):
            done = last[1]
        else:
            stopped = last[1]
    return migration_name(done) or "none", migration_name(stopped) or "none"


# What the release Machine says of its migrations: one line at each tenth, and one at the end. Numbers alone, no names and no data.
PACE = "INTEVIA migration pace. Done: {done} of {total}. Seconds: {seconds}. Seconds for the rest at this pace: {rest}."
OVER = " At this pace the rest does not fit the limit of {limit} seconds."
COUNT = "INTEVIA migration count. Seconds: {seconds}. Ran: {ran} of {total}. Worked: {worked}. Stolen: {stolen}. Throttled: {throttled}."
UNSEEN = "not seen"


def counters():
    seen = dict(worked=None, stolen=None, throttled=None)
    try:
        # proc(5): user, nice, system, idle, iowait, irq, softirq, steal, in clock ticks since the Machine began.
        ticks = [int(x) / os.sysconf("SC_CLK_TCK") for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
        seen.update(worked=ticks[0] + ticks[1] + ticks[2] + ticks[5] + ticks[6], stolen=ticks[7])
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    try:
        # Fly slows a Machine from outside it. This counter is the Machine's own, and may not show that.
        found = re.search(r"^throttled_usec (\d+)$", Path("/sys/fs/cgroup/cpu.stat").read_text(), re.MULTILINE)
        seen["throttled"] = int(found[1]) / 1e6 if found else None
    except OSError:
        pass
    return seen


def planned(looked):
    try:
        return int(re.search(rb"^PLAN (\d{1,6})\r?$", looked.stdout, re.MULTILINE)[1])
    except (AttributeError, TypeError):
        return None  # It is for the log alone. With no count the migrations run all the same.


def pace_log(line):
    # Progress is optional. A full or broken Fly log pipe must never stop the pipe reader.
    try:
        fd = sys.stderr.fileno()
    except (AttributeError, OSError):
        # In-memory stderr used by the offline tests has no descriptor.
        try:
            print(line, file=sys.stderr, flush=True)
        except OSError:
            pass
        return
    except ValueError:
        return
    try:
        blocking = os.get_blocking(fd)
        os.set_blocking(fd, False)
        try:
            os.write(fd, (line + "\n").encode("ascii"))
        finally:
            os.set_blocking(fd, blocking)
    except (OSError, ValueError):
        pass


class Pace:
    def __init__(self, total):
        self.total, self.text, self.ran = total, bytearray(), 0
        self.start, self.before = time.monotonic(), counters()
        self.last = self.start
        self.source, self.sink = os.pipe()
        self.reader = threading.Thread(target=self.follow, daemon=True)
        self.reader.start()

    def follow(self):
        pending = False
        with open(self.source, "rb") as lines:
            for line in lines:
                self.text.extend(line)
                pending = pending or bool(re.match(rb" *Applying \w{1,60}\.\w{1,120}\.\.\.", line))
                if pending and re.search(rb" OK\r?$", line.rstrip(b"\n")):
                    pending, self.ran = False, self.ran + 1
                    if self.ran % 10 == 0:
                        self.say()

    def say(self):
        now = time.monotonic()
        # The last ten count, not all since the start: a Machine that is being slowed shows there first.
        each, self.last = (now - self.last) / 10, now
        rest = math.ceil((self.total - self.ran) * each) if self.total is not None else None
        line = PACE.format(done=self.ran, total="not known" if self.total is None else self.total, seconds=round(now - self.start),
                           rest="not known" if rest is None else rest)
        if rest is not None and now - self.start + rest > MIGRATE_SECONDS:
            line += OVER.format(limit=MIGRATE_SECONDS)
        pace_log(line)

    def end(self):
        os.close(self.sink)
        self.reader.join(5)
        if self.reader.is_alive():
            return  # No final count if the transcript has not finished draining.
        after = counters()
        used = {k: UNSEEN if v is None or self.before[k] is None else f"{v - self.before[k]:.1f} s" for k, v in after.items()}
        pace_log(COUNT.format(seconds=f"{time.monotonic() - self.start:.1f}", ran=self.ran,
                              total="not known" if self.total is None else self.total, **used))


CHANNEL = "/tmp/intevia-release.sock"
# Each limit leaves three times the worst on record. Loading the application took up to 30.3 seconds
# on a Machine of this size, and migrating an empty database took 418.9 (20 and 23 December 2026).
# The three together stay under the runner's wait, FORWARD_SECONDS in ops/fly/release.py.
# RECEIVE_SECONDS is one limit for the whole wait for the login, from listening to the last byte.
RECEIVE_SECONDS = 120
# The sender's whole limit, under the 40 seconds the runner gives its command (cli in ops/fly/release.py).
DELIVER_SECONDS = 30
CHECK_SECONDS = 95
MIGRATE_SECONDS = 1260
# A release without a migration runs no migration. It reads the plan across every app and stops if the plan
# holds anything. Its time is loading the application, as the check's is.
PLAN_SECONDS = 95
KIND = "INTEVIA_RELEASE_KIND"
PLAN = ("import django; django.setup(); from django.db import connection; "
        "from django.db.migrations.executor import MigrationExecutor; e=MigrationExecutor(connection); "
        "import sys; e.migration_plan(e.loader.graph.leaf_nodes()) and "
        "sys.exit('PlanError: This release holds a migration, and it was approved as a release without one.')")


def left(end, most=10):
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("The login did not arrive within the limit.")
    return min(most, remaining)


def hand_over():
    """Read and validate one JSON string on standard input before starting the DELIVER_SECONDS clock.
    Retry a missing socket or a refused connection while time remains. Send once after connecting.
    Return on the receiver's acknowledgement before the deadline. Otherwise exit with 1 or raise an error.
    A missing acknowledgement does not establish whether the login arrived."""
    data = json.loads(sys.stdin.buffer.readline(8192)).encode()
    if not 0 < len(data) <= 4096:
        raise SystemExit(1)
    end = time.monotonic() + DELIVER_SECONDS
    while time.monotonic() < end:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(left(end))
            try:
                client.connect(CHANNEL)
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(left(end, .2))
                continue
            # Once connected, never repeat the send, even if the acknowledgement is lost.
            client.settimeout(left(end))
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)
            client.settimeout(left(end))
            if client.recv(1) != b"1" or time.monotonic() >= end:
                raise SystemExit(1)
            return
    raise SystemExit(1)


def deliver():
    """Hand the login over once (hand_over). A wait that runs out says so in the sender's own words, so that the log
    does not take it for the receiver's."""
    try:
        hand_over()
    except TimeoutError:
        # The sender's own words: left() speaks for the receiver.
        raise TimeoutError("The login was not handed over within the sender's limit.") from None


def receive():
    end = time.monotonic() + RECEIVE_SECONDS
    os.umask(0o077)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(CHANNEL)
        server.listen(1)
        server.settimeout(left(end, RECEIVE_SECONDS))
        conn, _ = server.accept()
        os.unlink(CHANNEL)
        with conn:
            data = b""
            while len(data) <= 4096:
                conn.settimeout(left(end))
                part = conn.recv(4097 - len(data))
                if not part:
                    break
                data += part
            if not 0 < len(data) <= 4096:
                raise SystemExit(1)
            conn.settimeout(left(end))
            conn.sendall(b"1")
            left(end)
            return data.decode()


def main():
    if sys.argv[1:] == ["deliver"]:
        return deliver()
    from intevia import fly_database
    kind = os.environ.get(KIND, "migration")
    heading = failure_heading(kind)
    action = "Release check" if kind == "code" else "Migration"
    stage = os.environ.get("INTEVIA_FLY_STAGE", "")
    app = "intevia-alpha-release-" + stage
    if stage not in ("test", "production") or os.environ.get("FLY_APP_NAME") != app:
        raise SystemExit(heading + "Wrong release app or stage.")
    if os.environ.get("FLY_REGION") != "lhr":
        raise SystemExit(heading + "Release region must be London.")
    if any(k in os.environ for k in ("DJANGO_SECRET_KEY", "INTEVIA_APPLICATION_LINK_SIGNING_KEY",
                                     "INTEVIA_SECOND_STEP_KEY", "INTEVIA_SECOND_STEP_KEY_PREVIOUS",
                                     "INTEVIA_POSTGRES_PASSWORD",
                                     "INTEVIA_SES_TEST_USERNAME", "INTEVIA_SES_TEST_PASSWORD",
                                     "INTEVIA_SES_PRODUCTION_USERNAME", "INTEVIA_SES_PRODUCTION_PASSWORD")):
        raise SystemExit(heading + "Unexpected app secrets on receiver.")
    if not re.fullmatch(r"migrate_[0-9]+", os.environ.get("INTEVIA_POSTGRES_USER", "")):
        raise SystemExit(heading + "Wrong migration login.")
    # The runner says which kind of release was approved. An older runner says nothing, and migrates as before.
    if kind not in ("code", "migration", "begin"):
        raise SystemExit(heading + "Unknown kind of release.")
    try:
        target = fly_database.checked(os.environ)
    except ValueError as error:
        raise SystemExit(heading + str(error)) from None
    env = {k: os.environ[k] for k in ("PATH", "FLY_APP_NAME", "FLY_REGION", "INTEVIA_POSTGRES_USER")}
    env.update(DJANGO_SETTINGS_MODULE="intevia.fly_settings",
               DJANGO_SECRET_KEY=secrets.token_urlsafe(64),
               INTEVIA_APPLICATION_LINK_SIGNING_KEY=secrets.token_urlsafe(64),
               # Migration children import website settings but never receive app secrets.
               INTEVIA_SECOND_STEP_KEY="1:" + secrets.token_hex(32),
               ALLOWED_HOSTS=app + ".fly.dev", CSRF_TRUSTED_ORIGINS="https://" + app + ".fly.dev",
               INTEVIA_POSTGRES_PASSWORD=receive())
    env.update(target.connection)
    env[fly_database.APPROVAL] = target.binding
    failed, late, pace = 41, 42, None
    try:
        probe = "from intevia.fly_migrate import preflight; raise SystemExit(preflight())"
        timeout_message = f"{action} preflight exceeded the {CHECK_SECONDS}-second limit."
        looked = subprocess.run([sys.executable, "-c", probe], env={**env, KIND: kind}, timeout=CHECK_SECONDS, check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if kind == "code":
            # Approved as a release without a migration: nothing is migrated. The plan is read, and must be empty.
            failed, late = 47, 48
            timeout_message = f"Reading the migration plan exceeded the {PLAN_SECONDS}-second limit."
            subprocess.run([sys.executable, "-c", PLAN], env=env, timeout=PLAN_SECONDS, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        else:
            failed, late = 43, 44
            timeout_message = f"Migration exceeded the {MIGRATE_SECONDS}-second limit."
            # Its output is kept here to read the names of the migrations (progress), and is never printed.
            pace = Pace(planned(looked))
            try:
                subprocess.run([sys.executable, "manage.py", "migrate", "--noinput", "--verbosity", "1"],
                               env={**env, "PYTHONUNBUFFERED": "1"}, timeout=MIGRATE_SECONDS, check=True, stdout=pace.sink,
                               stderr=subprocess.PIPE)
            finally:
                pace.end()
    except subprocess.CalledProcessError as error:
        if failed == 41 and error.returncode in DATABASE_STOPS:
            raise Ended(heading + DATABASE_STOPS[error.returncode], error.returncode) from None
        status = 45 if error.returncode < 0 else failed
        log_failure(error.stderr, env, f"{action} process exited with status {error.returncode}.", kind, pace and pace.text or error.stdout)
    except subprocess.TimeoutExpired as error:
        status = late
        log_failure(None, env, timeout_message, kind, pace and pace.text or error.stdout)
    except OSError as error:
        status = 46
        log_failure(None, env, f"Cannot launch {action.lower()} process (OS error {error.errno}).", kind)
    else:
        return
    raise Ended(heading + ("Check the release plan." if kind == "code" else "Check the applied head."), status) from None


if __name__ == "__main__":
    try:
        main()
    except Ended as end:
        print(end, file=sys.stderr, flush=True)
        sys.exit(end.status)
