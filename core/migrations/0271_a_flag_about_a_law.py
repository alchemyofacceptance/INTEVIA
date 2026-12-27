"""A flag about a law (direction 197, box 5; question 54 accepted).

One ordinary table, and one more kind of request to Support. Each row is a member's flag about one law of their own
organisation, in one version, with INTEVIA's first reading of it. No database guard (house rule KQ), no trigger, no
REVOKE. Forward-only (practice item 340)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0270_removal_post_opened'),
    ]

    operations = [
        migrations.AlterField(
            model_name='supportrequest',
            name='kind',
            field=models.CharField(choices=[('PROBLEM', 'A problem'), ('QUESTION', 'A question'), ('SUGGESTION', 'A suggestion'), ('FAULT', 'A fault INTEVIA can name'), ('REMOVAL', 'A request to remove personal data'), ('LAW_FLAG', 'A flag about a law')], max_length=12),
        ),
        migrations.CreateModel(
            name='LawFlag',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('binding', models.UUIDField()),
                ('version_number', models.PositiveIntegerField()),
                ('law_name', models.CharField(max_length=120)),
                ('at', models.DateTimeField()),
                ('first_read_at', models.DateTimeField(blank=True, null=True)),
                ('first_read_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('request', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='law_flag', to='core.supportrequest')),
            ],
            options={
                'ordering': ('at', 'pk'),
            },
        ),
    ]

