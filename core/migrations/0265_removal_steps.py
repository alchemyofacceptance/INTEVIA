"""The steps of a request to remove a person's data, and the fixed grounds for what is kept (direction 178, F1).

Two tables of ordinary application data, with no function and no trigger. Forward only."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0264_topic_title_fingerprint_keys'),
    ]

    operations = [
        migrations.CreateModel(
            name='RemovalGround',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('ground', models.CharField(choices=[('PAST_TRUSTEE', "A past trustee's record"), ('LEGAL_CLAIM', 'A legal claim'), ('LAW_ASKS', 'The law asks INTEVIA to keep it'), ('OTHER', 'Another reason')], max_length=16)),
                ('kept', models.CharField(blank=True, db_default='', default='', max_length=300)),
                ('sentence', models.CharField(blank=True, db_default='', default='', max_length=300)),
                ('at', models.DateTimeField()),
                ('living_organism', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='removal_grounds', to='core.supportrequest')),
            ],
            options={
                'ordering': ('pk',),
            },
        ),
        migrations.CreateModel(
            name='RemovalStep',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('step', models.CharField(choices=[('WAIVED', 'The person gave up the days to think again'), ('WITHDRAWN', 'The person withdrew the request'), ('NOT_THEM', 'Closed: it was not the person who asked'), ('ASKED_ORGANISATION', "An organisation was asked about a past trustee's name"), ('ORGANISATION_ANSWERED', 'An organisation answered'), ('GRANTED', 'Granted'), ('GRANTED_IN_PART', 'Granted in part'), ('REFUSED', 'Refused'), ('CARRIED_OUT', 'Carried out')], max_length=24)),
                ('at', models.DateTimeField()),
                ('answer', models.CharField(blank=True, choices=[('YES', 'Yes'), ('NO', 'No'), ('NOT_SURE', 'Not sure')], db_default='', default='', max_length=8)),
                ('by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('living_organism', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='removal_steps', to='core.supportrequest')),
            ],
            options={
                'ordering': ('at', 'pk'),
                'constraints': [models.UniqueConstraint(condition=models.Q(('step', 'CARRIED_OUT')), fields=('request',), name='removal_carried_out_once')],
            },
        ),
    ]
