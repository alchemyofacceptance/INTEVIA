"""Read the applied schema and the runtime login before reporting readiness."""

import os

from django.db import connection
from django.http import HttpResponse


class Readiness:
    def __init__(self, get_response):
        self.next = get_response

    def __call__(self, request):
        request.get_host()
        if request.path != "/_ready":
            if os.environ.get("INTEVIA_MODE") == "check":
                from intevia.fly_maintenance import HEADERS, PAGE, REFUSED
                return HttpResponse(REFUSED if request.method == "POST" else PAGE,
                                    status=503, headers=dict(HEADERS))
            return self.next(request)
        try:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT current_setting('server_version_num')::int / 10000 = 17
                       AND NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb
                       AND NOT r.rolbypassrls
                       AND NOT pg_has_role(current_user,d.datdba,'MEMBER')
                       AND NOT EXISTS (
                           SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                           WHERE n.nspname='public' AND c.relkind IN ('r','p')
                             AND pg_has_role(current_user,c.relowner,'MEMBER'))
                    FROM pg_roles r, pg_database d
                    WHERE r.rolname=current_user AND d.datname=current_database()
                """)
                if cursor.fetchone() != (True,):
                    raise RuntimeError
                head = os.environ["T1_SCHEMA"]
                cursor.execute("SELECT name FROM django_migrations WHERE app=%s", ["core"])
                if not head or not set(head.split(",")).issubset({r[0] for r in cursor.fetchall()}):
                    raise RuntimeError
            response = HttpResponse("ready", content_type="text/plain")
            response["X-Intevia-Core-Applied"] = head
        except Exception:
            response = HttpResponse(status=503)
        response["Cache-Control"] = "private, no-store"
        return response
