"""An acceptance of a Circle Coordinator's office that a Coordinator put away (direction 246, box 1).

One ordinary table of plain data. No database guard (house rule KQ), no trigger, no REVOKE.
Forward-only (practice item 340)."""

import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0361_coordinator_claims_and_declined_offers"),
    ]

    operations = [
        migrations.CreateModel(
            name="CircleOfficeSetAside",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("assignment", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                    to="core.contextualroleassignment")),
                ("person", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                             to="core.identity")),
                ("set_aside_at", models.DateTimeField()),
            ],
            options={"default_permissions": ()},
        ),
    ]
