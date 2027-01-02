from django.db import migrations


def second(apps, editor):
    with editor.connection.cursor() as cur:
        cur.execute("SELECT pg_get_functiondef('public.demo_admit()'::regprocedure)")
        before, = cur.fetchone()
        old = "'NOMINATE','SECOND','CONSENT','WITHDRAW_NOMINATION'"
        if before.count(old) != 1:
            raise RuntimeError("Unexpected demonstration admission definition")
        cur.execute(before.replace(old, "'ELECT_SECOND'"))


class Migration(migrations.Migration):
    dependencies = [("core", "0730_demonstration")]
    operations = [migrations.RunPython(second)]
