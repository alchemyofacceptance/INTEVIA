"""Hold a new Board decision in Clarity while a current question remains open."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


SQL = """
CREATE FUNCTION public.cq_board_questions(p_board uuid,p_thread uuid,p_reviewed uuid,p_before timestamptz,p_cut timestamptz)
RETURNS jsonb LANGUAGE sql STABLE AS $$
 -- A question on current words belongs to the seated trustee, even after
 -- a conflict. An ended place or earlier wording cannot hold this motion.
 SELECT coalesce(jsonb_agg(jsonb_build_object('member',q.facts->'member','question',q.act_uuid)
                          ORDER BY m.identity_id),'[]'::jsonb)
 FROM public.core_discboard b JOIN public.core_circleparticipation p ON p.circle_id=b.circle_id
 JOIN public.core_organismmembership m ON m.id=p.membership_id
 LEFT JOIN LATERAL (
   SELECT t.event_uuid FROM public.core_organismmembershiptransition t
   WHERE t.membership_id=m.id AND t.resulting_state='ACTIVE' AND t.prior_state IS DISTINCT FROM 'ACTIVE'
     AND greatest(t.received_at,t.recorded_at,t.effective_at)<=p_cut
   ORDER BY t.effective_at DESC,t.sequence DESC LIMIT 1
 ) period ON true
 JOIN LATERAL (
   SELECT a.act_uuid,a.operation,a.facts FROM public.core_cqact a
   WHERE a.thread_uuid=p_thread AND a.actor_id=m.identity_id
     AND a.facts#>>'{member,place}'=p.id::text
     AND a.facts#>>'{member,active_period}' IS NOT DISTINCT FROM period.event_uuid::text
     AND a.operation IN ('CONFIRM','QUESTION') AND a.effective_at<=p_before
     AND greatest(a.received_at,a.recorded_at,a.effective_at)<=p_cut
   ORDER BY a.ordinal DESC LIMIT 1
 ) q ON q.operation='QUESTION' AND coalesce(q.facts->>'pair',q.facts->>'version')=p_reviewed::text
 WHERE b.board_uuid=p_board AND p.seat_id IS NOT NULL
   AND greatest(p.received_at,p.recorded_at,p.effective_at)<=p_cut
   AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=p.id
     AND greatest(e.received_at,e.recorded_at,e.effective_at)<=p_cut)
$$;
CREATE FUNCTION public.cq_board_clarity_record(p_board uuid,p_cut timestamptz,p_status jsonb,p_questions jsonb)
RETURNS jsonb LANGUAGE sql STABLE AS $$
 -- Add seated people omitted by the eligible response reader. Preserve
 -- the existing response shape and retain identity references, not names
 -- or private conflict text. The authorised name reader resolves these.
 SELECT coalesce(jsonb_agg(
   coalesce(response.entry,jsonb_build_object(
     'member',coalesce(question.entry->'member',jsonb_build_object(
       'person',m.identity_id,'membership',m.membership_uuid,'place',p.id)),
     'response',CASE WHEN question.entry IS NOT NULL THEN 'QUESTION_UNCONFIRMED' ELSE 'NOT_ELIGIBLE' END))
     ||jsonb_build_object('identity',i.identity_id)
   ORDER BY m.identity_id),'[]'::jsonb)
 FROM public.core_discboard b JOIN public.core_circleparticipation p ON p.circle_id=b.circle_id
 JOIN public.core_organismmembership m ON m.id=p.membership_id
 JOIN public.core_identity i ON i.id=m.identity_id
 LEFT JOIN LATERAL (SELECT x.entry FROM jsonb_array_elements(p_status) x(entry)
     WHERE x.entry#>>'{member,place}'=p.id::text) response ON true
 LEFT JOIN LATERAL (SELECT x.entry FROM jsonb_array_elements(p_questions) x(entry)
     WHERE x.entry#>>'{member,place}'=p.id::text) question ON true
 WHERE b.board_uuid=p_board AND p.seat_id IS NOT NULL
   AND greatest(p.received_at,p.recorded_at,p.effective_at)<=p_cut
   AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=p.id
     AND greatest(e.received_at,e.recorded_at,e.effective_at)<=p_cut)
$$;
"""

RULES = (('public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)',
  '24149e6b53144393ea293b502fb5c0b3a97a76ee9a45f46fb212ee1d87b088a5',
  'v_facts jsonb; v_phase text;',
  "v_board_clarity boolean:=false; v_basis integer; v_questions jsonb:='[]'::jsonb;\n"
  ' v_facts jsonb; v_phase text;',
  ('   RETURN '
   "v_facts||jsonb_build_object('phase','PREPARATION','record_kind','GOVERNANCE','author',v_first.author_id,",
   "   -- The request's attachment is not yet installed when INITIATE is written.\n"
   '   IF public.cq_board_vote(p_board,p_thread)\n'
   "       AND (coalesce(p_args#>>'{attachment,kind}','')<>'ELECTION'\n"
   "            OR public.elect_board_confirmation(p_args->'attachment')) THEN\n"
   "     v_facts:=v_facts||jsonb_build_object('board_clarity_rule','SEATED_QUESTIONS');\n"
   '   END IF;\n'
   '   RETURN '
   "v_facts||jsonb_build_object('phase','PREPARATION','record_kind','GOVERNANCE','author',v_first.author_id,"),
  (" v_settings:=v_start.facts->'settings';",
   " v_settings:=v_start.facts->'settings';\n"
   ' -- A Suggestion started before this rule keeps its old Clarity procedure.\n'
   ' -- An express constitutional waiver of the clarity gate stays in force.\n'
   " v_board_clarity:=coalesce(v_start.facts->>'board_clarity_rule'='SEATED_QUESTIONS'\n"
   "                           AND (v_settings->>'clarity_gate')::boolean,false);"),
  ("   RETURN v_facts||jsonb_build_object('phase','WITHDRAWN');",
   "   IF NOT v_board_clarity OR v_head.phase='PREPARATION' THEN\n"
   "     RETURN v_facts||jsonb_build_object('phase','WITHDRAWN');\n"
   '   END IF;\n'
   '   -- A withdrawal in new Board Clarity also closes a response record.'),
  ("IF p_op NOT IN ('CLOSE','PROCEED','RESPONSE_DUE','CONFIRM','CONFLICT') THEN",
   "IF p_op NOT IN ('CLOSE','PROCEED','RESPONSE_DUE','CONFIRM','CONFLICT','WITHDRAW') THEN"),
  (" ELSIF p_op='CLOSE' THEN v_phase:='CLOSED'; END IF;",
   " ELSIF p_op='CLOSE' THEN v_phase:='CLOSED';\n ELSIF p_op='WITHDRAW' THEN v_phase:='WITHDRAWN'; END IF;"),
  ("WHEN r.operation='QUESTION' THEN 'QUESTION_UNCONFIRMED' WHEN r.operation='CONFIRM' THEN 'EARLIER_WORDING'",
   "WHEN r.operation='QUESTION' AND (NOT v_board_clarity OR "
   "coalesce(r.facts->>'pair',r.facts->>'version')=reviewed::text)\n"
   "           THEN 'QUESTION_UNCONFIRMED'\n"
   "         WHEN r.operation IN ('CONFIRM','QUESTION') THEN 'EARLIER_WORDING'"),
  (' v_count:=jsonb_array_length(v_confirmed); v_total:=jsonb_array_length(v_people);',
   ' v_count:=jsonb_array_length(v_confirmed); v_total:=jsonb_array_length(v_people);\n'
   ' v_basis:=CASE WHEN v_board_clarity THEN public.cq_board_total(p_board,p_cut) ELSE v_total END;\n'
   ' IF v_board_clarity THEN\n'
   '   v_questions:=public.cq_board_questions(p_board,p_thread,reviewed,v_before,p_cut);\n'
   '   -- The pending CONFIRM has not reached the ledger yet. It resolves this\n'
   "   -- person's question in exactly the same computation that counts it clear.\n"
   "   IF p_op='CONFIRM' THEN\n"
   "     SELECT coalesce(jsonb_agg(q.value ORDER BY q.pos),'[]'::jsonb) INTO v_questions\n"
   '     FROM jsonb_array_elements(v_questions) WITH ORDINALITY q(value,pos)\n'
   "     WHERE q.value#>>'{member,person}'<>p_actor::text;\n"
   '   END IF;\n'
   ' END IF;\n'
   " v_required:=coalesce(ceil(v_basis::numeric*(v_settings->>'cdpt_percent')::int/100)::int,v_basis/2+1);"),
  ('IF NOT public.cq_enough(p_board,p_thread,v_total,p_cut) OR v_count<>v_total THEN RETURN v_facts; END IF;',
   'IF NOT public.cq_enough(p_board,p_thread,v_total,p_cut) OR v_count<>v_total\n'
   '      OR (v_board_clarity AND (v_count<v_required OR jsonb_array_length(v_questions)>0))\n'
   '     THEN RETURN v_facts; END IF;'),
  ("v_required:=coalesce(ceil(v_total::numeric*(v_settings->>'cdpt_percent')::int/100)::int,v_total/2+1);",
   "v_required:=coalesce(ceil(v_basis::numeric*(v_settings->>'cdpt_percent')::int/100)::int,v_basis/2+1);"),
  ("   IF p_cut<v_head.deadline AND v_count<>v_total THEN PERFORM public.cq_refuse('CQ_WINDOW'); END IF;",
   '   IF v_board_clarity AND jsonb_array_length(v_questions)>0 AND\n'
   '       (p_cut<v_head.deadline OR NOT EXISTS(SELECT FROM public.core_cqact ext\n'
   "          WHERE ext.thread_uuid=p_thread AND ext.act_uuid=v_head.act_uuid AND ext.operation='EXTEND'))\n"
   "     THEN PERFORM public.cq_refuse('CQ_OPEN_QUESTION'); END IF;\n"
   "   IF p_cut<v_head.deadline AND v_count<>v_total THEN PERFORM public.cq_refuse('CQ_WINDOW'); END IF;"),
  (' RETURN '
   "v_facts||jsonb_build_object('clarity_gate',v_settings->'clarity_gate','clarity_deadline',v_head.deadline,'eligible',v_people,",
   ' IF v_board_clarity THEN\n'
   "   v_facts:=v_facts||jsonb_build_object('clarity_board_total',v_basis,'open_questions',v_questions);\n"
   '   v_status:=public.cq_board_clarity_record(p_board,p_cut,v_status,v_questions);\n'
   ' END IF;\n'
   ' RETURN '
   "v_facts||jsonb_build_object('clarity_gate',v_settings->'clarity_gate','clarity_deadline',v_head.deadline,'eligible',v_people,")),
 ('public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)',
  'f4e531b2fa0ecf77494e132f27bfa1c637173638813170ef5a43fdb4939d1a5f',
  "     ELSIF v_ready.operation='RESPONSE_DUE' AND (v_ready.facts->>'clarity_gate')::boolean",
  "     ELSIF v_ready.operation='RESPONSE_DUE' AND v_ready.facts ? 'clarity_board_total'\n"
  "        AND (v_ready.facts->>'clarity_board_total')::int<3 THEN v_block:='CQ_THREE';\n"
  "     ELSIF v_ready.operation='RESPONSE_DUE' AND v_ready.facts ? 'clarity_board_total'\n"
  "        AND jsonb_array_length(v_ready.facts->'confirmed')<(v_ready.facts->>'required')::int\n"
  "        THEN v_block:='CQ_CDPT';\n"
  "     ELSIF v_ready.operation='RESPONSE_DUE' AND v_ready.facts ? 'clarity_board_total'\n"
  "        AND jsonb_array_length(v_ready.facts->'open_questions')>0 THEN v_block:='CQ_OPEN_QUESTION';\n"
  "     ELSIF v_ready.operation='RESPONSE_DUE' AND (v_ready.facts->>'clarity_gate')::boolean",
  ("WHEN 'CQ_CDPT' THEN 'NO_DECISION_CLARITY_THRESHOLD' ELSE 'NO_DECISION_MOTION_UNAVAILABLE' END)",
   "WHEN 'CQ_CDPT' THEN 'NO_DECISION_CLARITY_THRESHOLD'\n"
   "             WHEN 'CQ_OPEN_QUESTION' THEN 'NO_DECISION_OPEN_QUESTION' ELSE "
   "'NO_DECISION_MOTION_UNAVAILABLE' END)"),
  ('     IF v_block IS NOT NULL THEN',
   "     IF v_ready.facts ? 'clarity_board_total' THEN\n"
   "       v_clarity_record:=jsonb_build_object('clarity_board_total',v_ready.facts->'clarity_board_total',\n"
   "         'clarity_required',v_ready.facts->'required','responses',v_ready.facts->'responses',\n"
   "         'open_questions',v_ready.facts->'open_questions');\n"
   '     END IF;\n'
   '     IF v_block IS NOT NULL THEN'),
  ('v_board_total integer; v_abstain integer;',
   "v_clarity_record jsonb:='{}'::jsonb; v_board_total integer; v_abstain integer;"),
  ("RETURN jsonb_build_object('phase','RESULT','event_kind','DECISION','ballot',NULL,",
   "RETURN v_clarity_record||jsonb_build_object('phase','RESULT','event_kind','DECISION','ballot',NULL,"),
  ("'clarity_confirmed',jsonb_array_length(v_ready.facts->'confirmed'),'clarity_required',v_ready.facts->'required') "
   "ELSE '{}'::jsonb END);",
   "'clarity_confirmed',jsonb_array_length(v_ready.facts->'confirmed'),'clarity_required',v_ready.facts->'required')\n"
   "             || CASE WHEN v_ready.facts ? 'clarity_board_total' THEN\n"
   "                 jsonb_build_object('clarity_board_total',v_ready.facts->'clarity_board_total') ELSE "
   "'{}'::jsonb END\n"
   "             ELSE '{}'::jsonb END);"),
  ("     v_setting:=(v_open.facts->>'settings_version')::uuid; v_attempt:=2; v_previous:=v_prior.act_uuid;",
   "     v_setting:=(v_open.facts->>'settings_version')::uuid; v_attempt:=2; v_previous:=v_prior.act_uuid;\n"
   "     IF v_open.facts ? 'clarity_board_total' THEN\n"
   "       v_clarity_record:=jsonb_build_object('clarity_board_total',v_open.facts->'clarity_board_total',\n"
   "         'clarity_required',v_open.facts->'clarity_required','responses',v_open.facts->'responses',\n"
   "         'open_questions',v_open.facts->'open_questions');\n"
   '     END IF;'),
  ("     (CASE WHEN p_op='PROCEED' THEN v_ready.facts ELSE '{}'::jsonb END) || "
   "jsonb_build_object('phase','VOTING',",
   "     (CASE WHEN p_op='PROCEED' THEN v_ready.facts ELSE '{}'::jsonb END) || v_clarity_record || "
   "jsonb_build_object('phase','VOTING',")))

def install(apps, editor):
    """Extend the installed readers; existing acts and settings are untouched."""
    editor.execute(SQL)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0331_board_discussion_floors")]
    operations = [migrations.RunPython(install)]
