from django.db import migrations

# Where a clause gives a casting vote and names no meeting, the founder says where it holds (direction 765, capture APK).
# The switch reads each such answer itself: voting goes on only where every one says "at meetings only" or "it does not say".
BEFORE = " AND NOT (a.rule ? 'casting_block')"
AFTER = BEFORE + """
        AND NOT EXISTS (SELECT FROM jsonb_array_elements(
              CASE WHEN jsonb_typeof(a.rule->'casting')='array' THEN a.rule->'casting' ELSE '[]'::jsonb END) said
            WHERE said->>'where' IS NULL OR said->>'where' NOT IN ('MEETING','SILENT'))"""


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.cq4_checked(bigint,uuid,jsonb,timestamptz)'::regprocedure)")
        sql, = cursor.fetchone()
        if sql.count(BEFORE) != 1 or "CQ_ESSENTIALS" not in sql:
            raise RuntimeError("Expected the check of the casting vote's scope")
        cursor.execute(sql.replace(BEFORE, AFTER), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0451_the_coordinator_asks_about_the_rules_too")]
    operations = [migrations.RunPython(install)]
