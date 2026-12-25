"""A first law by one Board vote, the light way, and a plain table for a law's particulars.

One small rule is added, cq3_first_publication, and cq3_release_source takes one anchored edit
(core/migrations/_c500_rule_edits.py): while a Board is open, an Organisation Coordinator may release
and publish the first version of a document that has one version only and has never been law.
Publishing makes no law: the Board's adoption vote still decides. A second version, a document
that was ever law, and a Coordinator's own adoption are refused as before. Human Governor,
23 December 2026, directions 117 and 132.

core_lawparticulars holds what a law's record needs and its words must not carry: its
class while proposed, its family, the date the organisation agreed it, who entered it.
Plain application data, with no guard. Forward only.
"""
import core.clock_fields
import django.db.models.deletion
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

# cq3_policy_problem is not edited: a Coordinator's direct adoption while a Board is open is refused in that
# rule's own words, as before this migration (direction 132, point 3). The allowance is for release and
# publication alone, so it sits where those two are decided: cq3_release_source, which every Library guard
# on a release permission and a publication fact calls.
FIRST = """
CREATE FUNCTION public.cq3_first_publication(p_lo bigint,p_doc bigint,p_route text,p_cut timestamptz,p_known timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT p_route IS NOT DISTINCT FROM 'COORDINATOR_ROUTE' AND p_doc IS NOT NULL
   AND NOT (public.c108_reverted(p_lo,p_cut,p_known)
     AND public.cq_settings_values_at(p_lo,p_cut,p_known)->>'enabled' IS NOT DISTINCT FROM 'true')
   AND NOT EXISTS(SELECT FROM public.core_libraryresourceversion v WHERE v.resource_id=p_doc
       AND (v.version_number>1 OR v.predecessor_id IS NOT NULL))
   AND NOT EXISTS(SELECT FROM public.core_organismlawbinding b WHERE b.resource_id=p_doc)
$$;
"""
HELD = " IF public.cq3_policy_problem(p_lo,resource_,p_source->>'route',p_cut,p_known) IS NOT NULL THEN RETURN NULL; END IF;"
HELD_NEW = """ IF public.cq3_policy_problem(p_lo,resource_,p_source->>'route',p_cut,p_known) IS NOT NULL
   AND NOT public.cq3_first_publication(p_lo,resource_,p_source->>'route',p_cut,p_known) THEN RETURN NULL; END IF;"""

# The digest is of cq3_release_source as migration 0129 left it, the last migration to change it.
RULES = (
    ("public.cq3_release_source(bigint,bigint,bigint,jsonb,timestamptz,timestamptz)",
     "2589f4e13499ab9c8a9f108fce1d3108a1949aa36a35d8869914eb1f054f505c", HELD, HELD_NEW),
)


def install(apps, editor):
    editor.execute(FIRST, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0190_board_seat_offer")]
    operations = [
        migrations.CreateModel(
            name="LawParticulars",
            fields=[
                ("resource", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True,
                                                  related_name="particulars", serialize=False,
                                                  to="core.libraryresource")),
                ("law_class", models.CharField(max_length=16)),
                ("family", models.CharField(blank=True, max_length=16)),
                ("agreed_on", models.DateField(blank=True, null=True)),
                ("entered_at", core.clock_fields.ClockDateTimeField(auto_now_add=True)),
                ("entered_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                 to="core.identity")),
                ("organism", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                               to="core.livingorganism")),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunPython(install),
    ]
