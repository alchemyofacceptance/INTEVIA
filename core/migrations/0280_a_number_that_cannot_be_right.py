"""A number read from a constitution that cannot be right is kept as read, apart from what INTEVIA found (direction 222).

One column of plain data. No guard, no function and no trigger. Forward only (practice item 340). A constitution
already read or approved keeps every fact it has: the column is empty on its rows.

Its number is the one direction 222 gives. On the base it was written on, the newest migration is 0241.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0320_nomination_and_answer_history")]
    operations = [
        migrations.AddField(model_name="constitutionfact", name="read_as",
                            field=models.TextField(blank=True, db_default="", default="")),
    ]
