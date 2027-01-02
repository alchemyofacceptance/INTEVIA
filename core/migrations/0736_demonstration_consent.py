"""Allow the founder's paired press for the nominee's own native acceptance."""
from django.db import migrations


def admit_consent(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.demo_admit()'::regprocedure)")
        definition, = cursor.fetchone()
        old = "'ELECT_SECOND'"
        if definition.count(old) != 1:
            raise RuntimeError("Unexpected demonstration admission definition")
        cursor.execute(definition.replace(old, old + ",'ELECT_CONSENT'"))


class Migration(migrations.Migration):
    dependencies = [("core", "0735_demonstration_wait")]
    operations = [migrations.RunPython(admit_consent)]
