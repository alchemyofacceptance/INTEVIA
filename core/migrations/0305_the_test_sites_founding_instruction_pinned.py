"""The Human Governor's founding instruction for the test site is pinned. Forward only.

The database's instruction rule receives the test site's scope and the digest of his issued file. The same
scope, file and digest are pinned for the test stage in the founding contract. No other rule is changed and
no Production instruction is pinned. The founding service checks which site the instruction names.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

SCOPE = "TEST_SITE_FOUNDING"
PIN = "3947777bbb18e5ce9c87d6f1ff27e386f8b8ca68438156a5a5abfd7ede84eb4e"
EMPTY = "(NULL::text,NULL::text))"
PINNED = f"('{SCOPE}','{PIN}'),(NULL::text,NULL::text))"

# The digest is of the rule as migration 0243 left it.
RULES = (
    ("public.r_genesis_site_instruction(text)",
     "cfbacf79756d37dd42a792d1acdf60557aafe4a203148408d8d087d0ea23a063", EMPTY, PINNED),
)


def install(apps, editor):
    """Pin the test site's instruction only if the installed rule is exactly the one expected."""
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Pin the test site's founding instruction in the database. Forward only."""
    dependencies = [("core", "0304_the_organisation_coordinator_asks_the_board")]
    operations = [migrations.RunPython(install)]
