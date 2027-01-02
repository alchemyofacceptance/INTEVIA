"""Credit the founder's first project start, independent of later assignments."""
from django.db import migrations


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.pubcourse_demo_steps_pending_join(bigint)'::regprocedure)")
        definition, = cursor.fetchone()
        for old, new in (
            ("SELECT 'project_started', w.given_at", "SELECT 'project_started', started.at"),
            ("JOIN core_servicework w ON w.project_id=p.id AND w.given_at<=d.until_at",
             """JOIN core_servicework w ON w.project_id=p.id AND NOT w.alone
            JOIN core_serviceworkstep started ON started.project_id=p.id AND started.kind='STARTED'
                AND started.by_id=d.founder AND started.at<=d.until_at"""),
        ):
            if definition.count(old) != 1:
                raise RuntimeError("Unexpected public Course project witness")
            definition = definition.replace(old, new)
        cursor.execute(definition)


class Migration(migrations.Migration):
    dependencies = [("core", "0770_care_at_meetings")]
    operations = [migrations.RunPython(install)]
