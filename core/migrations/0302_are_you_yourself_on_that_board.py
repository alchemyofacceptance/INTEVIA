"""Whether the founder is on the Board, as they say at Germinate (direction 313, his rulings AAF).

One column of plain data, empty in every row already kept: those founders were not asked. No guard, no function and
no trigger. Forward only (practice item 340).
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0285_an_answer_and_the_words_it_was_given_to")]
    operations = [
        migrations.AddField(model_name="foundinganswers", name="founder_on_board",
                            field=models.CharField(blank=True, default="", db_default="", max_length=8)),
    ]
