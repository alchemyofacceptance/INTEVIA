"""A rule's own implementation is a consequence of settlement, not another vote."""
from django.db import migrations


def install(apps, editor):
    with editor.connection.cursor() as cur:
        cur.execute("SELECT pg_get_functiondef('public.demo_guard()'::regprocedure)")
        definition, = cur.fetchone()
        before = "'RULE_OPEN','SETTLE','REOPEN_VOTE'"
        if definition.count(before) != 1:
            raise RuntimeError("Unexpected demonstration guard")
        cur.execute(definition.replace(before, before + ",'IMPLEMENT'"))


class Migration(migrations.Migration):
    dependencies = [("core", "0731_demonstration_second")]
    operations = [migrations.RunPython(install)]
