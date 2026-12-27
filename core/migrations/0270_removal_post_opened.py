"""The posts the Privacy Coordinator opened to judge a removal request (direction 197, box 3).

One ordinary table. Each row is one post whose words he read, and whether its words go in the press. It holds no
word of any post. No database guard (house rule KQ), no trigger, no REVOKE. Forward-only (practice item 340)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0269_let_support_look'),
    ]

    operations = [
        migrations.CreateModel(
            name='RemovalPostOpened',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('post_uuid', models.UUIDField()),
                ('at', models.DateTimeField()),
                ('words_go', models.BooleanField(db_default=False, default=False)),
                ('by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='removal_posts_opened', to='core.supportrequest')),
            ],
            options={
                'ordering': ('at', 'pk'),
                'constraints': [models.UniqueConstraint(fields=('request', 'post_uuid'), name='removal_post_opened_once')],
            },
        ),
    ]

