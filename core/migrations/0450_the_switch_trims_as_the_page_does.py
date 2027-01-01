from django.db import migrations

# The page says a check stands while the clause's words, with the space around them taken off, are the words it was said beside.
# Python takes off every kind of space; the guard of 0421 took off four. A clause that ends in a no-break space, as pasted words
# often do, then passed every page and was refused at the switch for ever. The guard now takes off what Python's strip does.
BEFORE = "btrim(c.words,E' \\t\\n\\r')"
AFTER = ("btrim(c.words,E' \\t\\n\\x0b\\x0c\\r\\x1c\\x1d\\x1e\\x1f'||"
         "U&'\\0085\\00A0\\1680\\2000\\2001\\2002\\2003\\2004\\2005\\2006\\2007\\2008\\2009\\200A\\2028\\2029\\202F\\205F\\3000')")


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.cq4_checked(bigint,uuid,jsonb,timestamptz)'::regprocedure)")
        sql, = cursor.fetchone()
        if sql.count(BEFORE) != 1 or "CQ_ESSENTIALS" not in sql:
            raise RuntimeError("Expected the check of the essential answers")
        cursor.execute(sql.replace(BEFORE, AFTER), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0440_release_day")]
    operations = [migrations.RunPython(install)]
