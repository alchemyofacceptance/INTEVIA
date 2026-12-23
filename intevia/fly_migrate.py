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


def log_failure(stderr, env, fallback):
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
    print("Forward migration failed. " + cause, file=sys.stderr, flush=True)


CHANNEL = "/tmp/intevia-release.sock"
# Each limit leaves three times the worst on record. Loading the application took up to 30.3 seconds
# on a Machine of this size, and migrating an empty database took 418.9 (20 and 23 December 2026).
# The three together stay under the runner's wait, FORWARD_SECONDS in ops/fly/release.py.
RECEIVE_SECONDS = 120
CHECK_SECONDS = 95
MIGRATE_SECONDS = 1260


def deliver():
    # One non-PTY SSH command, stdin only. Never send the password as an argument.
    data = json.loads(sys.stdin.buffer.readline(8192)).encode()
    if not 0 < len(data) <= 4096:
        raise SystemExit(1)
    for _ in range(30):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(10)
            try:
                client.connect(CHANNEL)
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(.2)
                continue
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)
            if client.recv(1) != b"1":
                raise SystemExit(1)
            return
    raise SystemExit(1)


def receive():
    os.umask(0o077)
    with socket.socket(socket.AF_UNIX) as server:
        server.settimeout(RECEIVE_SECONDS)
        server.bind(CHANNEL)
        server.listen(1)
        conn, _ = server.accept()
        os.unlink(CHANNEL)
        with conn:
            conn.settimeout(10)
            data = conn.makefile("rb").read(4097)
            if not 0 < len(data) <= 4096:
                raise SystemExit(1)
            conn.sendall(b"1")
            return data.decode()


def main():
    if sys.argv[1:] == ["deliver"]:
        return deliver()
    from intevia import fly_database
    stage = os.environ.get("INTEVIA_FLY_STAGE", "")
    app = "intevia-alpha-release-" + stage
    if stage not in ("test", "production") or os.environ.get("FLY_APP_NAME") != app:
        raise SystemExit("Forward migration failed. Wrong release app or stage.")
    if os.environ.get("FLY_REGION") != "lhr":
        raise SystemExit("Forward migration failed. Release region must be London.")
    if any(k in os.environ for k in ("DJANGO_SECRET_KEY", "INTEVIA_APPLICATION_LINK_SIGNING_KEY",
                                     "INTEVIA_SECOND_STEP_KEY", "INTEVIA_SECOND_STEP_KEY_PREVIOUS",
                                     "INTEVIA_POSTGRES_PASSWORD",
                                     "INTEVIA_SES_TEST_USERNAME", "INTEVIA_SES_TEST_PASSWORD",
                                     "INTEVIA_SES_PRODUCTION_USERNAME", "INTEVIA_SES_PRODUCTION_PASSWORD")):
        raise SystemExit("Forward migration failed. Unexpected app secrets on receiver.")
    if not re.fullmatch(r"migrate_[0-9]+", os.environ.get("INTEVIA_POSTGRES_USER", "")):
        raise SystemExit("Forward migration failed. Wrong migration login.")
    try:
        target = fly_database.checked(os.environ)
    except ValueError as error:
        raise SystemExit(f"Forward migration failed. {error}") from None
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
        timeout_message = f"Migration preflight exceeded the {CHECK_SECONDS}-second limit."
        subprocess.run([sys.executable, "-c", preflight], env=env, timeout=CHECK_SECONDS, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        timeout_message = f"Migration exceeded the {MIGRATE_SECONDS}-second limit."
        subprocess.run([sys.executable, "manage.py", "migrate", "--noinput", "--verbosity", "0"],
                       env=env, timeout=MIGRATE_SECONDS, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        log_failure(error.stderr, env, f"Migration process exited with status {error.returncode}.")
    except subprocess.TimeoutExpired:
        log_failure(None, env, timeout_message)
    except OSError as error:
        log_failure(None, env, f"Cannot launch migration process (OS error {error.errno}).")
    else:
        return
    raise SystemExit("Forward migration failed. Check the applied head.") from None


if __name__ == "__main__":
    main()
