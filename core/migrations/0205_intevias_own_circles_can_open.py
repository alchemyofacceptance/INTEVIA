"""INTEVIA's own ten Circles can open on a real site (direction 158).

Migration 0146 let the receipt for INTEVIA's ten Circles be written in a disposable test database alone.
The Human Governor has ruled who sits in them: his own account is the first Circle Coordinator of every
one (4 November 2026), and the Support Circle is there from the first day of Beta (WN3, 23 December 2026).
So the hold goes, and nothing else: the organisation must still be INTEVIA's own, born, with its founder
acting, the ten slots exact, and one receipt for an organisation, ever.

One anchored edit to public.u4h_batch_problem, pinned to the text migration 0146 left. No later migration
names that rule. Forward only (practice item 340).
"""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

HOLD = "    -- BR hold. Only the disposable test family may insert a new receipt.\n    IF current_database() !~ '^test_intevia_living_organism_[a-z0-9_]+$'\n       OR to_regclass('public.intevia_test_clock_offset_us') IS NULL\n    THEN RETURN 'U4I_REHEARSAL_ONLY'; END IF;\n"
OPEN = "    -- The hold to disposable test databases ended with migration 0205. INTEVIA's own born organisation\n    -- opens its ten Circles once, by its Founder and Steward. Every check below stays.\n"

RULES = (
    ("public.u4h_batch_problem(bigint,bigint,uuid,jsonb,timestamptz,timestamptz)",
     "410af11f31c6d4f0aec90923e4a3777c080295765f47f02b1c2d535c3da1029d", HOLD, OPEN),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0204_service_project_correct_and_stop")]
    operations = [migrations.RunPython(install)]
