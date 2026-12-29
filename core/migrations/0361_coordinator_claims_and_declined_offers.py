"""A Coordinator's claim of what waits, and "Not this time" to an offer to teach (direction 239, box 1).

One ordinary table and one column of plain data. No database guard (house rule KQ), no trigger, no REVOKE.
An offer closed before this migration has no person in the new column and is told to nobody.
Forward-only (practice item 340)."""

import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0360_meeting_casting"),
    ]

    operations = [
        migrations.AddField(
            model_name="courseteachinginterest",
            name="declined_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="+", to="core.identity"),
        ),
        migrations.AddConstraint(
            model_name="courseteachinginterest",
            constraint=models.CheckConstraint(
                condition=models.Q(declined_by__isnull=True)
                | models.Q(closed_at__isnull=False, appointment__isnull=True),
                name="teaching_interest_declined",
            ),
        ),
        migrations.CreateModel(
            name="CoordinatorClaim",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("kind", models.CharField(max_length=8)),
                ("subject", models.UUIDField()),
                ("holder", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                             to="core.identity")),
                ("claimed_at", models.DateTimeField()),
                ("released_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(condition=models.Q(kind__in=("JOIN", "TEACH")),
                                           name="coordinator_claim_kind"),
                    models.UniqueConstraint(fields=("kind", "subject"),
                                            condition=models.Q(released_at__isnull=True),
                                            name="coordinator_claim_open"),
                ],
            },
        ),
    ]
