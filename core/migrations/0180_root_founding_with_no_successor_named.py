"""A root founded by an existing account names no successor at its founding.

The Human Governor's ruling: on the road for an existing account nobody is named as
successor at the founding. The record says that no successor is named; it does not name
the founder as his own. The Founder Steward names one later, by a separate recorded act.

Three changes, for scopes other than DISPOSABLE_ALPHA only:

1. core_rootgenesis.nominee may be empty.
2. public.r_genesis_input(): a founding on this road must name no successor
   (R_GENESIS_NO_SUCCESSOR_AT_FOUNDING), and the nominee's account is no longer checked.
   The road stays shut: it still ends in R_GENESIS_SCOPE_NOT_ISSUED.
3. public.r_genesis_complete(): at its commit a founding on this road must hold no
   successor nomination, where the Alpha founding must hold its two.

The Alpha road is unchanged. Its rule still refuses a founding with no nominee: an empty
nominee cannot be one of two active accounts, and cannot hold the two nominations it
requires.

Forward only. No row is read or changed. Each installed rule is pinned by digest; if one
is not the text this migration expects, nothing is changed and the cause is shown.
"""
import django.db.models.deletion
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

TWO_PEOPLE = """    IF NEW.scope IS NULL OR NEW.canonical_reference IS DISTINCT FROM 'intevia-root-lo'
       OR NEW.founder_id IS NULL OR NEW.nominee_id IS NULL OR NEW.founder_id=NEW.nominee_id
       OR NEW.request_bytes IS NULL
"""
FOUNDER_ALONE = """    IF NEW.nominee_id IS NOT NULL THEN
       RAISE EXCEPTION 'R_GENESIS_NO_SUCCESSOR_AT_FOUNDING' USING ERRCODE='23514'; END IF;
    IF NEW.scope IS NULL OR NEW.canonical_reference IS DISTINCT FROM 'intevia-root-lo'
       OR NEW.founder_id IS NULL
       OR NEW.request_bytes IS NULL
"""
NOMINEE_ACTIVE = """    IF NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
          WHERE i.id=NEW.nominee_id AND i.access_state='active' AND u.is_active) THEN
       RAISE EXCEPTION 'R_GENESIS_NOMINEE_NOT_ACTIVE' USING ERRCODE='23514'; END IF;
"""
TWO_NOMINATIONS = "WHERE genesis_id=NEW.id)<>2\n"
NOMINATIONS_FOR_THE_ROAD = ("WHERE genesis_id=NEW.id)"
                            "<>(CASE WHEN NEW.scope IS NOT DISTINCT FROM 'DISPOSABLE_ALPHA' THEN 2 ELSE 0 END)\n")

# The first digest is of the rule as 0179 left it. The second is of the rule as 0099 left it
# (0062's text with its one time call moved to the INTEVIA Clock); nothing later changes it.
RULES = (
    ("public.r_genesis_input()",
     "e45259bb84e3efbfab930ce683104444afc415094ade7058e07eef6cba7a99df",
     TWO_PEOPLE, FOUNDER_ALONE, (NOMINEE_ACTIVE, "")),
    ("public.r_genesis_complete()",
     "1dbaa1a89c191bf02cc8964aa40514d0a65d44660a852dc9280723b9e1e84380",
     TWO_NOMINATIONS, NOMINATIONS_FOR_THE_ROAD),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0179_root_founding_by_an_existing_account")]
    operations = [
        migrations.AlterField(
            model_name="rootgenesis",
            name="nominee",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="+", to="core.identity"),
        ),
        migrations.RunPython(install),
    ]
