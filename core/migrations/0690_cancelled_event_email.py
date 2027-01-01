from django.db import migrations, models
import django.db.models.deletion as deletion


class Migration(migrations.Migration):
    dependencies = [("core", "0670_document_listing")]
    operations = [
        migrations.CreateModel(
            name="CancelledEventEmailChoice",
            fields=[
                ("person", models.OneToOneField(on_delete=deletion.CASCADE, primary_key=True,
                                                related_name="+", serialize=False, to="core.identity")),
                ("enabled", models.BooleanField(default=True)),
                ("last_stopped", models.DateTimeField(null=True)),
                ("seed", models.CharField(max_length=64, unique=True)),
                ("digest", models.CharField(max_length=64, unique=True)),
            ],
            options={"default_permissions": ()},
        ),
        migrations.CreateModel(
            name="CancelledEventEmail",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("person", models.ForeignKey(on_delete=deletion.CASCADE, related_name="+", to="core.identity")),
                ("step", models.ForeignKey(on_delete=deletion.CASCADE, to="core.circleeventchange")),
                ("remaining", models.BooleanField(default=False)),
                ("due", models.DateTimeField(db_index=True)),
                ("outcome", models.CharField(default="pending", max_length=9)),
            ],
            options={"default_permissions": (), "constraints": [
                models.UniqueConstraint(fields=("person", "step"), name="cancel_email_once")]},
        ),
    ]
