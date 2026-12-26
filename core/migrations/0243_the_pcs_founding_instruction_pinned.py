"""The founding instruction for the Alpha on one PC is pinned (ruling WW1; issued 24 December 2026, capture XB1).
Forward only.

public.r_genesis_site_instruction(scope), made by 0242 and holding nothing until now, is given one scope and one
digest: PC_ALPHA_REHEARSAL and the SHA-256 of core/root_invocations/pc.txt. The same scope, file and digest are in
core/root_genesis_contract.py (SITE_INVOCATIONS, stage "pc").

The rule gives that digest only in a database named intevia_alpha_throwaway_<label>, the name a PC's own Alpha
database has. The websites' database is named intevia, so there the rule holds no instruction for this scope and
public.r_genesis_input() refuses it with R_GENESIS_SCOPE_NOT_ISSUED, as it refuses any scope that is not issued.
The rule stays IMMUTABLE as 0242 made it: inside one database its answer never changes.

No other rule is touched, and no test or production instruction is pinned here.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

SCOPE = "PC_ALPHA_REHEARSAL"
PIN = "7b2d28a54f7590195e18c61aebfe90455cb7de84c7cdb989f7809123b36e541a"
EMPTY = "(VALUES (NULL::text,NULL::text))"
PINNED = f"(VALUES ('{SCOPE}','{PIN}'),(NULL::text,NULL::text))"
EVERYWHERE = "WHERE issued.scope=p_scope"
ON_A_PC_ALONE = (f"WHERE issued.scope=p_scope\n"
                 f"   AND (issued.scope<>'{SCOPE}' OR current_database() ~ '^intevia_alpha_throwaway_[a-z0-9_]+$')")

# The digest is of the rule as 0242 made it, the only migration to hold it.
RULES = (
    ("public.r_genesis_site_instruction(text)",
     "d743ddd983132755d0f1de156ac47403382efb3fc77cd3e2e285a80a2fffa4a0", EMPTY, PINNED, (EVERYWHERE, ON_A_PC_ALONE)),
)


def install(apps, editor):
    """Pins the PC's founding instruction, for a PC's own Alpha database alone. A rule that differs from its pinned
    text stops the migration."""
    # Apply the one rule edit. A rule that is not its pinned text stops the migration and nothing is changed.
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Gives the database the founding instruction for the Alpha on one PC. It pins no instruction for the test or
    production site. Forward only."""
    dependencies = [("core", "0242_root_founding_joined_to_a_pinned_instruction")]
    operations = [migrations.RunPython(install)]
