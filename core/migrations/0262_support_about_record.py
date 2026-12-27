# Add the record a support request is about.
# Unit 22, Support, box S8 (direction 168): the record a request is about. One plain column. Forward only.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0261_support_spells'),
    ]

    operations = [
        migrations.AddField(
            model_name='supportrequest',
            name='about_record',
            field=models.CharField(blank=True, max_length=64),
        ),
    ]
