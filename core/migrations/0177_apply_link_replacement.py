"""Keep each replacement of an organisation's Apply link: who and when. One new empty table."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0176_library_version_digest_keys'),
    ]

    operations = [
        migrations.CreateModel(
            name='ApplyLinkReplacement',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('serial', models.PositiveIntegerField()),
                ('replaced_at', models.DateTimeField()),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('replaced_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
            ],
            options={
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(fields=('living_organism', 'serial'), name='apply_link_replacement_serial_once'), models.CheckConstraint(condition=models.Q(('serial__gte', 1)), name='apply_link_replacement_serial_from_one')],
            },
        ),
    ]
