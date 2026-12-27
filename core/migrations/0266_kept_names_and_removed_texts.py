"""A past trustee's kept name, a removed person's retired username, and the line for each removed text (direction 178, F3).

Three tables of ordinary application data, with no function and no trigger. Forward only."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0265_removal_steps'),
    ]

    operations = [
        migrations.CreateModel(
            name='RetiredUsername',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('fingerprint', models.CharField(max_length=64, unique=True)),
                ('at', models.DateTimeField()),
            ],
        ),
        migrations.CreateModel(
            name='KeptName',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=90)),
                ('at', models.DateTimeField()),
                ('identity', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.supportrequest')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('identity', 'living_organism'), name='kept_name_once_a_board')],
            },
        ),
        migrations.CreateModel(
            name='RemovedText',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('POST', "A post's words"), ('TITLE', "A Topic's title")], max_length=5)),
                ('version_uuid', models.UUIDField(blank=True, null=True)),
                ('thread_uuid', models.UUIDField()),
                ('length', models.PositiveIntegerField()),
                ('at', models.DateTimeField()),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.supportrequest')),
            ],
            options={
                'constraints': [models.UniqueConstraint(condition=models.Q(('kind', 'POST')), fields=('version_uuid',), name='removed_post_once'), models.UniqueConstraint(condition=models.Q(('kind', 'TITLE')), fields=('thread_uuid',), name='removed_title_once'), models.CheckConstraint(condition=models.Q(('kind', 'TITLE'), ('version_uuid__isnull', False), _connector='OR'), name='removed_post_names_its_version')],
            },
        ),
    ]
