"""Two permanent records stop storing a person's name. The name is read when it is shown.

A published Library document recorded its publisher's display name beside the publisher's
reference, and an Education decision's evidence recorded the names of its proposer, its
actor and its Chair beside their references. A name written into a permanent record can
never be removed. From here both records hold the references they already held, and no
name. Rows already recorded keep what they hold.

An author's own credit on a document is not changed here.

Forward only. Each installed rule is pinned by digest: if it is not the text this
migration expects, nothing is changed and the cause is shown.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

PUBLISHER_NAME_STORED = """        SELECT display_name INTO STRICT NEW.added_by_name
          FROM public.core_identity WHERE id=NEW.actor_id FOR SHARE;
        IF NEW.added_by_name IS NULL OR NEW.added_by_name !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'LIBRARY_DOCUMENT_PUBLISHER_NAME_REQUIRED' USING ERRCODE='23514';
        END IF;
    ELSE
        NEW.added_by_name := NULL;
    END IF;
"""
# A publisher must still have a name to show. The record keeps actor_id, the reference.
PUBLISHER_BY_REFERENCE = """        PERFORM 1 FROM public.core_identity
          WHERE id=NEW.actor_id AND display_name ~ '[^[:space:]]' FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'LIBRARY_DOCUMENT_PUBLISHER_NAME_REQUIRED' USING ERRCODE='23514';
        END IF;
    END IF;
    NEW.added_by_name := NULL;
"""

EVIDENCE_NAMES_STORED = """   'proposer_name',(SELECT display_name FROM public.core_identity
                    WHERE id=(evidence_->>'proposer')::bigint),
   'actor',who,'actor_name',(SELECT display_name FROM public.core_identity WHERE id=NEW.actor_id),
   'chair_name',(SELECT display_name FROM public.core_identity WHERE id=person),
"""
# The decision row already holds the Chair's reference (chair) and the actor's (actor_id).
EVIDENCE_BY_REFERENCE = """   'actor',who,
"""

# Digests are of the rules as installed by 0154 (the Library fact) and 0164 (the Education decision).
RULES = (
    ("public.lib_document_fact_input()",
     "3c3ba7ed8b53438735478b6d34210ee460eaa37028ae18dd2295410003940b0d",
     PUBLISHER_NAME_STORED, PUBLISHER_BY_REFERENCE),
    ("public.education_admit()",
     "fa55af8301f41ad39d7082d0b9b795d115157a0ae343431efd456fd010128d9b",
     EVIDENCE_NAMES_STORED, EVIDENCE_BY_REFERENCE),
)


def install(apps, editor):
    """Apply this migration's rule edits, forward only.

    A rule that is not the pinned text stops the migration and nothing is changed.
    """
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0173_vote_results_by_reference")]
    operations = [migrations.RunPython(install)]
