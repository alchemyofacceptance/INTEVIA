"""Optional calendar days for a Service Project's activity."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0690_cancelled_event_email")]
    operations = [
        migrations.AddField(model_name="serviceprojectactivity", name="planned_start", field=models.DateField(blank=True, null=True)),
        migrations.AddField(model_name="serviceprojectactivity", name="planned_finish", field=models.DateField(blank=True, null=True)),
        migrations.AddConstraint(model_name="serviceprojectactivity", constraint=models.CheckConstraint(
            condition=models.Q(planned_start__isnull=True) | models.Q(planned_finish__isnull=True) |
            models.Q(planned_finish__gte=models.F("planned_start")), name="service_activity_plan_order")),
    ]
