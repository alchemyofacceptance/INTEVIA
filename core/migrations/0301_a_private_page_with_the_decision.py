"""The private link to INTEVIA's decision on a removal request (direction 304). One ordinary table: a fingerprint of the link's
secret, when the link ends and when the person saw the decision. No name, address or reason. No database guard (house
rule KQ), no trigger, no REVOKE. Forward-only (practice item 340)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0279_the_count_of_removals"),
    ]

    operations = [
        migrations.CreateModel(
            name="RemovalDecisionLink",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("digest", models.CharField(max_length=64, unique=True)),
                ("ends_at", models.DateTimeField()),
                ("seen_at", models.DateTimeField(blank=True, null=True)),
                (
                    "request",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="decision_link",
                        to="core.supportrequest",
                    ),
                ),
            ],
        ),
    ]
