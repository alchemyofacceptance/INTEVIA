import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0390_meeting_agenda")]

    operations = [
        migrations.AddField(
            model_name="meetingagendaitem",
            name="source_request",
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                       related_name="next_item", to="core.meetingagendarequest"),
        ),
    ]
