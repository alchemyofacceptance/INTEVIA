"""Enable exactly the two C1-500 settlement kinds at their existing authority boundary."""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


RULES = (
    ("public.c500_settlement_released(text)",
     "e64854fedc856cfb2fdbf5d5218f51ff8ae5b45f45045fdef35842407e31da65",
     "SELECT false",
     "SELECT COALESCE(kind IN ('PUBLISH_AND_ADOPT_POLICY', 'BUNDLED_BALLOT'), false)"),
)


def install(apps, schema_editor):
    edit_rules(schema_editor, RULES, forward=True)


def uninstall(apps, schema_editor):
    edit_rules(schema_editor, RULES, forward=False)


class Migration(migrations.Migration):
    dependencies = [("core", "0141_vote_result_incident")]
    operations = [migrations.RunPython(install, uninstall)]
