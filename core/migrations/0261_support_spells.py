# Create support work spells and their open-spell constraint.
# Unit 22, Support, box S2 (direction 163): one plain table for spells of work. No function, no trigger. Forward only.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0260_support_requests'),
    ]

    operations = [
        migrations.CreateModel(
            name='SupportSpell',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('tier', models.CharField(choices=[('1', 'Tier 1: discuss and settle'), ('2', 'Tier 2: expert support'), ('3', 'Tier 3: a development fix')], max_length=1)),
                ('started_at', models.DateTimeField()),
                ('ended_at', models.DateTimeField(blank=True, null=True)),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='spells', to='core.supportrequest')),
                ('worker', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
            ],
            options={
                'constraints': [models.UniqueConstraint(condition=models.Q(('ended_at__isnull', True)), fields=('request', 'worker'), name='support_spell_one_open_for_a_worker')],
            },
        ),
    ]
