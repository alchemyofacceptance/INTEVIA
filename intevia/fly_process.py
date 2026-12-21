"""Supervise the two trial website processes."""


import os
import signal
import subprocess
import sys
import time

PYTHON = sys.executable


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


def web(schema_fd=None):
    from intevia.wsgi import application
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from waitress import serve

    # No release evidence until all current app leaves are applied.
    executor = MigrationExecutor(connection)
    leaves = sorted(executor.loader.graph.leaf_nodes())
    if executor.migration_plan(leaves):
        raise SystemExit("Pending schema changes. Check the release step.")
    os.environ["T1_SCHEMA"] = ",".join(name for app, name in leaves if app == "core")
    connection.close()
    if schema_fd is not None:
        # Only the live web child can release the worker after its schema check.
        os.write(schema_fd, b"1")
        os.close(schema_fd)
    serve(application, host="0.0.0.0", port=8080, threads=4, expose_tracebacks=False)


def supervise():
    stopping = False
    children = {}

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    due = 0
    reader, writer = os.pipe()
    os.set_blocking(reader, False)
    schema_ok = False
    try:
        try:
            children["web"] = subprocess.Popen(
                [PYTHON, "-m", "intevia.fly_process", "web"],
                env=dict(os.environ, T1_SCHEMA_FD=str(writer)), pass_fds=(writer,))
        finally:
            os.close(writer)
        while not stopping:
            if children["web"].poll() is not None:
                raise SystemExit("The web process stopped.")
            if not schema_ok:
                try:
                    schema_ok = os.read(reader, 1) == b"1"
                except BlockingIOError:
                    time.sleep(0.5)
                    continue
                if not schema_ok:
                    raise SystemExit("Web schema check did not complete.")
            worker = children.get("worker")
            if worker and worker.poll() is not None:
                if worker.returncode:
                    raise SystemExit("The outbox process failed.")
                del children["worker"]
                due = time.monotonic() + 15
            if "worker" not in children and time.monotonic() >= due:
                children["worker"] = subprocess.Popen(
                    [PYTHON, "manage.py", "email_outbox", "work", "--limit", "100"])
            time.sleep(0.5)
    finally:
        os.close(reader)
        for child in children.values():
            if child.poll() is None:
                child.terminate()
        for child in children.values():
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
            # Surface the settings refusal once before the supervisor starts either child.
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
        fd = os.environ.pop("T1_SCHEMA_FD", None)
        web(int(fd) if fd is not None else None)
    else:
        raise SystemExit("Unknown Fly process.")
