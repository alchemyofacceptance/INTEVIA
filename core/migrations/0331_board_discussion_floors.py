"""Keep a Board's three seated trustees distinct from the people who may answer."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


SQL = """
CREATE FUNCTION public.cq_enough(p_board uuid,p_thread uuid,p_voters integer,p_cut timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
 -- A Board decision needs three seated trustees and somebody able to vote.
 -- All other ballots retain the existing three-person electorate floor.
 SELECT CASE WHEN public.cq_board_vote(p_board,p_thread)
   THEN public.cq_board_total(p_board,p_cut)>=3 AND p_voters>=1
   ELSE p_voters>=3 END
$$;
"""

# Change only the named floor checks, keeping the rest of each installed rule.
RULES = (
    ('public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)',
     '881e80ee0c9a3ac5e05dc1b7dea100e5dd74d0e5d57c4c0a86e5bf926d950ef7',
     'IF v_total<3 OR v_count<>v_total THEN RETURN v_facts; END IF;',
     'IF NOT public.cq_enough(p_board,p_thread,v_total,p_cut) OR v_count<>v_total THEN RETURN v_facts; END IF;',
     ("IF v_total<3 THEN PERFORM public.cq_refuse('CQ_THREE'); END IF;",
      "IF NOT public.cq_enough(p_board,p_thread,v_total,p_cut) THEN PERFORM public.cq_refuse('CQ_THREE'); END IF;"),
     ("IF jsonb_array_length(v_electorate)<3 THEN PERFORM public.cq_refuse('CQ_THREE'); END IF;",
      "IF NOT public.cq_enough(p_board,p_thread,jsonb_array_length(v_electorate),p_cut) THEN PERFORM public.cq_refuse('CQ_THREE'); END IF;"),
    ),
    ('public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)',
     'a3cb708fbd7e2415673b9392ac9584c9279137153f77783b944876cd1c2dd067',
     "AND jsonb_array_length(v_ready.facts->'eligible')>=3 THEN v_block:='CQ_CDPT';",
     "AND public.cq_enough(p_board,p_thread,jsonb_array_length(v_ready.facts->'eligible'),p_cut) THEN v_block:='CQ_CDPT';",
     ("ELSIF jsonb_array_length(v_roster)<3 THEN v_block:='CQ_THREE'; END IF;",
      "ELSIF NOT public.cq_enough(p_board,p_thread,jsonb_array_length(v_roster),p_cut) THEN v_block:='CQ_THREE'; END IF;"),
     ("IF jsonb_array_length(v_roster)<3 THEN PERFORM public.cq_refuse('CQ_THREE'); END IF;",
      "IF NOT public.cq_enough(p_board,p_thread,jsonb_array_length(v_roster),p_cut) THEN PERFORM public.cq_refuse('CQ_THREE'); END IF;"),
     ('v_retry AND jsonb_array_length(public.cq_open_roster(v_ready.facts,p_board,p_thread,p_cut))>=3',
      'v_retry AND public.cq_enough(p_board,p_thread,jsonb_array_length(public.cq_open_roster(v_ready.facts,p_board,p_thread,p_cut)),p_cut)'),
    ),
    ('public.cq_can_settle(uuid,timestamptz)',
     'af1808fbdcb2bcf61c733811534bdb5208834b05ed3ba7addd244dfa2d0f1672',
     '(SELECT count(*)<3 OR count(*)=count(v.choice) FROM public.cq_ballot_entries(o.act_uuid,p_cut) v)',
     """(SELECT (o.facts->'rules'->>'total' IS DISTINCT FROM 'SEATED_AT_CLOSE' AND count(*)<3)
                OR count(*)=count(v.choice) FROM public.cq_ballot_entries(o.act_uuid,p_cut) v)""",
    ),
    ('public.board_smallest_gate(public.core_cqact,timestamptz)',
     'ed067637ff133425bb9a6d880069322bcb8f7e477a549a206b91a9d055de5a7f',
     'DECLARE v_circle bigint; v_need integer; v_have integer;',
     'DECLARE v_circle bigint; v_need integer; v_have integer; v_at timestamptz:=p_cut;',
     (""" v_need:=public.board_smallest(p_act.organism_id,p_cut);
 v_have:=public.board_seated(v_circle,p_cut);""",
      """ IF p_act.operation='SETTLE' THEN
   -- Read the law and the seats at the same cut as the ballot, not at a later press.
   v_at:=(p_act.facts->>'closed_at')::timestamptz;
   v_have:=public.cq_board_total(p_act.board_uuid,v_at);
 ELSE
   v_have:=public.board_seated(v_circle,v_at);
 END IF;
 v_need:=public.board_smallest(p_act.organism_id,v_at);"""),
    ),
    ('public.cq4_eligible(bigint,timestamptz)',
     '35baea71ad731e1d82c2b0625c5286ff1e1927476209e79c8b107eb8b9ff3e36',
     """SELECT count(*)::integer FROM public.core_organismmembership m CROSS JOIN public.cq4_holder(p_lo,p_cut) h
 WHERE m.living_organism_id=p_lo AND public.disc_member_state(p_lo,m.identity_id,p_cut)='ACTIVE'
 AND public.disc_audience(p_lo,h.holder_circle,m.identity_id,'MEMBERS',p_cut)""",
     """SELECT coalesce((
   SELECT CASE WHEN EXISTS(SELECT FROM public.core_circle c WHERE c.id=h.holder_circle AND c.kind='GOVERNANCE')
     THEN public.cq_board_total(h.holder_board,p_cut)
     ELSE (SELECT count(*)::integer FROM public.core_organismmembership m
       WHERE m.living_organism_id=p_lo AND public.disc_member_state(p_lo,m.identity_id,p_cut)='ACTIVE'
       AND public.disc_audience(p_lo,h.holder_circle,m.identity_id,'MEMBERS',p_cut)) END
   FROM public.cq4_holder(p_lo,p_cut) h
 ),0)""",
    ),
)


def install(apps, editor):
    """Install the shared floor and amend the five pinned readers without touching saved acts."""
    editor.execute(SQL)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0330_board_discussion_count")]
    operations = [migrations.RunPython(install)]
