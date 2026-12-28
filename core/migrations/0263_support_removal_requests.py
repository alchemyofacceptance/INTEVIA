# Add removal request choices and allow an empty support tier.
# Unit 22, Support, box S7 (direction 168): a removal request has no tier. Choices and one blank allowed. Forward only.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0262_support_about_record'),
    ]

    operations = [
        migrations.AlterField(
            model_name='supportrequest',
            name='kind',
            field=models.CharField(choices=[('PROBLEM', 'A problem'), ('QUESTION', 'A question'), ('SUGGESTION', 'A suggestion'), ('FAULT', 'A fault INTEVIA can name'), ('REMOVAL', 'A request to remove personal data')], max_length=12),
        ),
        migrations.AlterField(
            model_name='supportrequest',
            name='place',
            field=models.CharField(choices=[('OWN_COORDINATORS', "With the person's own Coordinators first"), ('INTEVIA', 'With INTEVIA Support'), ('PRIVACY', 'With the INTEVIA Privacy Coordinator')], default='INTEVIA', max_length=16),
        ),
        migrations.AlterField(
            model_name='supportrequest',
            name='tier',
            field=models.CharField(blank=True, choices=[('1', 'Tier 1: discuss and settle'), ('2', 'Tier 2: expert support'), ('3', 'Tier 3: a development fix')], default='1', max_length=1),
        ),
    ]
