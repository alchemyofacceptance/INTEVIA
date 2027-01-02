"""Last release step on the live website Machine: keep counts, never organisation names or keys."""
import io
import json
import os
import re
import sys

def run(dry):
    from django.core.management import call_command
    output, errors = io.StringIO(), io.StringIO()
    error = None
    try:
        call_command("open_members_discussions", dry_run=dry, stdout=output, stderr=errors)
    except Exception as exc:
        error = type(exc).__name__
    counts = re.findall(r"^Missing at start: ([0-9]+)$", output.getvalue(), re.M)
    return {"ok": error is None and len(counts) == 1,
            "missing": int(counts[0]) if len(counts) == 1 else None,
            "cause": error}


def perform():
    first = run(False)
    after = run(True)
    return {"live": True, "open": first, "dry_run": after}


def main():
    app, = sys.argv[1:]
    if os.environ.get("FLY_APP_NAME") != app or os.environ.get("INTEVIA_MODE") != "live":
        print(json.dumps({"live": False}))
        return
    sys.path.insert(0, "/app")
    os.environ["DJANGO_SETTINGS_MODULE"] = "intevia.fly_settings"
    import django
    django.setup()
    print(json.dumps(perform()))


if __name__ == "__main__":
    main()
