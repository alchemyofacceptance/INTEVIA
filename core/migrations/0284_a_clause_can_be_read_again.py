"""A clause whose words change is read for its rules again, under the small heading it stood under (direction 237).

One column of plain data. "by_person" (0282) gets its default in the database, so that the code of the release before this
one can keep a constitution while machines are changed one after another. No guard, no function and no trigger. Forward
only (practice item 340).
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0283_why_a_number_is_not_offered")]
    operations = [
        migrations.AddField(model_name="constitutionclause", name="section", field=models.TextField(blank=True, default="", db_default="")),
        migrations.AlterField(model_name="constitutionclause", name="by_person", field=models.JSONField(
            default=list, db_default=models.Value([], output_field=models.JSONField()))),
    ]
