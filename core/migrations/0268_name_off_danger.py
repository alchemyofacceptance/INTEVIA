"""A past trustee's name comes off a Board's record on one ground: showing it puts the person in danger (ruling WX1).

A new choice of an existing column. No table changes. Forward-only (practice item 340)."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0267_a_removed_text_can_be_emptied'),
    ]

    operations = [
        migrations.AlterField(
            model_name='removalground',
            name='ground',
            field=models.CharField(choices=[('PAST_TRUSTEE', "A past trustee's record"), ('LEGAL_CLAIM', 'A legal claim'), ('LAW_ASKS', 'The law asks INTEVIA to keep it'), ('OTHER', 'Another reason'), ('NAME_OFF_DANGER', 'Their name comes off: showing it puts them in danger')], max_length=16),
        ),
    ]
