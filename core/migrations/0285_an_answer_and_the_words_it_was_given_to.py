"""An answer about the constitution holds only for the words it was given to (direction 266).

Three columns of plain data. Each is empty in every row already kept: a copy that is open is then compared with what
INTEVIA reads now, when it is next opened, and a copy that is approved is left as it is. It follows 0300, which stands
in the tree already, so that no database has to take a migration behind one it holds. No guard, no function and no
trigger. Forward only (practice item 340).
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0300_what_a_casting_vote_means")]
    operations = [
        migrations.AddField(model_name="constitutionfact", name="given_to", field=models.TextField(blank=True, default="", db_default="")),
        migrations.AddField(model_name="constitutionfact", name="asked_again", field=models.TextField(blank=True, default="", db_default="")),
        migrations.AddField(model_name="constitutionimport", name="read_by", field=models.CharField(blank=True, default="", db_default="", max_length=20)),
    ]
