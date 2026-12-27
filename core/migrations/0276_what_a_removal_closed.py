"""What a removal closed, and a flag opened again (direction 236). Two ordinary application tables: each waiting thing of a
removed person that closed because of it, and each time a flag INTEVIA had closed was opened again. No database guard
(house rule KQ), no trigger, no REVOKE. Forward-only (practice item 340)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0271_a_flag_about_a_law"),
    ]

    operations = [
        migrations.CreateModel(
            name="LawFlagReopened",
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
                ("closed_at", models.DateTimeField()),
                ("reopened_at", models.DateTimeField()),
                (
                    "flag",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reopened",
                        to="core.lawflag",
                    ),
                ),
            ],
            options={
                "ordering": ("reopened_at", "pk"),
            },
        ),
        migrations.CreateModel(
            name="RemovalClosed",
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
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("APPLICATION", "An application to join an organisation"),
                            ("CIRCLE_REQUEST", "A request to join a Circle"),
                            ("SUPPORT", "Another request to INTEVIA"),
                        ],
                        max_length=14,
                    ),
                ),
                ("closed_uuid", models.UUIDField()),
                ("at", models.DateTimeField()),
                (
                    "request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="removal_closed",
                        to="core.supportrequest",
                    ),
                ),
            ],
            options={
                "ordering": ("at", "pk"),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("kind", "closed_uuid"),
                        name="removal_closes_a_thing_once",
                    )
                ],
            },
        ),
    ]
