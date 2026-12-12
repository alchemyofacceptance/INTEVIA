"""Serve the isolated editor walk on loopback until interrupted."""
import os
import sys
from pathlib import Path
from wsgiref.simple_server import make_server

import django
from django.core.handlers.wsgi import WSGIHandler
from django.test.utils import override_settings


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "intevia.settings")
    django.setup()
    with override_settings(
        INTEVIA_EDITOR_WALK=True, ROOT_URLCONF="tools.editor_walk_urls",
        ALLOWED_HOSTS=["127.0.0.1"], DEBUG=False,
        MIDDLEWARE=["django.middleware.csrf.CsrfViewMiddleware"],
        CSRF_COOKIE_NAME="intevia_editor_walk_csrf", CSRF_COOKIE_SECURE=False,
        CSRF_COOKIE_DOMAIN=None, CSRF_COOKIE_PATH="/__walk__/editor/",
        CSRF_USE_SESSIONS=False, FORCE_SCRIPT_NAME=None,
    ):
        with make_server("127.0.0.1", 8016, WSGIHandler()) as server:
            print("Open http://127.0.0.1:8016/__walk__/editor/ · Ctrl+C to stop.", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
