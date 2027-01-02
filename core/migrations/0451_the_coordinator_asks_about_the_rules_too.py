from django.db import migrations

# A Coordinator with no seat on the Board may ask it only in INTEVIA's own words, and the guard of 0304 knows the question by its
# title. The motion that names the rules (direction 752) has a second title, so such a Coordinator could not ask at all.
BEFORE = "v_title='Confirm what was entered from before INTEVIA'"
AFTER = ("v_title IN ('Confirm what was entered from before INTEVIA',"
         "'Confirm our constitution and the rules INTEVIA counts by')")


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.disc_board_asked(public.core_discpostact)'::regprocedure)")
        sql, = cursor.fetchone()
        if sql.count(BEFORE) != 1:
            raise RuntimeError("Expected the one title of the Board's confirmation")
        cursor.execute(sql.replace(BEFORE, AFTER), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0450_the_switch_trims_as_the_page_does")]
    operations = [migrations.RunPython(install)]
