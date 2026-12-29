"""One new table. No existing row is rewritten."""

import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0334_the_website_may_run_its_functions")]

    operations = [
        migrations.CreateModel(
            name="ApplyWelcome",
            fields=[
                ("living_organism", models.OneToOneField(on_delete=models.PROTECT, primary_key=True,
                                                         related_name="+", serialize=False, to="core.livingorganism")),
                ("visible", models.BooleanField()),
                ("why", models.CharField(blank=True, max_length=255)),
                ("revision", models.UUIDField(default=uuid.uuid4, editable=False)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(condition=~models.Q(why__regex=r"[\r\n\u0085\u2028\u2029]"),
                                           name="apply_welcome_one_line"),
                ],
            },
        ),
    ]
