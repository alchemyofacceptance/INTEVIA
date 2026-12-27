"""Let Support look: the look, and each page Support opened (rulings WX6, WY4; direction 192, box 3).

Two ordinary tables, the organisation's own record. No database guard (house rule KQ), no trigger, no REVOKE.
Forward-only (practice item 340)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0268_name_off_danger'),
    ]

    operations = [
        migrations.CreateModel(
            name='SupportLook',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('look_uuid', models.UUIDField(editable=False, unique=True)),
                ('opened_at', models.DateTimeField()),
                ('ended_at', models.DateTimeField(blank=True, null=True)),
                ('ended_why', models.CharField(blank=True, choices=[('REQUEST_CLOSED', 'The request was closed'), ('SEVEN_DAYS', 'Seven days had passed'), ('STOPPED', 'An Organisation Coordinator stopped it')], db_default='', default='', max_length=14)),
                ('ended_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('opened_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='looks', to='core.supportrequest')),
            ],
            options={
                'ordering': ('-opened_at', '-pk'),
            },
        ),
        migrations.CreateModel(
            name='SupportLookPage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('page', models.CharField(max_length=24)),
                ('record', models.CharField(blank=True, db_default='', default='', max_length=64)),
                ('at', models.DateTimeField()),
                ('look', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='pages', to='core.supportlook')),
                ('opened_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
            ],
            options={
                'ordering': ('-at', '-pk'),
            },
        ),
        migrations.AddConstraint(
            model_name='supportlook',
            constraint=models.UniqueConstraint(condition=models.Q(('ended_at__isnull', True)), fields=('request',), name='support_look_one_open_a_request'),
        ),
        migrations.AddConstraint(
            model_name='supportlook',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('ended_at__isnull', True), ('ended_why', '')), models.Q(('ended_at__isnull', False), models.Q(('ended_why', ''), _negated=True)), _connector='OR'), name='support_look_end_has_its_reason'),
        ),
    ]
