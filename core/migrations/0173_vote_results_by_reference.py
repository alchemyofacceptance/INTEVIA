"""A named vote result records each person by reference. The name is read when it is shown.

Before this, a result under NAMED reporting copied each answering member's display name
into the permanent record, where it could never be removed. From here each entry holds
the person's reference and their answer only. Results already recorded keep what they
hold; the reader no longer returns a stored name.

Forward only. The installed rule is pinned by digest: if it is not the text this
migration expects, nothing is changed and the cause is shown.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

WITH_NAME = ("jsonb_agg(jsonb_build_object('identity',e.identity_uuid,'name',e.display_name,'answer',e.choice)"
             " ORDER BY e.person)")
BY_REFERENCE = "jsonb_agg(jsonb_build_object('identity',e.identity_uuid,'answer',e.choice) ORDER BY e.person)"

# The digest is of the rule as migration 0133 left it, the last migration to change it.
RULES = (
    ("public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)",
     "5f0c4f349089037bf549d62cd44430cbd76be17cc6f450d99906f9865386606d", WITH_NAME, BY_REFERENCE),
)


def install(apps, editor):
    """Apply this migration's rule edits, forward only.

    A rule that is not the pinned text stops the migration and nothing is changed.
    """
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0172_founding_answers")]
    operations = [migrations.RunPython(install)]
