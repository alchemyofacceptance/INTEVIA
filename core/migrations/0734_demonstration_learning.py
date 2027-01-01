from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0733_demonstration_privacy")]
    operations = [migrations.RunSQL("""
        CREATE TABLE demo_course_hidden (
            founder bigint PRIMARY KEY REFERENCES core_identity,
            hidden_at timestamptz NOT NULL DEFAULT intevia_clock_statement()
        )
    """)]
