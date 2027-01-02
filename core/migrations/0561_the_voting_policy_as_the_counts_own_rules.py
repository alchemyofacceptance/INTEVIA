from django.db import migrations

# The values of a Board's voting Policy as the rules that the count itself reads (direction 798, the first part of E1).
# The text of 0560 says what these rules do. Nothing reads this function yet: the effect at adoption will, and until then
# no vote is counted by it.
RULES = r"""
CREATE FUNCTION public.board_voting_policy_rules(p_values jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog, public AS $$
DECLARE fault text := public.board_voting_policy_fault(p_values, true); found jsonb; share integer[];
BEGIN
    IF fault IS NOT NULL THEN RAISE EXCEPTION 'BOARD_VOTING_POLICY_VALUE %', fault USING ERRCODE = '23514'; END IF;
    found := jsonb_build_object(
        'clarity_stage', p_values->>'clarity' = 'on',
        'cdpt_percent', CASE p_values->>'clear' WHEN 'all' THEN 100 WHEN 'percent' THEN (p_values->>'clear_percent')::integer END,
        'vote_days', (p_values->>'days')::integer,
        'abstention', (p_values->>'abstain')::boolean,
        'threshold_base', CASE p_values->>'total' WHEN 'all' THEN 'ELIGIBLE' WHEN 'cast' THEN 'VOTES_CAST' ELSE 'PARTICIPANTS' END);
    -- All trustees in office at the close are the total, and no second floor of taking part stands beside it (0330).
    -- Another total keeps the floor that the text names: more than half of all trustees take part.
    found := found || CASE WHEN p_values->>'total' = 'all'
        THEN '{"quorum_form":"NO_FLOOR","quorum_value":null}'::jsonb ELSE '{"quorum_form":"MAJORITY","quorum_value":null}'::jsonb END;
    share := CASE p_values->>'carried' WHEN 'three_fifths' THEN ARRAY[3,5] WHEN 'two_thirds' THEN ARRAY[2,3]
        WHEN 'three_quarters' THEN ARRAY[3,4] WHEN 'everyone' THEN ARRAY[1,1]
        WHEN 'percent' THEN ARRAY[(p_values->>'carried_percent')::integer,100] END;
    RETURN found || CASE WHEN share IS NULL THEN '{"threshold":"MAJORITY","numerator":null,"denominator":null}'::jsonb
        ELSE jsonb_build_object('threshold', 'FRACTION', 'numerator', share[1], 'denominator', share[2]) END;
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0560_the_boards_voting_policy_text_and_draft"),
    ]

    operations = [
        migrations.RunSQL(RULES),
    ]
