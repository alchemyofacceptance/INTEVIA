"""Read the applied schema and the runtime login before reporting readiness."""

import logging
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
        cause = "could not check the database login and grants"
        try:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT current_setting('server_version_num')::int / 10000 = 17
                       AND NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb
                       AND NOT r.rolbypassrls
                       AND NOT pg_has_role(r.oid,d.datdba,'MEMBER')
                       AND NOT EXISTS (
                           SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                           WHERE n.nspname='public' AND c.relkind IN ('r','p')
                             AND pg_has_role(r.oid,c.relowner,'MEMBER')),
                       has_schema_privilege(r.oid, 'public', 'USAGE'),
                       (SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                        WHERE n.nspname='public' AND c.relkind IN ('r','p','f','S')
                          AND CASE WHEN c.relkind='S' THEN
                              -- Either right allows nextval. A table needs all four separately.
                              has_sequence_privilege(r.oid,c.oid,'USAGE, UPDATE')
                          ELSE
                              has_table_privilege(r.oid,c.oid,'SELECT')
                              AND has_table_privilege(r.oid,c.oid,'INSERT')
                              AND has_table_privilege(r.oid,c.oid,'UPDATE')
                              AND has_table_privilege(r.oid,c.oid,'DELETE')
                          END IS NOT TRUE
                        LIMIT 1)
                    FROM pg_roles r, pg_database d
                    WHERE r.rolname=current_user AND d.datname=current_database()
                """)
                safe, usage, missing = cursor.fetchone()
                if safe is not True:
                    cause = "PostgreSQL version, login limits or ownership check failed"
                    raise RuntimeError
                if usage is not True:
                    cause = "website login lacks USAGE on schema public"
                    raise RuntimeError
                if missing is not None:
                    cause = f"website login lacks required grants on public.{missing!r}"
                    raise RuntimeError
                cause = "could not confirm the applied core migrations"
                head = os.environ["T1_SCHEMA"]
                cursor.execute("SELECT name FROM django_migrations WHERE app=%s", ["core"])
                # The last part is the fingerprint of every app (intevia/fly_process.py), and names no migration.
                core = [name for name in head.split(",") if not name.startswith("every_app_")]
                if not core or not set(core).issubset({r[0] for r in cursor.fetchall()}):
                    raise RuntimeError
            response = HttpResponse("ready", content_type="text/plain")
            response["X-Intevia-Core-Applied"] = head
        except Exception:
            logging.getLogger(__name__).error("Readiness refused. %s.", cause)
            response = HttpResponse(status=503)
        response["Cache-Control"] = "private, no-store"
        return response
