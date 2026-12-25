"""A Service Project can be stopped: who stopped it, when and why, and the state "Stopped" (ruling WH1).

Three new columns on core_serviceproject, and its check on the state renamed and widened to take
STOPPED. A stopped project names who stopped it. No row is rewritten. Forward only.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0203_agreed_resolution'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='serviceproject',
            name='service_project_status',
        ),
        migrations.AddField(
            model_name='serviceproject',
            name='stopped_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='serviceproject',
            name='stopped_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity'),
        ),
        migrations.AddField(
            model_name='serviceproject',
            name='stopped_why',
            field=models.TextField(blank=True, db_default='', default=''),
        ),
        migrations.AlterField(
            model_name='serviceproject',
            name='status',
            field=models.CharField(choices=[('NOT_STARTED', 'Not started'), ('IN_PROGRESS', 'In progress'), ('COMPLETE', 'Complete'), ('STOPPED', 'Stopped')], db_default='NOT_STARTED', default='NOT_STARTED', max_length=12),
        ),
        migrations.AddConstraint(
            model_name='serviceproject',
            constraint=models.CheckConstraint(condition=models.Q(('status__in', ['NOT_STARTED', 'IN_PROGRESS', 'COMPLETE', 'STOPPED'])), name='service_project_state'),
        ),
        migrations.AddConstraint(
            model_name='serviceproject',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('status', 'STOPPED'), _negated=True), ('stopped_by__isnull', False), _connector='OR'), name='service_project_stopped_by_someone'),
        ),
    ]
