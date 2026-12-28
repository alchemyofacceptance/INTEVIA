"""What "a casting vote but not a second vote" means in this organisation, as the person who checks the constitution says (direction 249).

One column of plain data, empty in every row already kept. No guard, no function and no trigger. Forward only
(practice item 340).
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0284_a_clause_can_be_read_again")]
    operations = [
        migrations.AddField(model_name="constitutionfact", name="meaning",
                            field=models.CharField(blank=True, default="", db_default="", max_length=32)),
    ]
