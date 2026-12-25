"""A quorum of a number or a share, whichever is greater (direction 172, box 2).

"Two trustees, or the number nearest to one third of the trustees, whichever is greater" is how the Charity
Commission's model constitutions give a quorum. Main held a quorum as one form and one number, so it could not be
counted as written.

It is held where a clause's own provision is held, and the settings stay as they are. A clause of this kind is
two provisions citing the same clause for the same body: the number, as main already holds it (CQPT, ABSOLUTE), and
a new kind for the share:

    CQPT_SHARE  {"quorum_share_numerator": 1, "quorum_share_denominator": 3, "quorum_share_rounding": "NEAREST"}

Main lays each applied clause's values over the settings as they are (cq_scoped_settings, 0074), and a ballot
keeps the rules it opened with (0075), so the share reaches the count with two edits and no other:

- public.cq_check_provisions takes the new kind, checks its three fields, and refuses it unless the same clause
  gives a number for the same body and decision. It is a clause's rule only: it cannot be set by hand.
- public.cq_count_decision takes the greater of the number and the share of those who may vote, rounded as the
  clause says.

Rounding is UP, DOWN or NEAREST, and main never chooses. NEAREST is taken only where a half can never fall, which
is an odd denominator, as one third is. No settings key is added, so no organisation's settings change. A vote
already open keeps its rules, which hold no share. For any rules without the new keys the count is as before.

Each edit is pinned to the installed text: cq_check_provisions as migration 0078 left it, cq_count_decision as
migration 0075 left it. No later migration names either. Forward only (practice item 340).
"""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

KINDS = "     WHEN 'CQPT' THEN ARRAY['quorum_form','quorum_value','waive_minimum']\n"
KINDS_WITH_SHARE = KINDS + (
    "     WHEN 'CQPT_SHARE' THEN ARRAY['quorum_share_numerator','quorum_share_denominator','quorum_share_rounding']\n")

ONE_BOARD = "   -- An exact thread belongs to one board, even when the body selector is ALL_BOARDS.\n"
SHARE_CHECKED = """   IF setting_name='CQPT_SHARE' THEN
     -- A share of those who may vote, beside the number the same clause gives. Its fields are read as text first.
     IF law->>'stage'<>'VOTE' OR jsonb_typeof(val->'quorum_share_numerator') IS DISTINCT FROM 'number'
        OR jsonb_typeof(val->'quorum_share_denominator') IS DISTINCT FROM 'number'
        OR (val->>'quorum_share_numerator') !~ '^[1-9][0-9]{0,3}$'
        OR (val->>'quorum_share_denominator') !~ '^[1-9][0-9]{0,3}$'
        OR coalesce(val->>'quorum_share_rounding' IN ('UP','DOWN','NEAREST'),false) IS NOT TRUE
        THEN PERFORM public.cq_refuse('CQ_LAW'); END IF;
     -- NEAREST only where a half can never fall. The number comes from the same clause, body and decision.
     IF (val->>'quorum_share_numerator')::integer>(val->>'quorum_share_denominator')::integer
        OR (val->>'quorum_share_rounding'='NEAREST' AND (val->>'quorum_share_denominator')::integer%2=0)
        OR NOT EXISTS(SELECT FROM jsonb_array_elements(p_settings->'provisions') base
             WHERE jsonb_typeof(base)='object' AND base->>'setting'='CQPT' AND base->'value'->>'quorum_form'='ABSOLUTE'
               AND base-ARRAY['setting','value','denominator']=law-ARRAY['setting','value','denominator'])
        THEN PERFORM public.cq_refuse('CQ_LAW'); END IF;
   END IF;
""" + ONE_BOARD

FLOOR = " IF NOT coalesce((p_rules->>'waive_minimum')::boolean,false) THEN v_required:=greatest(3,v_required); END IF;\n"
FLOOR_THEN_SHARE = FLOOR + """ -- A number or a share, whichever is greater (migration 0219): the share of those who may vote, rounded as its clause says.
 IF p_rules ? 'quorum_share_denominator' THEN
   v_required:=greatest(v_required,(CASE p_rules->>'quorum_share_rounding'
     WHEN 'UP' THEN ceil(p_size::numeric*(p_rules->>'quorum_share_numerator')::int/(p_rules->>'quorum_share_denominator')::int)
     WHEN 'DOWN' THEN floor(p_size::numeric*(p_rules->>'quorum_share_numerator')::int/(p_rules->>'quorum_share_denominator')::int)
     WHEN 'NEAREST' THEN round(p_size::numeric*(p_rules->>'quorum_share_numerator')::int/(p_rules->>'quorum_share_denominator')::int)
     END)::int);
 END IF;
"""

RULES = (
    ("public.cq_check_provisions(bigint,uuid,jsonb,timestamptz)",
     "9db57d766a144dc5ea97fbf85c5c84af53b6cb81c6c54b140fee13aed9ec703f",
     KINDS, KINDS_WITH_SHARE, (ONE_BOARD, SHARE_CHECKED)),
    ("public.cq_count_decision(jsonb,integer,integer,integer,integer)",
     "683e41a1bf23393955ecf201a88cafcfc658634e24c6c4e862a2eabe76e98a18",
     FLOOR, FLOOR_THEN_SHARE),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0207_board_corrects_its_own_copied_number")]
    operations = [migrations.RunPython(install)]
