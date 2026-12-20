"""Add the delivery mode to Course versions and the delivery grant to Course releases."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0164_document_archive_use")]
    operations = [
        # No inferred mode or grant for historical records.
        migrations.RunSQL(
            """
            ALTER TABLE public.core_courseversiondetail ADD COLUMN delivery_mode varchar(16);
            ALTER TABLE public.core_courserelease ADD COLUMN delivery_grant uuid;
            """,
            state_operations=[
                migrations.AddField(
                    model_name="courseversiondetail", name="delivery_mode",
                    field=models.CharField(max_length=16, null=True, blank=True),
                ),
                migrations.AddField(
                    model_name="courserelease", name="delivery_grant",
                    field=models.UUIDField(null=True, blank=True),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="courseversiondetail",
            constraint=models.CheckConstraint(
                condition=models.Q(delivery_mode__isnull=True)
                | models.Q(delivery_mode__in=("EDUCATOR_LED", "SELF_DELIVERED")),
                name="edu_detail_delivery_mode",
            ),
        ),
    ]
