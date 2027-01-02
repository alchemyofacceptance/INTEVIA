"""Fly readiness must refuse a partially usable schema."""

import os
import re
import sys
import tempfile
import time
from contextlib import redirect_stdout
from importlib import import_module
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import RequestFactory, TestCase, TransactionTestCase

from intevia import fly_migrate
from intevia.fly_health import Readiness
from tests import test_law_acts as law
from tests.test_removal_count import made_here

FIRST = """from django.db import migrations
class Migration(migrations.Migration):
    operations = [migrations.RunSQL("CREATE TABLE public.made_by_the_first(id int)")]
"""
SECOND = """from django.db import migrations
E = "public.core_livingorganismevent"
class Migration(migrations.Migration):
    dependencies = [("changes_the_record", "0001_first")]
    operations = [migrations.RunSQL(f"SET LOCAL session_replication_role=replica; UPDATE {E} SET evidence_reference='forged' WHERE id=(SELECT max(id) FROM {E}); "
        f"UPDATE {E} e SET l1_commitment=public.s015_0022_digest('s015r1',public.s015_0022_l1_preimage('{E}'::regclass,to_jsonb(e))) WHERE id=(SELECT max(id) FROM {E})")]
"""


class ReadinessTests(TestCase):
    def test_the_website_is_given_every_function_that_the_code_calls(self):
        """A function whose rights were taken from everybody and that INTEVIA's code calls by name is one that migration 0334 gives to the website's own login. A new one needs a new migration, and its name in this test."""
        root = Path(__file__).resolve().parents[1]
        code = "\n".join(path.read_text(encoding="utf-8") for folder in ("core", "src", "intevia")
                         for path in (root / folder).rglob("*.py") if "migrations" not in path.parts and path.name != "record_picture.py")  # A release reads that one, with a login of its own.
        called = set(re.findall(r"\bpublic\.(\w+)\(", code))
        with connection.cursor() as cursor:
            cursor.execute("""SELECT DISTINCT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                              WHERE n.nspname='public' AND NOT has_function_privilege('pg_read_all_settings',p.oid,'EXECUTE')""")
            closed = {name for name, in cursor.fetchall()}
        given = set(re.findall(r"'public\.(\w+)\(", import_module("core.migrations.0334_the_website_may_run_its_functions").SQL))
        given.update(re.findall(r"GRANT EXECUTE ON FUNCTION public\.(\w+)\(",
                     import_module("core.migrations.0344_privacy_coordinator_office").SQL))
        self.assertEqual(called & closed, given)

    def test_a_release_is_noted_once_when_the_site_opens(self):
        """The first ready answer of an open site keeps the release's day. A check, a second start and a failure to note change nothing."""
        from core import models, release_days, what_changed
        made_here(self)
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM django_migrations WHERE app='core' ORDER BY id DESC LIMIT 1")
            head, = cursor.fetchone()

        def safe_login(execute, sql, params, many, context):
            if "FROM pg_roles" in sql:
                sql = "WITH pg_class AS (SELECT * FROM pg_catalog.pg_class WHERE false) " + sql.replace(
                    "r.rolname=current_user", "r.rolname='pg_read_all_settings'")
            return execute(sql, params, many, context)

        def look(mode):
            with patch.dict(os.environ, T1_SCHEMA=head, INTEVIA_DATABASE_TARGET="test:volume", INTEVIA_MODE=mode):
                return Readiness(self.fail)(RequestFactory().get("/_ready"))

        with connection.execute_wrapper(safe_login):
            self.assertEqual(look("check").status_code, 200)
            self.assertFalse(models.ReleaseDay.objects.exists())
            with patch.object(release_days, "opened", side_effect=RuntimeError), self.assertLogs("intevia.fly_health", level="ERROR"):
                self.assertEqual(look("live").status_code, 200)
            answer = look("live")
            self.assertEqual((answer.status_code, answer["X-Intevia-Release"]), (200, settings.INTEVIA_RELEASE))
            first = release_days.days()
            self.assertEqual(list(first), [what_changed.releases()[0].slug])
            look("live")
        self.assertEqual(release_days.days(), first)

    def test_a_day_that_cannot_be_written_yet_does_not_hold_the_ready_answer(self):
        """While the table of days is locked, the ready answer comes in time. When the lock is gone, the day is kept."""
        from core import models
        made_here(self)
        with connection.cursor() as cursor:
            cursor.execute("SELECT string_agg(name, ',') FROM django_migrations WHERE app='core'")
            head, = cursor.fetchone()

        def safe_login(execute, sql, params, many, context):
            if "FROM pg_roles" in sql:
                sql = "WITH pg_class AS (SELECT * FROM pg_catalog.pg_class WHERE false) " + sql.replace(
                    "r.rolname=current_user", "r.rolname='pg_read_all_settings'")
            return execute(sql, params, many, context)

        other = connection.copy()
        self.addCleanup(other.close)
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute("SET LOCAL idle_in_transaction_session_timeout='12s'")  # Ends the lock if the answer waits for it.
            cursor.execute("LOCK TABLE core_releaseday IN SHARE MODE")
        page = Readiness(self.fail)
        with patch.dict(os.environ, T1_SCHEMA=head, INTEVIA_DATABASE_TARGET="test:volume", INTEVIA_MODE="live"), \
                connection.execute_wrapper(safe_login):
            began = time.monotonic()
            with self.assertLogs("intevia.fly_health", level="ERROR"):
                self.assertEqual(page(RequestFactory().get("/_ready")).status_code, 200)
            self.assertLess(time.monotonic() - began, 6)  # Fly waits eight seconds (fly.production.toml).
            other.rollback()
            self.assertEqual(page(RequestFactory().get("/_ready")).status_code, 200)
        self.assertEqual(models.ReleaseDay.objects.count(), 1)

    def test_missing_writer_grant_closes_readiness(self):
        """One missing table right or an unusable sequence closes readiness until restored."""
        made_here(self)
        # Keep the owner connection. Ask PostgreSQL about a built-in non-login role
        # on just these empty fixtures. TestCase rolls back their creation and ACLs.
        def fixtures(execute, sql, params, many, context):
            if "FROM pg_roles" in sql:
                sql = """
                    WITH pg_class AS (
                        SELECT * FROM pg_catalog.pg_class
                        WHERE relname IN ('health_rows', 'health_parts', 'health_ids')
                    )
                """ + sql.replace("r.rolname=current_user", "r.rolname='pg_read_all_settings'")
            return execute(sql, params, many, context)

        request = RequestFactory().get("/_ready")
        ready = Readiness(self.fail)
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM django_migrations WHERE app='core' ORDER BY id DESC LIMIT 1")
            head, = cursor.fetchone()
            cursor.execute("CREATE TABLE public.health_rows (id integer)")
            cursor.execute("CREATE TABLE public.health_parts (id integer) PARTITION BY LIST (id)")
            cursor.execute("CREATE SEQUENCE public.health_ids")
            cursor.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.health_rows, "
                           "public.health_parts TO pg_read_all_settings")
            cursor.execute("GRANT USAGE ON SEQUENCE public.health_ids TO pg_read_all_settings")

            def accepted():
                response = ready(request)
                self.assertEqual((response.status_code, response.content), (200, b"ready"))
                self.assertEqual(response["X-Intevia-Core-Applied"], head)

            def refused(name):
                with self.assertLogs("intevia.fly_health", level="ERROR") as log:
                    response = ready(request)
                self.assertIn(name, log.output[0])
                self.assertEqual((response.status_code, response.content), (503, b""))
                self.assertNotIn("X-Intevia-Core-Applied", response)
                self.assertEqual(response["Cache-Control"], "private, no-store")

            with connection.execute_wrapper(fixtures), patch.dict(os.environ, T1_SCHEMA=head, INTEVIA_DATABASE_TARGET="test:volume"):
                accepted()
                for name, right in (("health_rows", "SELECT"), ("health_rows", "INSERT"),
                                    ("health_rows", "UPDATE"), ("health_rows", "DELETE"),
                                    ("health_parts", "INSERT")):
                    with self.subTest(table=name, right=right):
                        cursor.execute(f"REVOKE {right} ON public.{name} FROM pg_read_all_settings")
                        refused(name)
                        cursor.execute(f"GRANT {right} ON public.{name} TO pg_read_all_settings")
                        accepted()
                cursor.execute("REVOKE USAGE ON SEQUENCE public.health_ids FROM pg_read_all_settings")
                cursor.execute("GRANT SELECT ON SEQUENCE public.health_ids TO pg_read_all_settings")
                refused("health_ids")
                cursor.execute("GRANT UPDATE ON SEQUENCE public.health_ids TO pg_read_all_settings")
                accepted()

    def test_an_administrators_power_through_a_role_closes_readiness(self):
        """A website login may be in a role that is in another role. If any of them may make logins or databases, pass over row rules or reach the server's files, the site is not ready, and the log names it."""
        made_here(self)  # Release 3 asks first whether the database is a copy.
        def as_web(execute, sql, params, many, context):
            return execute(sql.replace("r.rolname=current_user", "r.rolname='health_web'"), params, many, context)
        request = RequestFactory().get("/_ready")
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM django_migrations WHERE app='core' ORDER BY id DESC LIMIT 1")
            head, = cursor.fetchone()
            for made in ("ROLE health_boss NOLOGIN", "ROLE health_middle NOLOGIN", "ROLE health_web LOGIN IN ROLE health_middle"):
                cursor.execute("CREATE " + made)
            cursor.execute("GRANT pg_read_all_data, pg_write_all_data TO health_middle")
            with connection.execute_wrapper(as_web), patch.dict(os.environ, T1_SCHEMA=head, INTEVIA_DATABASE_TARGET="test:volume"):
                self.assertEqual(Readiness(self.fail)(request).status_code, 200)
                cursor.execute("GRANT health_boss TO health_middle")
                for power in ("CREATEROLE", "CREATEDB", "BYPASSRLS", "SUPERUSER"):
                    with self.subTest(power=power):
                        cursor.execute(f"ALTER ROLE health_boss {power}")
                        with self.assertLogs("intevia.fly_health", level="ERROR") as log:
                            self.assertEqual(Readiness(self.fail)(request).status_code, 503)
                        self.assertIn("powers through the role 'health_boss'", log.output[0])
                        cursor.execute(f"ALTER ROLE health_boss NO{power}")
                self.assertEqual(Readiness(self.fail)(request).status_code, 200)
                cursor.execute("GRANT pg_execute_server_program TO health_boss")
                with self.assertLogs("intevia.fly_health", level="ERROR") as log:
                    self.assertEqual(Readiness(self.fail)(request).status_code, 503)
                self.assertIn("pg_execute_server_program", log.output[0])

    def test_a_right_given_and_taken_back_is_no_change_of_the_structure(self):
        """The release's reading of the structure is the same once a right is given and taken back, and another while it stands or once a usual right is gone."""
        import ast
        import hashlib
        import json

        # The reader is a program for the website's own Machine, so only its two functions are taken from it.
        tree = ast.parse((Path(__file__).resolve().parents[1] / "ops/fly/way_back_read.py").read_text())
        reader = dict(hashlib=hashlib, json=json)
        exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef)], []), "reader", "exec"), reader)
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE public.fly_trial (id integer)")
            cursor.execute("CREATE FUNCTION public.fly_trial() RETURNS integer LANGUAGE sql AS 'SELECT 1'")
            for thing, right in (("TABLE public.fly_trial", "SELECT"), ("FUNCTION public.fly_trial()", "EXECUTE")):
                with self.subTest(thing=thing):
                    before = reader["public_schema"](cursor)
                    cursor.execute(f"GRANT {right} ON {thing} TO pg_monitor")
                    self.assertNotEqual(reader["public_schema"](cursor), before)
                    cursor.execute(f"REVOKE {right} ON {thing} FROM pg_monitor")
                    self.assertEqual(reader["public_schema"](cursor), before)
                    cursor.execute(f"REVOKE {right} ON {thing} FROM PUBLIC, CURRENT_USER")
                    self.assertNotEqual(reader["public_schema"](cursor), before)


class OnePieceTests(TransactionTestCase):
    def test_a_release_that_changes_the_record_leaves_the_database_at_the_head_it_had(self):
        """A migration that changes an entry and makes its link again is undone with everything before it in that release."""
        with tempfile.TemporaryDirectory() as folder:
            place = Path(folder, "changes_the_record", "migrations")
            place.mkdir(parents=True)
            for file, words in ((place.parent / "__init__.py", ""), (place / "__init__.py", ""), (place / "0001_first.py", FIRST), (place / "0002_second.py", SECOND)):
                file.write_text(words, encoding="utf-8")
            law.ordinary_birth()
            said = StringIO()
            with patch.object(sys, "path", [folder, *sys.path]), patch.dict(sys.modules), redirect_stdout(said), \
                    self.settings(INSTALLED_APPS=[*settings.INSTALLED_APPS, "changes_the_record"]), self.assertRaises(SystemExit) as stop:
                fly_migrate.one_piece()
        self.assertEqual(stop.exception.code, 59)
        self.assertIn("Applying changes_the_record.0002_second... OK", said.getvalue())
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('public.made_by_the_first'), count(*) FROM django_migrations WHERE app='changes_the_record'")
            self.assertEqual(cursor.fetchone(), (None, 0))
            cursor.execute("SELECT count(*) FROM core_livingorganismevent WHERE evidence_reference='forged'")
            self.assertEqual(cursor.fetchone()[0], 0)


class RepairReaderTests(TestCase):
    # A class of its own: a test before it in the same class would leave this session writing.
    def test_who_keeps_a_repair_waiting(self):
        """A repair is not stopped by an administrator's session at rest, and is by one that writes. A release's own login changes the fingerprint of the structure."""
        import ast
        import contextlib
        import hashlib
        import io
        import json
        import sys
        from types import SimpleNamespace

        tree = ast.parse((Path(__file__).resolve().parents[1] / "ops/fly/way_back_read.py").read_text())
        asking, visitor = connection.copy(), connection.copy()  # This test's own session is the one at rest.
        self.addCleanup(asking.close)
        self.addCleanup(visitor.close)
        reader = dict(hashlib=hashlib, json=json, sys=sys, connection=asking, time=SimpleNamespace(sleep=lambda n: None))
        exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef)], []), "reader", "exec"), reader)
        reader["require_quiet"]()
        with visitor.cursor() as cursor:
            cursor.execute("BEGIN")
            cursor.execute("SELECT pg_current_xact_id()")
            with contextlib.redirect_stdout(io.StringIO()) as said, self.assertRaises(SystemExit):
                reader["require_quiet"]()
            self.assertEqual(json.loads(said.getvalue()), {"writers": True})
            cursor.execute("ROLLBACK")
        reader["require_quiet"]()
        with connection.cursor() as cursor:
            before = reader["public_schema"](cursor)
            cursor.execute("CREATE ROLE migrate_687 LOGIN IN ROLE pg_write_all_data")
            self.assertNotEqual(reader["public_schema"](cursor), before)

            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname='schema_admin'")
            if cursor.fetchone() is None:
                cursor.execute("CREATE ROLE schema_admin NOLOGIN")
            cursor.execute("CREATE TABLE public.repair_fingerprint (id integer)")
            cursor.execute("GRANT SELECT ON public.repair_fingerprint TO schema_admin")
            before = reader["public_schema"](cursor)
            cursor.execute("CREATE ROLE migrate_689 LOGIN IN ROLE schema_admin")
            self.assertEqual(reader["public_schema"](cursor, "migrate_689"), before)
            ordinary, full = reader["public_schema"](cursor, "migrate_689", both=True)
            cursor.execute("CREATE ROLE repair_extra_692 LOGIN")
            changed, extra = reader["public_schema"](cursor, "migrate_689", both=True)
            self.assertEqual(changed, ordinary)
            self.assertNotEqual(extra, full)
            cursor.execute("CREATE ROLE repair_group_692 NOLOGIN IN ROLE pg_read_all_data")
            before = reader["public_schema"](cursor, "migrate_689")
            cursor.execute("ALTER ROLE repair_group_692 LOGIN")
            self.assertNotEqual(reader["public_schema"](cursor, "migrate_689"), before)
            before = reader["public_schema"](cursor, "migrate_689")
            cursor.execute("ALTER TABLE public.repair_fingerprint ADD COLUMN name text")
            self.assertNotEqual(reader["public_schema"](cursor, "migrate_689"), before)
