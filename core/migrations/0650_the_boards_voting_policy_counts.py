from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

# The Board's voting Policy takes effect (direction 817). For a Board's vote in Discussion each rule comes from the
# constitution's clause, then from the Policy in force when the Suggestion started, then from what was set by hand, then from
# INTEVIA's default. The Policy is read once, as the Suggestion starts, and kept with its other settings. Each ballot names it.
# Votes of the members, of a Circle and at a Board meeting, and elections, never ask for it.
SQL = r"""
CREATE FUNCTION public.board_voting_policy_at(p_lo bigint, p_cut timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE law record; held jsonb; said jsonb;
BEGIN
    -- The newest law that the Board adopted by its own vote and whose words are a kept text. It takes the place of every
    -- earlier one, so an earlier Policy never comes back when this one ends or cannot be followed.
    SELECT b AS binding, kept.text_uuid, kept.version, kept.policy_values, kept.text INTO law
      FROM public.core_organismlawbinding b
      JOIN public.core_livingorganismevent act ON act.id = b.adoption_event_id
      JOIN public.core_libraryresourceversion words ON words.id = b.version_id
      JOIN LATERAL (SELECT t.* FROM public.core_votingpolicytext t
                     WHERE t.living_organism_id = p_lo AND t.text = words.content AND t.written_at <= act.recorded_at
                     ORDER BY t.version DESC LIMIT 1) kept ON true
     WHERE b.organism_id = p_lo AND b.law_class = 'POLICY' AND b.decision_route = 'CQ_GOVERNANCE_CIRCLE'
       AND b.in_force_from <= p_cut AND act.recorded_at <= p_cut
     ORDER BY b.in_force_from DESC, act.sequence DESC LIMIT 1;
    IF NOT FOUND THEN RETURN NULL; END IF;
    held := jsonb_build_object('binding', (law.binding).binding_uuid, 'law_version', (law.binding).version_id,
        'text', law.text_uuid, 'version', law.version, 'adopted_at', (law.binding).in_force_from);
    IF NOT public.l_visible_window(law.binding, p_cut, p_cut) THEN RETURN held || '{"state":"ENDED"}'::jsonb; END IF;
    IF public.board_voting_policy_fault(law.policy_values, true) IS NOT NULL
       OR public.board_voting_policy_text(law.policy_values) IS DISTINCT FROM law.text THEN
        RETURN held || '{"state":"OTHER_WORDS"}'::jsonb;
    END IF;
    held := held || jsonb_build_object('state', 'IN_FORCE', 'rules', public.board_voting_policy_rules(law.policy_values));
    -- Whether a trustee may abstain is answered from the constitution before voting opens (0421), and is kept among the
    -- settings with no clause beside it. Where a clause was found for that answer, it is the clause that speaks.
    SELECT c.rule INTO said FROM public.core_votingrulecheck c
     WHERE c.living_organism_id = p_lo AND c.body = 'BOARD' AND c.line = 'essentials' AND c.checked_at <= p_cut
     ORDER BY c.id DESC LIMIT 1;
    IF said->'copy' = (SELECT to_jsonb(i.id) FROM public.core_constitutionimport i
                        WHERE i.living_organism_id = p_lo AND i.approved_at <= p_cut ORDER BY i.approved_at DESC, i.id DESC LIMIT 1)
       AND said->>'abstain' IN ('YES','NO') AND coalesce(said#>'{sources,abstain}', '[]'::jsonb) <> '[]'::jsonb THEN
        held := jsonb_set(held, '{rules}', (held->'rules') - 'abstention') || '{"beside_clauses":true}'::jsonb;
    END IF;
    RETURN held;
END $$;

-- The settings that a Suggestion started with, and the Policy over them. A clause is laid over both by cq_scoped_settings.
CREATE FUNCTION public.cq_policy_baseline(p_baseline jsonb, p_policy jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
 SELECT p_baseline || coalesce(p_policy->'rules', '{}'::jsonb)
$$;

-- The same Policy over the rules of a Board's ballot, after the clauses and the Board's own default: a rule that a clause
-- set stays. How many must take part follows what the votes are counted from, so a clause that changes the one is never
-- left without the other.
CREATE FUNCTION public.cq_policy_rules(p_rules jsonb, p_policy jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE v_rules jsonb; v_clauses text[];
BEGIN
 IF p_policy->'rules' IS NULL THEN RETURN p_rules; END IF;
 SELECT coalesce(array_agg(DISTINCT k),'{}'::text[]) INTO v_clauses
   FROM jsonb_array_elements(p_rules->'applied_provisions') x CROSS JOIN LATERAL jsonb_object_keys(x->'value') k;
 v_rules:=p_rules||((p_policy->'rules')-ARRAY['quorum_form','quorum_value']-v_clauses);
 IF NOT 'quorum_form'=ANY(v_clauses) THEN
   v_rules:=(v_rules-ARRAY['quorum_share_numerator','quorum_share_denominator','quorum_share_rounding'])
     ||jsonb_build_object('quorum_form',CASE WHEN v_rules->>'threshold_base'='ELIGIBLE' THEN 'NO_FLOOR' ELSE 'MAJORITY' END,
                          'quorum_value',NULL);
 END IF;
 RETURN v_rules||jsonb_build_object('voting_policy',(p_policy-'rules')
   ||CASE WHEN v_clauses<>'{}'::text[] THEN '{"beside_clauses":true}'::jsonb ELSE '{}'::jsonb END);
END $$;
"""

OWNER = "(SELECT lo.organism_id FROM public.core_livingorganism lo WHERE lo.id=p_lo)"
STARTED = "     v_facts:=v_facts||jsonb_build_object('board_clarity_rule','SEATED_QUESTIONS');\n"
STARTED_NEW = STARTED + f"""     -- The Board's voting Policy is read now, and never again for this Suggestion. A vote begun at a meeting has its own rules.
     IF NOT v_facts ? 'meeting' AND public.board_voting_policy_at(p_lo,p_cut)->>'state'='IN_FORCE' THEN
       v_facts:=v_facts||jsonb_build_object('voting_policy',public.board_voting_policy_at(p_lo,p_cut));
       v_settings:=public.cq_scoped_settings(public.cq_policy_baseline(v_baseline,v_facts->'voting_policy'),
         {OWNER},p_board,p_thread,'CLARITY',p_cut);
     END IF;
"""
PROCEED = f"   v_settings:=public.cq_scoped_settings(v_start.facts->'baseline',{OWNER},\n"
CONFIRM = f"   v_settings:=public.cq_scoped_settings(v_start.facts->'baseline',\n     {OWNER},\n"
KEPT = "public.cq_policy_baseline(v_start.facts->'baseline',v_start.facts->'voting_policy')"
COUNT = "       v_rules:=public.cq_board_rules(p_lo,v_rules,p_cut);\n"
COUNT_NEW = COUNT + """       v_rules:=public.cq_policy_rules(v_rules,(SELECT s.facts->'voting_policy' FROM public.cq_round_acts s
         WHERE s.thread_uuid=p_thread AND s.operation='INITIATE' ORDER BY s.ordinal DESC LIMIT 1));
"""
RULES = (
    ("public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)",
     "08c80a95b0e68c00300528ef97dbbcf189e77e0bf3ac8ce0c86895ca2f91c319",
     STARTED, STARTED_NEW, (PROCEED, PROCEED.replace("v_start.facts->'baseline'", KEPT)),
     (CONFIRM, CONFIRM.replace("v_start.facts->'baseline'", KEPT))),
    ("public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)",
     "af7f3470bb72ded4ce0d2ea07d5132db3dfb9f646f4d96eb67183d642d5544fb", COUNT, COUNT_NEW),
)


def install(apps, editor):
    editor.execute(SQL, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0630_clarity_is_extended_once")]
    operations = [migrations.RunPython(install)]
