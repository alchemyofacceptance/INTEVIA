"""Serve the isolated editor walk on loopback until interrupted."""
from wsgiref.simple_server import make_server

from django.core.handlers.wsgi import WSGIHandler
from django.core.management.base import BaseCommand
from django.test.utils import override_settings


class Command(BaseCommand):
    help = "Start the local Library editor walk on http://127.0.0.1:8016/__walk__/editor/."
    requires_system_checks = []

    def handle(self, *args, **options):
        # This process mounts the walk fixtures alone and forwards no session
        # or member identity to the renderer.
        with override_settings(
            INTEVIA_EDITOR_WALK=True,
            ALLOWED_HOSTS=["127.0.0.1"], DEBUG=False,
            MIDDLEWARE=["django.middleware.csrf.CsrfViewMiddleware"],
            CSRF_COOKIE_NAME="intevia_editor_walk_csrf", CSRF_COOKIE_SECURE=False,
            CSRF_COOKIE_DOMAIN=None, CSRF_COOKIE_PATH="/__walk__/editor/",
            CSRF_USE_SESSIONS=False, FORCE_SCRIPT_NAME=None,
        ):
            from tools.editor_walk_urls import walk_patterns

            with (override_settings(ROOT_URLCONF=tuple(walk_patterns())),
                  make_server("127.0.0.1", 8016, WSGIHandler()) as server):
                self.stdout.write("Open http://127.0.0.1:8016/__walk__/editor/ · Ctrl+C to stop.")
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
