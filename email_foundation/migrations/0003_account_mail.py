"""Extend the email queue for account mail, and add the counters that limit requests."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("email_foundation", "0002_clock_automatic_time_fields")]
    operations = [
        migrations.AddField(
            model_name="outbox", name="ses_stage",
            field=models.CharField(max_length=10, null=True),
        ),
        migrations.CreateModel(
            name="AccountLimit",
            fields=[
                ("key", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("used", models.PositiveIntegerField(default=0)),
            ],
        ),
    ]
