"""One plain table: who held a Board office before INTEVIA, from the Coordinator's entry to main's recognition.

No rule of the database changes. The holder's confirmation and the recognition stay main's own acts
(elections.confirm_recognition, elections.recognise_incumbent); this table carries the Coordinator's entry
to the holder, and the exact record the holder confirmed back to the Coordinator. Forward only.
Human Governor, 23 December 2026, rulings WC6 and WC7, direction 134.
"""
import uuid

import core.clock_fields
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0194_board_smallest_size")]
    operations = [
        migrations.CreateModel(
            name="OfficeHolderRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("record_uuid", models.UUIDField(default=uuid.uuid4, unique=True)),
                ("office_uuid", models.UUIDField()),
                ("code", models.CharField(max_length=64)),
                ("original_body", models.CharField(max_length=120)),
                ("original_date", models.DateField()),
                ("evidence", models.CharField(max_length=200)),
                ("term_started", models.DateField()),
                ("term_ends", models.DateField()),
                ("entered_at", core.clock_fields.ClockDateTimeField(auto_now_add=True)),
                ("claim", models.JSONField(blank=True, null=True)),
                ("consent_uuid", models.UUIDField(blank=True, null=True)),
                ("confirmed_at", core.clock_fields.ClockDateTimeField(blank=True, null=True)),
                ("recognised_uuid", models.UUIDField(blank=True, null=True)),
                ("recognised_at", core.clock_fields.ClockDateTimeField(blank=True, null=True)),
                ("set_aside_at", core.clock_fields.ClockDateTimeField(blank=True, null=True)),
                ("entered_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                 to="core.identity")),
                ("holder", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                             to="core.identity")),
                ("living_organism", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                      to="core.livingorganism")),
            ],
            options={
                "default_permissions": (),
                "constraints": [models.UniqueConstraint(
                    condition=models.Q(("recognised_at__isnull", True), ("set_aside_at__isnull", True)),
                    fields=("living_organism", "office_uuid"), name="office_holder_record_one_open")],
            },
        ),
    ]
