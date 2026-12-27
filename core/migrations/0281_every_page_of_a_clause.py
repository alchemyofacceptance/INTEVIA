"""A clause of a constitution knows its last page, and why it may be no clause at all (direction 222, box 2).

Two columns of plain data. No guard, no function and no trigger. Forward only (practice item 340). A clause already
read keeps its first page, and carries no doubt it did not have.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0280_a_number_that_cannot_be_right")]
    operations = [
        migrations.AddField(model_name="constitutionclause", name="last_page", field=models.PositiveIntegerField(null=True)),
        migrations.AddField(model_name="constitutionclause", name="doubted",
                            field=models.TextField(blank=True, db_default="", default="")),
    ]
