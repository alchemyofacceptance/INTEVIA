from django.db import migrations


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.cq4_checked(bigint,uuid,jsonb,timestamptz)'::regprocedure)")
        sql, = cursor.fetchone()
        anchor = "AND a.rule->>'members' IN ('YES','NO')"
        if sql.count(anchor) != 1 or "CQ_ESSENTIALS" not in sql:
            raise RuntimeError("Expected the imported constitution check")
        cursor.execute(sql.replace(anchor, anchor + " AND NOT (a.rule ? 'casting_block')"), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0421_essential_answers")]
    operations = [migrations.RunPython(install)]
