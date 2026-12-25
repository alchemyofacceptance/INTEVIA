"""How a share is rounded, as the founder says it where the clause does not (direction 172, box 3).

One column of plain data on the founder's choices, and its check. No guard, no function and no trigger.
Forward only (practice item 340).
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0219_quorum_number_or_share")]
    operations = [
        migrations.AddField(
            model_name="votingrulechoice", name="rounding",
            field=models.CharField(blank=True, db_default="", default="", max_length=8)),
        migrations.AddConstraint(
            model_name="votingrulechoice",
            constraint=models.CheckConstraint(condition=models.Q(("rounding__in", ["", "UP", "DOWN", "NEAREST"])),
                                              name="voting_rule_choice_rounding")),
    ]
