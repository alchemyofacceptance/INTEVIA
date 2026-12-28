"""What INTEVIA read and was not sure of is asked, with the reason beside it (direction 237).

One column of plain data, empty in every row already kept. No guard, no function and no trigger. Forward only
(practice item 340).
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0282_what_the_founder_did_to_a_clause")]
    operations = [
        migrations.AddField(model_name="constitutionfact", name="why", field=models.TextField(blank=True, default="", db_default="")),
    ]
