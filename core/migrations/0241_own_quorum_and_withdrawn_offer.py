"""An election's own quorum stands alone, a copied share can be put right, and a withdrawn offer says so (direction 213).

One quorum, not two. Where an office's or a seat's rule sets its own quorum, public.cq_ballot_facts laid it over
the Board's and left the rest of the Board's beside it: the share (migration 0219), the waived minimum, and the
number. So the Board's share was counted where it was the larger, and an office whose rule says "more than half"
never came to a vote where the Board's quorum is a number, because main refuses that form with a number. Now all of
the Board's quorum is taken away first. A rule that brings no quorum of its own follows the Board's, as before. A
ballot already open keeps the rules it opened with.

A share copied wrongly. The Board's review can put right a copied number (migration 0207). public.cq4_board_copy
now knows the share of migration 0219 too: its two numbers may change, and never how it is rounded. Every other
test it makes is unchanged, and main checks the new share as it checks any other (cq_check_provisions).

Each edit is pinned to the text now installed: cq_ballot_facts as migration 0184 left it, cq4_board_copy as 0207 made it.

An offer of a Board seat remembers that the Organisation Coordinator took it back. It closes as a declined one
does, so main seats nobody on it, and the new column says who withdrew it. Forward only (practice item 340).
"""
import django.db.models.deletion
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

LAID_OVER = "     v_rules:=v_rules||changes;\n"
OWN_QUORUM = """     -- A quorum is one rule: where the election brings its own, no part of the Board's stays beside it (0241).
     IF changes ? 'quorum_form' THEN
       v_rules:=(v_rules-ARRAY['waive_minimum','quorum_share_numerator','quorum_share_denominator','quorum_share_rounding'])
         ||'{"quorum_value":null}'::jsonb; END IF;
""" + LAID_OVER

KINDS = "OR coalesce(h.law->>'setting' IN ('CQPT','CQT'),false) IS NOT TRUE"
KINDS_AND_SHARE = "OR coalesce(h.law->>'setting' IN ('CQPT','CQPT_SHARE','CQT'),false) IS NOT TRUE"
NUMBERS = "          OR (h.law->>'setting'='CQT' AND (s.law->'value')-ARRAY['numerator','denominator']\n"
NUMBERS_AND_SHARE = """          OR (h.law->>'setting'='CQPT_SHARE' AND (s.law->'value')-ARRAY['quorum_share_numerator','quorum_share_denominator']
                IS DISTINCT FROM (h.law->'value')-ARRAY['quorum_share_numerator','quorum_share_denominator'])
""" + NUMBERS
FACT = "f.key=CASE h.law->>'setting' WHEN 'CQPT' THEN 'quorum' ELSE 'majority' END"
FACT_AND_SHARE = "f.key=CASE WHEN h.law->>'setting' IN ('CQPT','CQPT_SHARE') THEN 'quorum' ELSE 'majority' END"

RULES = (
    ("public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)",
     "28bf2dae16e18924ed4c14d398efae8526a4d0f919b90a86ffb856a8409b7fd7", LAID_OVER, OWN_QUORUM),
    ("public.cq4_board_copy(bigint,uuid,jsonb,timestamptz)",
     "bbdbec9b9ab9c7b3c4f57a50ffac3139957481d3620eb06f290e818386815a4b",
     KINDS, KINDS_AND_SHARE, (NUMBERS, NUMBERS_AND_SHARE), (FACT, FACT_AND_SHARE)),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0240_what_the_board_was_asked_to_confirm")]
    operations = [
        migrations.AddField(
            model_name="boardseatoffer",
            name="withdrawn_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                    to="core.identity")),
        migrations.RunPython(install),
    ]
