"""What the Board was asked to confirm, by exact version (direction 201, box 1).

One ordinary table: each row is one document that went into one asking. No database guard (house rule KQ), no
trigger, no REVOKE. An asking made before this migration has no rows and keeps its earlier reading.
Forward-only (practice item 340)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0234_voting_rule_check'),
    ]

    operations = [
        migrations.CreateModel(
            name='BoardConfirmationItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('thread_uuid', models.UUIDField(db_index=True)),
                ('at', models.DateTimeField()),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('resource', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.libraryresource')),
                ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.libraryresourceversion')),
            ],
            options={
                'ordering': ('pk',),
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(fields=('thread_uuid', 'version'), name='board_confirmation_item_once')],
            },
        ),
    ]

