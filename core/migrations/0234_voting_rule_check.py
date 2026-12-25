"""A voting rule a named person has said is right, beside the whole clause (direction 196, box 1; capture XF).

One table of plain data and its two checks. No guard, no function and no trigger. Forward only (practice item 340).

Its number is the one direction 196 gives. In the tree it was written on (version 18) the newest migration is
0220; the Vision Chamber sets its place among 0221 to 0233 when the lines are joined.
"""

import django.db.models.deletion
from django.db import migrations, models

import core.models


class Migration(migrations.Migration):
    dependencies = [("core", "0220_voting_rule_choice_rounding")]
    operations = [
        migrations.CreateModel(
            name="VotingRuleCheck",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("body", models.CharField(max_length=8)),
                ("line", models.CharField(max_length=12)),
                ("clause_number", models.CharField(blank=True, db_default="", default="", max_length=40)),
                ("clause_words", models.TextField(blank=True, db_default="", default="")),
                ("rule", models.JSONField()),
                ("checked_at", core.models.ClockDateTimeField(auto_now_add=True)),
                ("checked_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                 to="core.identity")),
                ("clause", models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                             to="core.constitutionclause")),
                ("living_organism", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                      to="core.livingorganism")),
            ],
            options={"ordering": ("id",), "default_permissions": ()},
        ),
        migrations.AddConstraint(
            model_name="votingrulecheck",
            constraint=models.CheckConstraint(condition=models.Q(("body__in", ["BOARD", "MEMBERS"])),
                                              name="voting_rule_check_body")),
        migrations.AddConstraint(
            model_name="votingrulecheck",
            constraint=models.CheckConstraint(condition=models.Q(("line__in", ["take_part", "carried"])),
                                              name="voting_rule_check_line")),
    ]
