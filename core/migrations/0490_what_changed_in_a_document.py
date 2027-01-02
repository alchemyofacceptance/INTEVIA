import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0480_who_decides_guiding_intentions"),
    ]

    operations = [
        migrations.CreateModel(
            name="LibraryDocumentChange",
            fields=[
                (
                    "version",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="document_change",
                        serialize=False,
                        to="core.libraryresourceversion",
                    ),
                ),
                ("words", models.CharField(max_length=200)),
            ],
            options={
                "default_permissions": (),
            },
        ),
    ]
