"""Count a Board's Discussion decision from trustees in office at the close."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


SQL = """
CREATE FUNCTION public.cq_board_vote(p_board uuid,p_thread uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
 -- Only Board decisions use the trustees' total; real elections keep their own count.
 SELECT EXISTS(SELECT FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id
   WHERE b.board_uuid=p_board AND c.kind='GOVERNANCE')
 AND (public.elect_attachment(p_thread) IS NULL
      OR public.elect_board_confirmation(public.elect_attachment(p_thread)))
$$;

CREATE FUNCTION public.cq_board_total(p_board uuid,p_cut timestamptz) RETURNS integer
LANGUAGE sql STABLE AS $$
 -- Count each seated membership once, using only places and ends known at the close.
 SELECT count(DISTINCT p.membership_id)::integer
 FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id
 JOIN public.core_circleparticipation p ON p.circle_id=c.id
 WHERE b.board_uuid=p_board AND c.kind='GOVERNANCE' AND p.seat_id IS NOT NULL
   AND greatest(p.received_at,p.recorded_at,p.effective_at)<=p_cut
   AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e
     WHERE e.participation_id=p.id
       AND greatest(e.received_at,e.recorded_at,e.effective_at)<=p_cut)
$$;

CREATE FUNCTION public.cq_board_rules(p_lo bigint,p_rules jsonb,p_cut timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE v_rules jsonb:=p_rules||'{"total":"SEATED_AT_CLOSE","waive_minimum":true}'::jsonb;
 v_named text[];
BEGIN
 -- Keep rules actually chosen by people or applied from the constitution.
 SELECT coalesce(array_agg(DISTINCT k),'{}'::text[]) INTO v_named FROM (
   SELECT k FROM public.core_cqact a
     CROSS JOIN LATERAL jsonb_object_keys(a.request->'changes') k
     WHERE a.organism_id=p_lo AND a.operation='SETTINGS'
       AND greatest(a.received_at,a.recorded_at,a.effective_at)<=p_cut
   UNION ALL
   SELECT k FROM jsonb_array_elements(p_rules->'applied_provisions') x
     CROSS JOIN LATERAL jsonb_object_keys(x->'value') k
 ) named;
 IF NOT ('threshold_base'=ANY(v_named)) THEN
   v_rules:=v_rules||'{"threshold_base":"ELIGIBLE"}'::jsonb;
 END IF;
 IF v_rules->>'threshold_base'='ELIGIBLE' AND NOT ('quorum_form'=ANY(v_named)) THEN
   v_rules:=v_rules||'{"quorum_form":"NO_FLOOR","quorum_value":null}'::jsonb;
 END IF;
 RETURN v_rules;
END;
$$;
"""

DECLARE = " v_abstain integer; v_attempt integer:=1;"
DECLARE_NEW = " v_board_total integer; v_abstain integer; v_attempt integer:=1;"
SCOPED = "     v_rules:=public.cq_scoped_settings(v_rules,v_owner,p_board,p_thread,'VOTE',p_cut);"
SCOPED_NEW = SCOPED + """
     IF public.cq_board_vote(p_board,p_thread) THEN
       v_rules:=public.cq_board_rules(p_lo,v_rules,p_cut);
     END IF;"""
COUNT_START = " IF public.elect_board_confirmation(att) THEN\n   v_count:=public.cq_count_decision"
COUNT_START_NEW = """ IF v_rules->>'total'='SEATED_AT_CLOSE' THEN
   v_board_total:=public.cq_board_total(p_board,v_cut);
 END IF;
""" + COUNT_START
NAMED = "   v_count:=public.cq_count_decision(v_rules,v_eligible,v_yes,v_no,v_abstain);"
NAMED_NEW = "   v_count:=public.cq_count_decision(v_rules,coalesce(v_board_total,v_eligible),v_yes,v_no,v_abstain);"
ORDINARY = " ELSIF att IS NULL THEN v_count:=public.cq_count_decision(v_rules,v_eligible,v_yes,v_no,v_abstain);"
ORDINARY_NEW = " ELSIF att IS NULL THEN v_count:=public.cq_count_decision(v_rules,coalesce(v_board_total,v_eligible),v_yes,v_no,v_abstain);"
RETRY = " v_retry:=v_count->>'kind'='NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION'"
RETRY_NEW = """ IF v_board_total IS NOT NULL THEN
   v_count:=v_count||jsonb_build_object('eligible',v_eligible,'board_total',v_board_total);
 END IF;
""" + RETRY

RULES = (
    ("public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)",
     "aa4db16d1195506efbe80b9c16be2f4c2d7c6a99c274f25a71ddcc3378bf2c14",
     DECLARE, DECLARE_NEW, (SCOPED, SCOPED_NEW), (COUNT_START, COUNT_START_NEW),
     (NAMED, NAMED_NEW), (ORDINARY, ORDINARY_NEW), (RETRY, RETRY_NEW)),
)


def install(apps, editor):
    """Open new Board ballots with the new count without rewriting any ballot."""
    editor.execute(SQL)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0306_the_charters_version_1_1_pinned")]
    operations = [migrations.RunPython(install)]
