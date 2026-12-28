# Create five support tables for requests and faults.
# Unit 22, Support, box S1 (direction 157, addendum 161): five plain tables. No function, no trigger, no guard. Forward only.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0259_the_board_has_one_acting_coordinator'),
    ]

    operations = [
        migrations.CreateModel(
            name='SupportFault',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=200, unique=True)),
                ('title', models.CharField(max_length=160)),
                ('cause', models.CharField(max_length=160)),
            ],
        ),
        migrations.CreateModel(
            name='SupportFaultTime',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('facts', models.JSONField(default=dict)),
                ('at', models.DateTimeField()),
                ('fault', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='times', to='core.supportfault')),
                ('living_organism', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
            ],
        ),
        migrations.CreateModel(
            name='SupportRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('request_uuid', models.UUIDField(editable=False, unique=True)),
                ('number', models.CharField(max_length=9, unique=True)),
                ('kind', models.CharField(choices=[('PROBLEM', 'A problem'), ('QUESTION', 'A question'), ('SUGGESTION', 'A suggestion'), ('FAULT', 'A fault INTEVIA can name')], max_length=12)),
                ('about', models.CharField(max_length=120)),
                ('came_from', models.CharField(blank=True, max_length=40)),
                ('tier', models.CharField(choices=[('1', 'Tier 1: discuss and settle'), ('2', 'Tier 2: expert support'), ('3', 'Tier 3: a development fix')], default='1', max_length=1)),
                ('place', models.CharField(choices=[('OWN_COORDINATORS', "With the person's own Coordinators first"), ('INTEVIA', 'With INTEVIA Support')], default='INTEVIA', max_length=16)),
                ('status', models.CharField(choices=[('NOT_TAKEN', 'Not taken'), ('TAKEN', 'Being looked at'), ('CLOSED', 'Closed'), ('KEPT', 'Kept as a requirement for a later version')], default='NOT_TAKEN', max_length=10)),
                ('taken_at', models.DateTimeField(blank=True, null=True)),
                ('first_reply_at', models.DateTimeField(blank=True, null=True)),
                ('closed_at', models.DateTimeField(blank=True, null=True)),
                ('reopened_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField()),
                ('modified_at', models.DateTimeField()),
                ('circle', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.circle')),
                ('fault', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='requests', to='core.supportfault')),
                ('living_organism', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('sender', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='support_requests', to='core.identity')),
                ('taken_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
            ],
        ),
        migrations.CreateModel(
            name='SupportMove',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('from_tier', models.CharField(blank=True, choices=[('1', 'Tier 1: discuss and settle'), ('2', 'Tier 2: expert support'), ('3', 'Tier 3: a development fix')], max_length=1)),
                ('to_tier', models.CharField(choices=[('1', 'Tier 1: discuss and settle'), ('2', 'Tier 2: expert support'), ('3', 'Tier 3: a development fix')], max_length=1)),
                ('at', models.DateTimeField()),
                ('why', models.CharField(blank=True, max_length=200)),
                ('moved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='moves', to='core.supportrequest')),
            ],
            options={
                'ordering': ['at', 'pk'],
            },
        ),
        migrations.CreateModel(
            name='SupportMessage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('message_uuid', models.UUIDField(editable=False, unique=True)),
                ('from_support', models.BooleanField(default=False)),
                ('shown_to_person', models.BooleanField(default=True)),
                ('words', models.TextField()),
                ('created_at', models.DateTimeField()),
                ('author', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='messages', to='core.supportrequest')),
            ],
            options={
                'ordering': ['created_at', 'pk'],
            },
        ),
        migrations.AddIndex(
            model_name='supportrequest',
            index=models.Index(fields=['sender', '-created_at'], name='support_request_mine'),
        ),
        migrations.AddConstraint(
            model_name='supportrequest',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('kind', 'FAULT'), ('sender__isnull', True)), models.Q(models.Q(('kind', 'FAULT'), _negated=True), ('sender__isnull', False)), _connector='OR'), name='support_request_a_person_or_a_fault'),
        ),
        migrations.AddConstraint(
            model_name='supportrequest',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('status', 'NOT_TAKEN'), ('taken_by__isnull', True)), models.Q(('status', 'NOT_TAKEN'), _negated=True), _connector='OR'), name='support_request_untaken_has_no_taker'),
        ),
    ]
