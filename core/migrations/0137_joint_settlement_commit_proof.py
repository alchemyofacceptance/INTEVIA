"""Bind the approval's recorded time to the implementation receipt at deferred verification."""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


ANCHOR = "    OR child.execution_xid IS DISTINCT FROM a.execution_xid"
RULES = (
    ("public.c500_check_settlement(public.core_cqact,bigint)",
     "fb7ac374f25e2cf0102a4feda4ca0204575bcb6e895adce1e3f110bc3f1dfdd9",
     ANCHOR, ANCHOR + "\n    OR child.recorded_at IS DISTINCT FROM a.recorded_at"),
)


def install(apps, schema_editor):
    edit_rules(schema_editor, RULES, forward=True)


def uninstall(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS(SELECT FROM public.core_c500paymentapproval)")
        if cursor.fetchone()[0]:
            raise RuntimeError("Reversal would remove the commit proof for a recorded joint approval.")
    edit_rules(schema_editor, RULES, forward=False)


class Migration(migrations.Migration):
    dependencies = [("core", "0136_ordered_joint_settlement")]
    operations = [migrations.RunPython(install, uninstall)]
