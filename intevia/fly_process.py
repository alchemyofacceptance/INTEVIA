"""Start the website alone. Its own process sends account mail. No second program is started."""


import hashlib
import json
import os
import signal
import subprocess
import sys
import time

PYTHON = sys.executable
# The last part of what the website reports as its schema. No core migration is named like it.
EVERY_APP = "every_app_"


def schema_evidence(leaves):
    """What the website reports as its schema: the newest core migration by name, then one fingerprint of
    the newest migration of every app. Two images that report the same hold the same migrations in every
    app, so the release's comparisons of this value catch a migration wherever it is."""
    leaves = sorted(tuple(leaf) for leaf in leaves)
    every = hashlib.sha256(json.dumps(leaves, separators=(",", ":")).encode()).hexdigest()[:32]
    return ",".join([name for app, name in leaves if app == "core"] + [EVERY_APP + every])


def maintenance():
    from waitress import serve
    from intevia.fly_maintenance import HEADERS, PAGE, REFUSED

    def page(environ, start_response):
        if environ["PATH_INFO"] == "/_ready":
            start_response("200 OK", [("Content-Type", "text/plain; charset=utf-8"),
                                      ("Cache-Control", "private, no-store"), ("Retry-After", "60")])
            return [b"closed"]
        start_response("503 Service Unavailable", list(HEADERS))
        if environ["PATH_INFO"] in ("/_update-status", "/_draft-scope", "/_update-control"):
            return [b""]
        return [REFUSED if environ.get("REQUEST_METHOD") == "POST" else PAGE]
    serve(page, host="0.0.0.0", port=8080, threads=2)


def web():
    from intevia.wsgi import application
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from waitress import serve

    # No release evidence until all current app leaves are applied.
    executor = MigrationExecutor(connection)
    leaves = sorted(executor.loader.graph.leaf_nodes())
    if executor.migration_plan(leaves):
        raise SystemExit("Pending schema changes. Check the release step.")
    os.environ["T1_SCHEMA"] = schema_evidence(leaves)
    connection.close()
    # The email when work waits. Without its switch, or while a release checks the site, no thread is started.
    # The website opens without it where it cannot start: it never waits for the email, and never falls with it.
    try:
        from core.waiting_email_sending import start
        start()
    except Exception as error:
        print(f"The email when work waits did not start ({type(error).__name__}). The website opens without it.",
              file=sys.stderr, flush=True)
    try:
        from core.cancelled_event_email import start
        start()
    except Exception as error:
        print(f"The cancelled event email did not start ({type(error).__name__}). The website opens without it.",
              file=sys.stderr, flush=True)
    serve(application, host="0.0.0.0", port=8080, threads=4, expose_tracebacks=False)


def supervise():
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    # The website and nothing beside it. It checks its own schema before it serves.
    child = subprocess.Popen([PYTHON, "-m", "intevia.fly_process", "web"], env=dict(os.environ))
    try:
        while not stopping:
            if child.poll() is not None:
                raise SystemExit("The web process stopped.")
            # No second program is started. Django sends each email when its act is saved.
            time.sleep(0.5)
    finally:
        if child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


if __name__ == "__main__":
    mode, = sys.argv[1:]
    if os.environ.get("FLY_APP_NAME") not in ("intevia-alpha-test", "intevia-alpha-production"):
        raise SystemExit("Website app required.")
    if mode == "start":
        phase = os.environ.get("INTEVIA_MODE")
        if phase in ("check", "live"):
            # Surface the settings refusal once before the supervisor starts the website.
            from django.core.exceptions import ImproperlyConfigured
            try:
                from intevia import fly_settings  # noqa: F401
            except ImproperlyConfigured as error:
                if str(error).startswith("Fly Alpha did not start."):
                    raise SystemExit(str(error)) from None
                raise
        if phase == "live":
            supervise()
        elif phase == "check":
            web()
        elif phase == "closed":
            maintenance()
        else:
            raise SystemExit("Missing website mode.")
    elif mode == "supervise":
        supervise()
    elif mode == "web":
        web()
    else:
        raise SystemExit("Unknown Fly process.")
