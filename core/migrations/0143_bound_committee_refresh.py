"""Bound individual lock waits in the deferred committee and Board custody drain."""

from importlib import import_module

from django.db import migrations

from core.migrations import _clock_conversion as bodies


# 0107 and 0134 changed the producer. The drain still has 0102's exact body.
PREVIOUS = import_module("core.migrations.0102_clock_storage_0088_0095").CMT_DRAIN_CLOCK
OPEN = """
DECLARE batch jsonb; r record; stamp timestamptz:=public.intevia_clock_statement();
BEGIN
"""
CLOSE = """ RETURN NULL;
END """
if not PREVIOUS.startswith(OPEN) or not PREVIOUS.endswith(CLOSE) or PREVIOUS.count("RETURN ") != 1:
    raise RuntimeError("0143 requires the single-exit clock drain from 0102.")

# Keep the whole ordered drain, including both loops and the guarded delete.
# pg_settings gives milliseconds even when SHOW would use seconds or minutes.
BOUNDED = """
DECLARE batch jsonb; r record; stamp timestamptz; prior_ms integer; capped boolean;
BEGIN
 SELECT cfg.setting::integer INTO STRICT prior_ms
 FROM pg_catalog.pg_settings AS cfg WHERE cfg.name = 'lock_timeout';
 capped := prior_ms = 0 OR prior_ms > 1000;
 IF capped THEN
   PERFORM pg_catalog.set_config('lock_timeout', '1000ms', true);
 END IF;
 stamp := public.intevia_clock_statement();
""" + PREVIOUS[len(OPEN):-len(CLOSE)] + """ IF capped THEN
   PERFORM pg_catalog.set_config('lock_timeout', prior_ms::text, true);
 END IF;
 RETURN NULL;
EXCEPTION
 WHEN lock_not_available OR deadlock_detected THEN
   -- The block has unwound, including its LOCAL setting. Abort the parent
   -- act too. Only this diagnostic identifies a failed drain to its owner.
   RAISE EXCEPTION USING ERRCODE = SQLSTATE, MESSAGE = 'CMT_REFRESH_BUSY',
                         CONSTRAINT = 'cmt_flush';
END """
CHANGE = (("public.cmt_drain()", PREVIOUS, BOUNDED),)


def install(apps, schema_editor):
    bodies.convert(schema_editor, CHANGE)


def uninstall(apps, schema_editor):
    bodies.restore(schema_editor, CHANGE)


class Migration(migrations.Migration):
    dependencies = [("core", "0142_release_c500_settlement")]
    operations = [migrations.RunPython(install, uninstall)]
