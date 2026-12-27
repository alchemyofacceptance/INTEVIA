"""What the founder did to a clause is kept apart from what INTEVIA doubts, and so is how many INTEVIA found (direction 222, box 3).

Two columns of plain data. No guard, no function and no trigger. Forward only (practice item 340). Rows already kept
are not changed.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0281_every_page_of_a_clause")]
    operations = [
        migrations.AddField(model_name="constitutionimport", name="clauses_found", field=models.PositiveIntegerField(null=True)),
        migrations.AddField(model_name="constitutionclause", name="by_person", field=models.JSONField(default=list)),
    ]
