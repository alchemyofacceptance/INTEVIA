"""Read the applied schema and the runtime login before reporting readiness."""

import logging
import os

from django.conf import settings
from django.db import connection, transaction
from django.http import HttpResponse

from intevia.fly_database import APPROVAL, FIRST_HOME, HOME_HEADER, MODE_HEADER, target
from intevia.fly_notice import CONTROL

# The version of the running program, which the road to Production reads before it closes the site (direction 744).
RELEASE_HEADER = "X-Intevia-Release"


def cleared(cursor):
    """May this database open here? Only where it was made: in the first cluster, or on the test site's own volume, and as
    the database that INTEVIA made there (public.site_is_the_original, migration 0279). A restored copy brings back
    everybody whose data was removed after it was taken, so it stays shut unless the restore road proves the opening
    from that release’s own backup and records it in the database (direction 311; capture AQX, migration 0530)."""
    # Or the one that was restored from a release's own backup and opened by four proofs (capture AQX, migration 0530):
    # the database asks its own record of that opening. A database that was left for another never opens.
    cursor.execute("SELECT public.site_cleared(%s,%s,%s)", [os.environ.get(APPROVAL, ""), FIRST_HOME, target("test").binding])
    return cursor.fetchone()[0] is True


def numbers(cursor):
    """The numbers that are compared, for the log: a builder reads there why the site is shut."""
    cursor.execute("SELECT database_made, database_here, table_made, table_here FROM public.site_numbers()")
    return ("The database's number was %s when INTEVIA made it and is %s now. The number of the table of removals was %s and is %s now. "
            "INTEVIA made it at %s, and it is at %s" % (*cursor.fetchone(), FIRST_HOME, os.environ.get(APPROVAL, "") or "no named place"))


def shut():
    """Read now, and shut where it cannot be read."""
    try:
        with connection.cursor() as cursor:
            return not cleared(cursor)
    except Exception:
        logging.getLogger(__name__).error("Could not read whether this database is a copy.")
        return True


def note_the_day():
    # When a release first opens here, for the page that says what changed. It never keeps the site shut.
    try:
        from core import release_days
        with transaction.atomic():
            with connection.cursor() as cursor:
                # Fly waits eight seconds for this page. A lock, a slow disk or a silent second copy must not use them up.
                cursor.execute("SET LOCAL statement_timeout='1s'; SET LOCAL synchronous_commit=off")
            release_days.opened()
        return True
    except Exception:
        logging.getLogger(__name__).error("Could not note the day of this release.")
        return False


class Readiness:
    def __init__(self, get_response):
        """Keep the next step of the site, and start shut."""
        self.next = get_response
        self.noted = False
        self.open = False  # Until it is open each request asks. Then each look at the readiness page asks again.

    def __call__(self, request):
        """Answer the readiness page, and keep every other page shut until this database is known to be the
        original.

        The release's own notice goes through first, open or shut. Other pages get 503 while the site is shut or
        only being checked. Once a look has found the site open, this program does not ask again for them until the
        readiness page is read.

        "/_ready" says "ready" only where the database is the original, the version, login, grants and migrations
        are as they should be, and all of that could be read. Else it answers 503 and the cause goes to the log
        alone. Grants or migrations that are wrong make it 503, and do not shut the other pages. A database that
        cannot be read there leaves them as they were."""
        if request.path_info == CONTROL:
            return self.next(request)  # The release's own signed notice. It reads the clock and no person, and a shut site takes it too.
        request.get_host()
        if request.path != "/_ready":
            self.open = self.open or not shut()
            if os.environ.get("INTEVIA_MODE") == "check" or not self.open:
                from intevia.fly_maintenance import HEADERS, PAGE, REFUSED
                return HttpResponse(REFUSED if request.method == "POST" else PAGE,
                                    status=503, headers=dict(HEADERS))
            return self.next(request)
        # First of all: is it a copy? A copy shuts the pages of a program already running, whatever else is wrong with it.
        cause = "could not read whether this database is a copy"
        try:
            with connection.cursor() as cursor:
                self.open = cleared(cursor)
                # B8 must verify the schema before asking for an opening. This is readiness
                # for inspection only. Keep self.open false and every user page shut.
                inspecting = (os.environ.get("INTEVIA_MODE") == "check"
                              and os.environ.get("INTEVIA_FLY_STAGE") == "production"
                              and os.environ.get("INTEVIA_RESTORE_CHECK") == os.environ.get(APPROVAL)
                              and os.environ.get(APPROVAL, "").startswith("production:"))
                if not self.open and not inspecting:
                    cause = ("this database is a copy, or is not where INTEVIA made it. It stays shut, and nothing in INTEVIA "
                             "opens it. Do not open it. Call a builder, and read ops/backup/IF_THE_SITE_IS_A_COPY.md. "
                             + numbers(cursor))
                    raise RuntimeError
                cause = "could not check the database login and grants"
                cursor.execute("""
                    SELECT current_setting('server_version_num')::int / 10000 = 17
                       AND NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb
                       AND NOT r.rolbypassrls
                       AND NOT pg_has_role(r.oid,d.datdba,'MEMBER')
                       AND NOT EXISTS (
                           SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                           WHERE n.nspname='public' AND c.relkind IN ('r','p')
                             AND pg_has_role(r.oid,c.relowner,'MEMBER')),
                       -- A login takes the powers of every role it is in, and of every role that one is in, by one command.
                       (SELECT x.rolname FROM pg_roles x
                        WHERE x.oid<>r.oid AND pg_has_role(r.oid,x.oid,'MEMBER')
                          AND (x.rolsuper OR x.rolcreaterole OR x.rolcreatedb OR x.rolbypassrls OR x.rolname IN
                               ('pg_execute_server_program','pg_read_server_files','pg_write_server_files'))
                        ORDER BY 1 LIMIT 1),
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
                safe, through, usage, missing = cursor.fetchone()
                if safe is not True:
                    cause = "PostgreSQL version, login limits or ownership check failed"
                    raise RuntimeError
                if through is not None:
                    cause = f"website login has an administrator's powers through the role {through!r}"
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
            if os.environ.get("INTEVIA_MODE") == "live" and not self.noted:
                self.noted = note_the_day()
            response = HttpResponse("ready", content_type="text/plain")
            response[RELEASE_HEADER] = settings.INTEVIA_RELEASE
            response[MODE_HEADER] = os.environ.get("INTEVIA_MODE", "")
            response["X-Intevia-Core-Applied"] = head
        except Exception:
            logging.getLogger(__name__).error("Readiness refused. %s.", cause)
            response = HttpResponse(status=503)
        response["Cache-Control"] = "private, no-store"
        response[HOME_HEADER] = os.environ.get(APPROVAL, "")
        return response
