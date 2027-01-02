"""Who opens and closes requests to join a Circle: the organisation's Policy, kept on the chain that keeps Course visibility.

The organisation's choice is a vote of its Board where a Board can vote, and otherwise a direct act of the Organisation
Coordinator. Where the Board decides for one Circle, its vote writes the one entry in that Circle's own chain.
"""

from django.db import migrations


FUNCTIONS = r"""
-- A Board that is active, with voting on and three people who can vote.
CREATE FUNCTION public.circle_requests_board(p_lo bigint,p_cut timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT coalesce((SELECT (public.cq_settings_at(p_lo,p_cut)->>'enabled')::boolean AND coalesce(
    (SELECT public.cq_board_total(b.board_uuid,p_cut) FROM public.core_discboard b WHERE b.organism_id=p_lo AND b.circle_id=gov.id),3)>=3
   FROM (SELECT public.cq3_board(p_lo,p_cut,p_cut) AS id) gov WHERE gov.id IS NOT NULL),false)
$$;

CREATE FUNCTION public.circle_requests_version(p_lo bigint,p_cut timestamptz)
RETURNS public.core_cqact LANGUAGE sql STABLE AS $$
 SELECT i.* FROM public.core_cqact i WHERE i.organism_id=p_lo AND i.operation IN ('IMPLEMENT','CIRCLE_REQUESTS')
  AND i.facts->'domain_plan'->>'domain'='CIRCLE_REQUESTS' AND i.facts->'domain_plan'->>'circle' IS NULL
  AND i.effective_at<=p_cut AND i.recorded_at<=p_cut ORDER BY i.ordinal DESC LIMIT 1
$$;

CREATE FUNCTION public.circle_requests_policy(p_lo bigint,p_cut timestamptz)
RETURNS text LANGUAGE sql STABLE AS $$
 SELECT coalesce((public.circle_requests_version(p_lo,p_cut)).facts->'domain_plan'->>'choice','CIRCLE')
$$;

-- Who holds the power now. While no Board can vote, the Organisation Coordinator stands in, as for the other settings.
CREATE FUNCTION public.circle_requests_decider(p_lo bigint,p_cut timestamptz)
RETURNS text LANGUAGE sql STABLE AS $$
 SELECT CASE WHEN p.choice IN ('BOARD','BOTH') AND NOT public.circle_requests_board(p_lo,p_cut) THEN 'COORDINATOR' ELSE p.choice END
 FROM (SELECT public.circle_requests_policy(p_lo,p_cut) AS choice) p
$$;

CREATE OR REPLACE FUNCTION public.circle_requests_office(p_circle bigint,p_person bigint,p_cut timestamptz,p_known timestamptz)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
 SELECT CASE public.circle_requests_decider(c.parent_organism_id,p_cut)
   WHEN 'BOARD' THEN NULL
   WHEN 'CIRCLE' THEN CASE WHEN c.kind='GENERIC' THEN public.circle_current_office(c.id,p_person,p_cut,p_known)
                           ELSE public.u4j_office(c.id,p_person,p_cut,p_known) END
   ELSE public.circle_lo_office(c.parent_organism_id,p_person,p_cut,p_known) END
 FROM public.core_circle c WHERE c.id=p_circle AND public.circle_requests_ordinary(c.id)
$$;

CREATE FUNCTION public.circle_requests_check(p_lo bigint,p_choice text,p_predecessor text,p_cut timestamptz)
RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT CASE WHEN p_predecessor IS DISTINCT FROM v.act_uuid::text THEN
   jsonb_build_object('code','CQ_REQUESTS_STALE','reason','This setting has changed. Check the current setting and try again.')
  WHEN p_choice=coalesce(v.facts->'domain_plan'->>'choice','CIRCLE') THEN
   jsonb_build_object('code','CQ_REQUESTS_UNCHANGED','reason','This setting is already in force.')
  ELSE jsonb_build_object('domain','CIRCLE_REQUESTS','circle',NULL,'choice',p_choice,'predecessor',v.act_uuid,
   'previous_choice',coalesce(v.facts->'domain_plan'->>'choice','CIRCLE')) END
 FROM (SELECT 1) one LEFT JOIN LATERAL public.circle_requests_version(p_lo,p_cut) v ON true
$$;

-- What the Board's vote would do: the organisation's Policy, or requests to join one Circle.
CREATE FUNCTION public.circle_requests_plan(p_lo bigint,p_board uuid,p_actor bigint,p_att jsonb,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE spec jsonb:=p_att->'spec'; choice text:=spec->>'choice'; target public.core_circle; plan jsonb; newest uuid; gov bigint;
BEGIN
 gov:=public.cq3_board(p_lo,p_cut,p_cut);
 IF gov IS NULL OR NOT EXISTS(SELECT FROM public.core_discboard b WHERE b.board_uuid=p_board AND b.organism_id=p_lo AND b.circle_id=gov)
 THEN RETURN jsonb_build_object('code','CQ_BODY','reason','This board cannot decide this act. Put it forward in the body that owns it.'); END IF;
 IF (p_att->>'text')::jsonb IS DISTINCT FROM spec THEN PERFORM public.cq_refuse('CQ_SETTINGS_WORDING'); END IF;
 IF NOT(spec ?& ARRAY['organism','predecessor','choice']) OR spec-ARRAY['organism','circle','predecessor','choice']<>'{}'::jsonb
    OR jsonb_typeof(spec->'predecessor') NOT IN ('string','null') OR choice IS NULL
    OR (spec ? 'circle' AND (jsonb_typeof(spec->'circle')<>'string' OR choice NOT IN ('ON','OFF')))
    OR (NOT spec ? 'circle' AND choice NOT IN ('CIRCLE','BOARD','COORDINATOR','BOTH'))
 THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
 IF (public.cq_settings_at(p_lo,p_cut)->>'enabled')::boolean IS NOT TRUE THEN
   RETURN jsonb_build_object('code','CQ_DISABLED','reason','Voting is off.'); END IF;
 IF NOT spec ? 'circle' THEN
   plan:=public.circle_requests_check(p_lo,choice,spec->>'predecessor',p_cut);
   RETURN CASE WHEN plan ? 'reason' THEN plan ELSE plan||jsonb_build_object('route','CQ_GOVERNANCE_CIRCLE') END;
 END IF;
 SELECT * INTO target FROM public.core_circle c WHERE c.parent_organism_id=p_lo AND c.circle_uuid::text=spec->>'circle';
 IF target.id IS NULL OR NOT public.circle_requests_ordinary(target.id) THEN PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
 IF public.circle_requests_decider(p_lo,p_cut) NOT IN ('BOARD','BOTH') THEN
   RETURN jsonb_build_object('code','CQ_BODY','reason','The Board does not decide this at present.'); END IF;
 IF public.circle_effective_state(target.id,p_cut,p_cut) IS DISTINCT FROM 'ACTIVE' THEN
   RETURN jsonb_build_object('code','CQ_BODY','reason','The Circle is not active.'); END IF;
 SELECT e.event_uuid INTO newest FROM public.core_circlestateevent e WHERE e.circle_id=target.id AND e.action='SET_REQUESTS'
   AND e.recorded_at<=p_cut ORDER BY e.sequence DESC LIMIT 1;
 IF spec->>'predecessor' IS DISTINCT FROM newest::text THEN
   RETURN jsonb_build_object('code','CQ_REQUESTS_STALE','reason','This setting has changed. Check the current setting and try again.'); END IF;
 IF (choice='ON')=public.circle_requests_on(target.id,NULL,p_cut) THEN
   RETURN jsonb_build_object('code','CQ_REQUESTS_UNCHANGED','reason','This setting is already in force.'); END IF;
 RETURN jsonb_build_object('domain','CIRCLE_REQUESTS','route','CQ_GOVERNANCE_CIRCLE','circle',target.circle_uuid,'choice',choice,
   'predecessor',newest,'previous_choice',CASE choice WHEN 'ON' THEN 'OFF' ELSE 'ON' END);
EXCEPTION WHEN invalid_text_representation THEN
 PERFORM public.cq_refuse('CQ_SETTINGS_WORDING'); RETURN NULL;
END $$;

-- The Organisation Coordinator's own act, only while no Board can vote.
CREATE FUNCTION public.circle_requests_basis(p_lo bigint,p_actor bigint,p_args jsonb,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE office uuid;
BEGIN
 IF public.disc_member_state(p_lo,p_actor,p_cut) IS DISTINCT FROM 'ACTIVE' THEN PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
 office:=public.circle_lo_office(p_lo,p_actor,p_cut,p_cut);
 IF office IS NULL THEN PERFORM public.cq_refuse('CQ_REQUESTS_OFFICE'); END IF;
 IF public.circle_requests_board(p_lo,p_cut) THEN PERFORM public.cq_refuse('CQ_REQUESTS_VOTE'); END IF;
 IF jsonb_typeof(p_args) IS DISTINCT FROM 'object' OR NOT(p_args ?& ARRAY['choice','predecessor'])
    OR p_args-ARRAY['choice','predecessor']<>'{}'::jsonb OR jsonb_typeof(p_args->'predecessor') NOT IN ('string','null')
    OR coalesce(p_args->>'choice','') NOT IN ('CIRCLE','COORDINATOR') THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
 RETURN jsonb_build_object('kind','OFFICE','reference',office,'route','ORGANISATION_COORDINATOR',
   'organism',(SELECT organism_id FROM public.core_livingorganism WHERE id=p_lo));
END $$;

CREATE FUNCTION public.circle_requests_direct(p_lo bigint,p_actor bigint,p_args jsonb,p_received timestamptz,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE basis jsonb; plan jsonb;
BEGIN
 basis:=public.circle_requests_basis(p_lo,p_actor,p_args,p_cut);
 IF basis IS DISTINCT FROM public.circle_requests_basis(p_lo,p_actor,p_args,p_received) THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 plan:=public.circle_requests_check(p_lo,p_args->>'choice',p_args->>'predecessor',p_cut);
 IF plan ? 'reason' THEN PERFORM public.cq_refuse(plan->>'code'); END IF;
 RETURN jsonb_build_object('authority',basis,'domain_plan',plan||jsonb_build_object('route','ORGANISATION_COORDINATOR'));
END $$;

-- The Board's vote writes the entry in the Circle's own chain, and its Circle Coordinators read it on Home.
CREATE FUNCTION public.circle_requests_apply(a public.core_cqact) RETURNS void LANGUAGE plpgsql AS $$
DECLARE c public.core_circle; h public.core_circlestateevent; mark text:='requests-vote:'||a.act_uuid;
BEGIN
 IF pg_trigger_depth()<1 OR public.cq3_implement_source(a) IS DISTINCT FROM a.authority_source THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 SELECT * INTO STRICT c FROM public.core_circle WHERE parent_organism_id=a.organism_id
   AND circle_uuid::text=a.facts->'domain_plan'->>'circle' FOR UPDATE;
 SELECT * INTO STRICT h FROM public.core_circlestateevent WHERE circle_id=c.id ORDER BY sequence DESC LIMIT 1;
 PERFORM public.s015_append_event('core_circle',c.id,'SET_REQUESTS','ACTIVE',a.effective_at,a.received_at,a.received_at,a.actor_id,
   (SELECT founding_authority_basis_id FROM public.core_livingorganism WHERE id=a.organism_id),
   public.disc_decision(a.authority_source,a.fingerprint),'requests:'||lower(a.facts->'domain_plan'->>'choice'),
   mark,a.fingerprint,'{}'::jsonb,NULL,a.act_uuid,h.id,h.sequence::integer,NULL,mark,mark);
 PERFORM public.s015_refresh_governed_cache('core_circle',c.id,a.effective_at,NULL);
 INSERT INTO public.core_homenotice(recipient_id,kind,record_id,happened_at)
  SELECT DISTINCT x.person,'requests',e.id,e.recorded_at FROM public.core_circlestateevent e
   CROSS JOIN LATERAL public.circle_holders(c.id,e.effective_at,e.recorded_at) x WHERE e.circle_id=c.id AND e.event_uuid=a.act_uuid
  ON CONFLICT (recipient_id,kind,record_id) DO NOTHING;
END $$;

CREATE FUNCTION public.circle_requests_voted(e public.core_circlestateevent) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.core_cqact i JOIN public.core_livingorganism lo ON lo.id=i.organism_id
   JOIN public.core_circle c ON c.id=e.circle_id AND c.parent_organism_id=lo.id
  WHERE i.act_uuid=e.event_uuid AND i.operation='IMPLEMENT' AND i.execution_xid=pg_current_xact_id()
   AND public.cq3_implement_source(i)=i.authority_source AND i.facts->'domain_plan'->>'domain'='CIRCLE_REQUESTS'
   AND i.facts->'domain_plan'->>'circle'=c.circle_uuid::text AND public.circle_requests_ordinary(c.id)
   AND e.evidence_reference='requests:'||lower(i.facts->'domain_plan'->>'choice')
   AND (e.evidence_reference='requests:on')<>public.circle_requests_on(c.id,e.sequence,e.recorded_at)
   AND e.prior_state='ACTIVE' AND e.resulting_state='ACTIVE' AND e.actor_id IS NULL AND e.entry_mode='COMPOSED'
   AND e.composing_rule_reference='requests-vote:'||i.act_uuid AND e.enterer_identity_id=i.actor_id AND e.composer_identity_id=i.actor_id
   AND e.authority_basis_id=lo.founding_authority_basis_id AND e.payload_fingerprint=i.fingerprint
   AND e.authority_decision_reference=public.disc_decision(i.authority_source,i.fingerprint)
   AND (e.effective_at,e.occurred_at,e.received_at)=(i.effective_at,i.received_at,i.received_at) AND e.effective_until IS NULL)
$$;
"""

ORDINARY = r"""
CREATE FUNCTION public.circle_requests_ordinary(p_circle bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.core_circle c WHERE c.id=p_circle AND c.kind IN ('GENERIC','FINANCE','OPERATIONS')
  AND NOT EXISTS (SELECT FROM public.cmt_mandates h WHERE h.organism_id=c.parent_organism_id AND h.circle_id=c.id))
$$;
"""

EDITS = {
    "cq_input()": [
        ("ELSIF NEW.operation='COURSE_VISIBILITY' THEN\n   IF NEW.board_uuid", """ELSIF NEW.operation='CIRCLE_REQUESTS' THEN
   IF NEW.board_uuid IS NOT NULL OR NEW.thread_uuid IS NOT NULL THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
   NEW.facts:=public.circle_requests_direct(NEW.organism_id,NEW.actor_id,NEW.request,NEW.received_at,v_stamp);
   v_source:=NEW.facts->'authority';
 ELSIF NEW.operation='COURSE_VISIBILITY' THEN
   IF NEW.board_uuid"""),
        ("WHEN 'COURSE_VISIBILITY' THEN ARRAY[", "WHEN 'CIRCLE_REQUESTS' THEN ARRAY['choice','predecessor'] WHEN 'COURSE_VISIBILITY' THEN ARRAY["),
        ("ELSIF NEW.operation='COURSE_VISIBILITY' THEN\n   IF v_source IS NULL", "ELSIF NEW.operation IN ('COURSE_VISIBILITY','CIRCLE_REQUESTS') THEN\n   IF v_source IS NULL"),
    ],
    "cq_complete()": [
        (" IF v_act.operation='COURSE_VISIBILITY' THEN", """ IF v_act.operation='CIRCLE_REQUESTS' THEN
   IF v_act.authority_source IS DISTINCT FROM v_act.facts->'authority' OR v_act.authority_source IS DISTINCT FROM
      public.circle_requests_basis(v_act.organism_id,v_act.actor_id,v_act.request,public.intevia_clock_statement())
   THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
   RETURN NULL;
 END IF;
 IF v_act.operation='COURSE_VISIBILITY' THEN"""),
    ],
    "cq3_plan(bigint,uuid,bigint,jsonb,timestamptz)": [
        ("'CIRCLE_COURSE_VISIBILITY','ELECTION'", "'CIRCLE_COURSE_VISIBILITY','CIRCLE_REQUESTS','ELECTION'"),
        (" IF op='CIRCLE_COURSE_VISIBILITY' THEN", " IF op='CIRCLE_REQUESTS' THEN RETURN public.circle_requests_plan("
         "p_lo,p_board,p_actor,p_attachment,p_cut); END IF;\n IF op='CIRCLE_COURSE_VISIBILITY' THEN"),
    ],
    "cq3_apply()": [
        (" IF plan->>'domain' IN ('COMMITTEE',", """ IF plan->>'domain'='CIRCLE_REQUESTS' THEN
   IF plan->>'circle' IS NOT NULL THEN PERFORM public.circle_requests_apply(NEW); END IF;
   RETURN NULL;
 END IF;
 IF plan->>'domain' IN ('COMMITTEE',"""),
    ],
    "cq3_check_committed(public.core_cqact)": [
        (" IF plan->>'domain'='SETTINGS' THEN", """ IF plan->>'domain'='CIRCLE_REQUESTS' THEN
   IF public.cq3_implement_source(a) IS DISTINCT FROM a.authority_source OR NOT EXISTS(SELECT FROM public.core_cqact r
        WHERE r.act_uuid::text=a.request->>'result' AND r.facts->'domain_plan'=plan)
      OR (plan->>'circle' IS NOT NULL AND NOT EXISTS(SELECT FROM public.core_circlestateevent x JOIN public.core_circle c ON c.id=x.circle_id
        WHERE x.event_uuid=a.act_uuid AND x.action='SET_REQUESTS' AND c.circle_uuid::text=plan->>'circle'))
   THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
   RETURN;
 END IF;
 IF plan->>'domain'='SETTINGS' THEN"""),
    ],
    "circle_command_valid()": [
        (" IF NEW.action='SET_REQUESTS' THEN", """ IF NEW.action='SET_REQUESTS' AND NEW.actor_state='NONE' THEN
    IF NOT public.circle_requests_voted(NEW) THEN RAISE EXCEPTION 'CIRCLE_REQUESTS_VOTE' USING ERRCODE='23514'; END IF;
    RETURN NULL;
 END IF;
 IF NEW.action='SET_REQUESTS' THEN"""),
    ],
}


def install(apps, editor):
    # A missing or ambiguous anchor stops the migration before any function is replaced.
    definitions = []
    with editor.connection.cursor() as cursor:
        for signature, replacements in EDITS.items():
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", ["public." + signature])
            definition = cursor.fetchone()[0]
            for anchor, replacement in replacements:
                count = definition.count(anchor)
                if count != 1:
                    raise RuntimeError(f"{signature} expected {anchor!r} once, found {count}.")
                definition = definition.replace(anchor, replacement)
            definitions.append(definition)
        cursor.execute("""SELECT conname,pg_get_expr(conbin,conrelid),
            ARRAY(SELECT attname::text FROM pg_attribute WHERE attrelid=g.conrelid AND attnum=ANY(g.conkey) ORDER BY attname)
            FROM pg_constraint g WHERE conrelid='public.core_cqact'::regclass AND contype='c'""")
        checks = cursor.fetchall()
    for columns, permitted in ((["operation"], "TRUE"),
                               (["board_uuid", "operation", "thread_uuid"], "board_uuid IS NULL AND thread_uuid IS NULL")):
        found = [(name, expression) for name, expression, keys in checks if keys == columns and "COURSE_VISIBILITY" in expression]
        if len(found) != 1:
            raise RuntimeError(f"core_cqact expected one guard for {columns}, found {len(found)}.")
        name, expression = editor.quote_name(found[0][0]), found[0][1]
        editor.execute(f"ALTER TABLE public.core_cqact DROP CONSTRAINT {name}, ADD CONSTRAINT {name} CHECK "
                       f"(CASE WHEN operation='CIRCLE_REQUESTS' THEN {permitted} ELSE ({expression}) END)", params=None)
    editor.execute(ORDINARY, params=None)
    editor.execute(FUNCTIONS, params=None)
    for definition in definitions:
        editor.execute(definition, params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0430_circle_requests")]
    operations = [migrations.RunPython(install)]
