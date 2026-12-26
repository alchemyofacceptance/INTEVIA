"""One bounded forward migration in the dedicated London release Machine."""

import json
import os
import re
import secrets
import socket
import subprocess
import time
import sys
from urllib.parse import quote, quote_plus


def failure_heading(kind):
    return "Release check failed. " if kind == "code" else "Forward migration failed. "


def log_failure(stderr, env, fallback, kind="migration"):
    """Keep the exception headline on the release Machine, without the trace or SQL."""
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
    cause = fallback
    for line in text.splitlines():
        match = re.fullmatch(r"((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*): (.+)", line)
        if not match or match[1].isupper() or match[1] in ("File", "Traceback"):
            continue
        if re.search(r"(?i)://|authorization|bearer |(?:password|passfile|secret|token|key)\s*[:=]|"
                     r"\b(?:SELECT|INSERT|UPDATE|DELETE|ALTER|CREATE|DROP)\s", match[2]):
            cause = match[1] + " (sensitive detail withheld)"
        elif line.isprintable():
            cause = line[:800]
    print(failure_heading(kind) + cause, file=sys.stderr, flush=True)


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


def deliver():
    # One non-PTY SSH command, stdin only. Never send the password as an argument.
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
    if kind not in ("code", "migration"):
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
    try:
        preflight = ("import django; django.setup(); from django.db import connection; "
                     "c=connection.cursor(); c.execute('SELECT current_user,session_user'); "
                     "import os,sys; c.fetchone()==('schema_admin',os.environ['INTEVIA_POSTGRES_USER']) "
                     "or sys.exit('RoleError: The migration session did not enter schema_admin.')")
        timeout_message = f"{action} preflight exceeded the {CHECK_SECONDS}-second limit."
        subprocess.run([sys.executable, "-c", preflight], env=env, timeout=CHECK_SECONDS, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if kind == "code":
            # Approved as a release without a migration: nothing is migrated. The plan is read, and must be empty.
            timeout_message = f"Reading the migration plan exceeded the {PLAN_SECONDS}-second limit."
            subprocess.run([sys.executable, "-c", PLAN], env=env, timeout=PLAN_SECONDS, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        else:
            timeout_message = f"Migration exceeded the {MIGRATE_SECONDS}-second limit."
            subprocess.run([sys.executable, "manage.py", "migrate", "--noinput", "--verbosity", "0"],
                           env=env, timeout=MIGRATE_SECONDS, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        log_failure(error.stderr, env, f"{action} process exited with status {error.returncode}.", kind)
    except subprocess.TimeoutExpired:
        log_failure(None, env, timeout_message, kind)
    except OSError as error:
        log_failure(None, env, f"Cannot launch {action.lower()} process (OS error {error.errno}).", kind)
    else:
        return
    raise SystemExit(heading + ("Check the release plan." if kind == "code" else "Check the applied head.")) from None


if __name__ == "__main__":
    main()
