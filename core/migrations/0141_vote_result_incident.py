from django.db import migrations, models


def protect_incidents(apps, schema_editor):
    incidents = apps.get_model("core", "VoteResultIncident").objects.using(schema_editor.connection.alias)
    if incidents.exists():
        raise RuntimeError("Operator incidents still exist. Preserve the support record before reversing.")


class Migration(migrations.Migration):
    dependencies = [("core", "0140_late_payment_restart")]
    operations = [
        migrations.CreateModel(
            name="VoteResultIncident",
            fields=[
                ("reference", models.UUIDField(primary_key=True, serialize=False)),
                ("operation", models.CharField(max_length=12)),
                ("version", models.UUIDField()),
                ("guard_class", models.CharField(max_length=16)),
                ("acknowledged", models.BooleanField(default=False)),
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, protect_incidents),
    ]
