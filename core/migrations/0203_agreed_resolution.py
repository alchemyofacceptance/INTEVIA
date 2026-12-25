"""Which resolution agreed an organisation's own document, kept beside who agreed it and when. Forward only.

One column on core_libpolicyversion, agreed_resolution, beside agreed_by and agreed_on (migration 0188): what the
person recording the document declares, in the words of their minutes. Only an own document carries one. The
table refuses every later change to a version's record, as it does for the two beside it. One column on the
founder's kept answers for the same question at Germinate.

The law's own resolution_reference (migration 0066) is not used: it must come with a resolution_effect, and for
an Article the only effect is AMENDS_ARTICLES, which a first adoption is not.
"""
from django.db import migrations, models

COLUMN = """
ALTER TABLE public.core_libpolicyversion
 ADD COLUMN agreed_resolution text,
 ADD CONSTRAINT lib_agreed_resolution CHECK (
   agreed_resolution IS NULL
   OR (origin='OWN_DOCUMENT' AND btrim(agreed_resolution)<>'' AND char_length(agreed_resolution)<=300));
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0200_board_smallest_at_every_decision")]
    operations = [
        migrations.RunSQL(COLUMN),
        migrations.AddField(model_name="foundinganswers", name="agreed_resolution",
                            field=models.CharField(blank=True, db_default="", default="", max_length=300)),
    ]
