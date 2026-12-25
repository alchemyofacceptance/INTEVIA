"""Service Projects: a project a Circle owns and its activities. Two new empty tables.

Plain application data with no guard (rule KQ1; direction 135, box E1). No existing table is
touched and no row is rewritten. Forward only.

0195 is A28 A3's and is not in the base this was written on. When the two are joined, this
migration's one dependency becomes 0195, so that the line of migrations stays single.
"""

import core.clock_fields
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0195_office_holder_record'),
    ]

    operations = [
        migrations.CreateModel(
            name='ServiceProject',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('project_uuid', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('template_key', models.CharField(max_length=60)),
                ('template_version', models.PositiveSmallIntegerField()),
                ('subject', models.CharField(blank=True, db_default='', default='', max_length=120)),
                ('name', models.CharField(max_length=200)),
                ('description', models.TextField(blank=True, db_default='', default='')),
                ('leader_office', models.CharField(blank=True, db_default='', default='', max_length=64)),
                ('status', models.CharField(choices=[('NOT_STARTED', 'Not started'), ('IN_PROGRESS', 'In progress'), ('COMPLETE', 'Complete')], db_default='NOT_STARTED', default='NOT_STARTED', max_length=12)),
                ('created_at', core.clock_fields.ClockDateTimeField(auto_now_add=True)),
                ('started_at', models.DateTimeField(blank=True, null=True)),
                ('due_at', models.DateTimeField(blank=True, null=True)),
                ('ended_at', models.DateTimeField(blank=True, null=True)),
                ('completed_how', models.CharField(blank=True, choices=[('PERSON', 'A person'), ('VOTE', 'A vote'), ('INTEVIA', 'INTEVIA')], db_default='', default='', max_length=8)),
                ('circle', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='service_projects', to='core.circle')),
                ('completed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('leader', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
            ],
            options={
                'ordering': ('created_at', 'id'),
                'default_permissions': (),
            },
        ),
        migrations.CreateModel(
            name='ServiceProjectActivity',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('activity_uuid', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('position', models.PositiveIntegerField()),
                ('title', models.CharField(max_length=300)),
                ('about_kind', models.CharField(blank=True, db_default='', default='', max_length=40)),
                ('about_id', models.BigIntegerField(blank=True, null=True)),
                ('status', models.CharField(choices=[('NOT_STARTED', 'Not started'), ('IN_PROGRESS', 'In progress'), ('COMPLETE', 'Complete')], db_default='NOT_STARTED', default='NOT_STARTED', max_length=12)),
                ('answers', models.JSONField(default=dict)),
                ('earlier', models.JSONField(default=list)),
                ('started_at', models.DateTimeField(blank=True, null=True)),
                ('ended_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', core.clock_fields.ClockDateTimeField(auto_now_add=True)),
                ('modified_at', core.clock_fields.ClockDateTimeField(auto_now=True)),
                ('completed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('holder', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='activities', to='core.serviceproject')),
            ],
            options={
                'ordering': ('position',),
                'default_permissions': (),
            },
        ),
        migrations.AddConstraint(
            model_name='serviceproject',
            constraint=models.UniqueConstraint(fields=('circle', 'template_key', 'subject'), name='service_project_started_once'),
        ),
        migrations.AddConstraint(
            model_name='serviceproject',
            constraint=models.CheckConstraint(condition=models.Q(('status__in', ['NOT_STARTED', 'IN_PROGRESS', 'COMPLETE'])), name='service_project_status'),
        ),
        migrations.AddConstraint(
            model_name='serviceprojectactivity',
            constraint=models.UniqueConstraint(fields=('project', 'position'), name='service_project_activity_position_once'),
        ),
        migrations.AddConstraint(
            model_name='serviceprojectactivity',
            constraint=models.CheckConstraint(condition=models.Q(('status__in', ['NOT_STARTED', 'IN_PROGRESS', 'COMPLETE'])), name='service_project_activity_status'),
        ),
    ]
