"""Keep only the version reference. A historic vote alone cannot prove authorship."""
from django.db import migrations

SQL = """
CREATE TABLE demo_written (
 version uuid PRIMARY KEY REFERENCES core_discpostversion(version_uuid)
);
CREATE TRIGGER s015_demo_written_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON demo_written
 FOR EACH STATEMENT EXECUTE FUNCTION demo_fixed();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0736_demonstration_consent")]
    operations = [migrations.RunSQL(SQL)]
