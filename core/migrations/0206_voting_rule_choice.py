"""What the founder said at Step 3 about a voting rule read from the constitution. Forward only.

One table of plain application data, core_votingrulechoice, with no guard: whose rule a thing read from the
constitution is, the Board's or the members', where the reader was not sure. The votes themselves are counted by
main's own settings, which are recorded when voting is switched on.
"""
import core.clock_fields
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0205_intevias_own_circles_can_open")]
    operations = [
        migrations.CreateModel(
            name="VotingRuleChoice",
            fields=[
                ("fact", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True,
                                              related_name="choice", serialize=False, to="core.constitutionfact")),
                ("whose", models.CharField(blank=True, db_default="", default="", max_length=8)),
                ("chosen_at", core.clock_fields.ClockDateTimeField(auto_now=True)),
                ("chosen_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                to="core.identity")),
            ],
            options={"default_permissions": ()},
        ),
        migrations.AddConstraint(
            model_name="votingrulechoice",
            constraint=models.CheckConstraint(condition=models.Q(("whose__in", ["", "BOARD", "MEMBERS"])),
                                              name="voting_rule_choice_whose"),
        ),
    ]
