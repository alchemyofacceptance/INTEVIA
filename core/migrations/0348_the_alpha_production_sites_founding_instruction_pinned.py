"""Pin the Human Governor's Alpha production instruction. Forward only."""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

SCOPE = "ALPHA_PRODUCTION_FOUNDING"
PIN = "0206d1e0817d00a15a00e4ef9d92bc332201919720f9c53faf4d0482ad97b708"
EMPTY = "(NULL::text,NULL::text))"
PINNED = f"('{SCOPE}','{PIN}'),(NULL::text,NULL::text))"
RULES = (("public.r_genesis_site_instruction(text)",
          "ccee7fa05799d2276ff24e956b8bb31e3aa1bfef2ba16ea09bf69d367ea475e8", EMPTY, PINNED),)


def install(apps, editor):
    """Edit the one expected rule without touching any row."""
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Give the database the same production pin as the founding contract."""
    dependencies = [("core", "0347_board_meeting_only")]
    operations = [migrations.RunPython(install)]
