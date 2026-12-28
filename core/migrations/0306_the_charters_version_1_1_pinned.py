"""Pin the ratified version 1.1 of the two charters. Forward only.

The database's charter rule receives the same two text digests as the service. It changes no law record,
publication, adoption or other rule. Each existing database keeps its own recorded laws.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

OLD_FREE_WILL = "ef09fca88d32a4fe4dbb7e76f3517fc5db0621ad60bbf0d813730d820eb26fc5"
NEW_FREE_WILL = "de64d13af0476274deb270960b9aa32f2d51ad82e19a41d7e7253c9dee064f09"
OLD_CARE = "01c70ecc68f0dd5d0ec737d3877bd5dfa2d556c8136387e020dc8da3b8ee111b"
NEW_CARE = "d1bbda7d353f498d53e4f6d9a4643968e58c1aab57675230ecda9f23d64ca2e9"

# The digest is of the rule body as migration 0067 made it.
RULES = (
    ("public.l_charter_pin(text)",
     "33b63e5c121e440b39ada6dd6d4ef13242007b0c1428c323df9e9ebcf3f3cc66",
     OLD_FREE_WILL, NEW_FREE_WILL, (OLD_CARE, NEW_CARE)),
)


def install(apps, editor):
    """Update both pins only if the installed rule is exactly the one expected."""
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Give the database the two version 1.1 charter pins. Forward only."""
    dependencies = [("core", "0305_the_test_sites_founding_instruction_pinned")]
    operations = [migrations.RunPython(install)]
