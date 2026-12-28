"""Let the website's own login run the six functions that INTEVIA's code calls directly.

Migrations 0021, 0022 and 0157 take EXECUTE on them away from everybody but their owner. On the managed database the
website signs in as intevia_web, which reads and writes the tables and owns nothing. Without this it cannot found an
organisation, change a membership or keep a reading list. On a database without that login, nothing is done.

Fly's managed database refuses a grant to its own roles. It allows this one: tried on Production on 28 December 2026
and taken back at once.

Forward-only (practice item 340). No table, no trigger, no REVOKE. Safe to run twice."""

from django.db import migrations


SQL = """
DO $$
DECLARE
    fn regprocedure;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='intevia_web') THEN RETURN; END IF;
    FOREACH fn IN ARRAY ARRAY[
        'public.s015_lock_organisms(uuid[])',
        'public.s015_register_organism_lock(uuid)',
        'public.s015_effective_state(text,bigint,timestamptz,timestamptz)',
        'public.s015_refresh_governed_cache(text,bigint,timestamptz,timestamptz)',
        'public.library_private_actor()',
        'public.library_bind_personal_login(bigint)']::regprocedure[]
    LOOP
        CONTINUE WHEN has_function_privilege('intevia_web',fn,'EXECUTE');
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO intevia_web',fn);
    END LOOP;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0332_board_clarity_questions")]
    operations = [migrations.RunSQL(SQL)]
