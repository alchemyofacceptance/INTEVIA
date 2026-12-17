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
                "INTEVIA_APPLICATION_LINK_SIGNING_KEY"):
        value = env[key]
        if not value:
            text = ""
            break
        variants = {value, repr(value)[1:-1], json.dumps(value)[1:-1],
                    quote(value, safe=""), quote_plus(value), value.replace("'", "''"),
                    value.replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")}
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
        server.settimeout(120)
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
    stage = os.environ["INTEVIA_FLY_STAGE"]
    app = "intevia-alpha-release-" + stage
    if (stage not in ("test", "production") or os.environ.get("FLY_APP_NAME") != app
            or os.environ.get("FLY_REGION") != "lhr"
            or any(k in os.environ for k in ("DJANGO_SECRET_KEY", "INTEVIA_APPLICATION_LINK_SIGNING_KEY",
                                              "INTEVIA_POSTGRES_PASSWORD"))
            or not re.fullmatch(r"migrate_[0-9]+", os.environ["INTEVIA_POSTGRES_USER"])):
        raise SystemExit("Unexpected release target.")
    test = stage == "test"
    env = {k: os.environ[k] for k in ("PATH", "FLY_APP_NAME", "INTEVIA_FLY_STAGE", "INTEVIA_POSTGRES_USER")}
    env.update(DJANGO_SETTINGS_MODULE="intevia.fly_settings",
               DJANGO_SECRET_KEY=secrets.token_urlsafe(64),
               INTEVIA_APPLICATION_LINK_SIGNING_KEY=secrets.token_urlsafe(64),
               ALLOWED_HOSTS=app + ".fly.dev", CSRF_TRUSTED_ORIGINS="https://" + app + ".fly.dev",
               INTEVIA_DATABASE_ENGINE="postgresql", INTEVIA_POSTGRES_DB="intevia",
               INTEVIA_POSTGRES_HOST="intevia-test-db.internal" if test else "direct.3x9jv028vzp06qp7.flympg.net",
               INTEVIA_POSTGRES_PORT="5432", INTEVIA_POSTGRES_PASSWORD=receive(),
               INTEVIA_POSTGRES_SSLMODE="disable" if test else "verify-full",
               INTEVIA_POSTGRES_SSLROOTCERT="/etc/ssl/certs/ca-certificates.crt")
    try:
        preflight = ("import django; django.setup(); from django.db import connection; "
                     "c=connection.cursor(); c.execute('SELECT current_user,session_user'); "
                     "import os,sys; c.fetchone()==('schema_admin',os.environ['INTEVIA_POSTGRES_USER']) "
                     "or sys.exit('RoleError: The migration session did not enter schema_admin.')")
        timeout_message = "Migration preflight exceeded the 20-second limit."
        subprocess.run([sys.executable, "-c", preflight], env=env, timeout=20, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        timeout_message = "Migration exceeded the 540-second limit."
        subprocess.run([sys.executable, "manage.py", "migrate", "--noinput", "--verbosity", "0"],
                       env=env, timeout=540, check=True, stdout=subprocess.DEVNULL,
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
