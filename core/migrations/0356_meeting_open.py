"""One checked opening and a fixed list of eligible trustees."""
from django.db import migrations


SQL = """
CREATE FUNCTION public.meeting_needed(r jsonb,n int) RETURNS int LANGUAGE sql IMMUTABLE AS $$
 SELECT greatest(1,CASE WHEN r->>'third'='true' THEN ceil(n::numeric/3)::int
    ELSE (public.cq_count_decision(r,n,0,0,0)->>'required')::int END)
$$;

CREATE FUNCTION public.meeting_plan(topic uuid,t timestamptz) RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE x public.core_meetingmotion; m public.core_boardmeeting; i public.core_cqact; r jsonb;
 proof jsonb; terms jsonb; q jsonb; rules jsonb; total int; need int; seats int; v public.discp_posts;
BEGIN
 SELECT * INTO STRICT x FROM public.core_meetingmotion WHERE thread_uuid=topic;
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE id=x.meeting_id;
 SELECT * INTO STRICT i FROM public.core_cqact WHERE act_uuid=x.request_uuid;
 SELECT * INTO STRICT v FROM public.discp_posts WHERE thread_uuid=topic AND post_number=1;
 r:=public.meeting_review(topic,t);
 IF public.meeting_phase(m.id,t)<>'OPEN' OR NOT EXISTS(SELECT FROM public.core_event WHERE id=m.event_id AND state='active')
   OR r#>>'{leader,person}' IS NULL OR r->'conflicts' @> jsonb_build_array(r#>'{leader,person}')
 THEN PERFORM public.cq_refuse('CQ_MEETING_LEAD'); END IF;
 IF v.author_hidden OR v.coordinator_hidden OR NOT EXISTS(SELECT FROM public.discp_threads d
    JOIN public.disc_categories c USING(category_uuid) WHERE d.thread_uuid=topic AND NOT d.closed
    AND NOT c.retired AND c.access_level<>'COORDINATORS')
 THEN PERFORM public.cq_refuse('CQ_FULL_AUDIENCE'); END IF;
 SELECT jsonb_object_agg(b.line,jsonb_build_object('rule',b.id,'agreement',a.id,'evidence',b.evidence)),
        jsonb_object_agg(b.line,b.evidence->'value') INTO proof,terms
 FROM public.core_meetingrule b JOIN public.core_meetingagreement a ON a.rule_id=b.id
 WHERE b.board_id=m.board_id AND a.recorded<=m.starts_at AND a.recorded<=t
   AND NOT EXISTS(SELECT FROM public.core_meetingrule n WHERE n.previous_id=b.id)
   AND (b.evidence->>'unclear'='false' OR b.line='casting')
   AND b.evidence->'source' IS NOT DISTINCT FROM (SELECT z.evidence->'source' FROM public.core_meetingrule z
     WHERE z.board_id=m.board_id AND z.line='lead' ORDER BY z.id DESC LIMIT 1);
 IF proof IS NULL OR NOT proof ?& ARRAY['lead','quorum','majority','casting','format','duration','abstention','notice']
   OR terms#>>'{duration,hours}' IS DISTINCT FROM '12'
   OR (public.cq_settings_at(i.organism_id,t)->>'enabled') IS DISTINCT FROM 'true'
   OR r#>>'{settings,clarity_gate}' IS DISTINCT FROM 'true'
   OR EXISTS(SELECT FROM jsonb_array_elements(r#>'{settings,applied_provisions}') law
       JOIN public.core_livingorganism lo ON lo.id=i.organism_id WHERE NOT public.cq_law_current(lo.organism_id,law,t))
 THEN PERFORM public.cq_refuse('CQ_ROOM_TERMS'); END IF;
 total:=(r->>'total')::int;
 seats:=greatest(3,public.board_smallest(i.organism_id,t));
 IF total<seats THEN PERFORM public.cq_refuse('CQ_BOARD_SMALLEST'); END IF;
 q:=terms->'quorum';
 rules:='{"waive_minimum":true,"total":"SEATED_AT_CLOSE"}'::jsonb||q||coalesce(q->'share','{}'::jsonb)
    ||(terms->'majority')||jsonb_build_object('abstention',terms->'abstention','casting',terms->'casting');
 need:=public.meeting_needed(rules,total);
 RETURN (r-ARRAY['confirmed','questions','ready'])||jsonb_build_object('motion',x.request_uuid,
   'meeting',m.meeting_uuid,'wording_fingerprint',v.body_fingerprint,'proof',proof,
   'rules',rules,'minimum',seats,'needed',need,'ends',m.starts_at+interval '12 hours',
   'settings_id',(SELECT act_uuid FROM public.core_cqact WHERE organism_id=i.organism_id AND operation='SETTINGS'
      ORDER BY ordinal DESC LIMIT 1),'reporting',public.cq4_board_reporting(i.organism_id,i.board_uuid,topic,t));
END $$;

-- A confirmation requests a fresh check. It does not claim an opening.
DROP TRIGGER cq_br2_confirm ON public.core_cqact;
CREATE TRIGGER cq_br2_confirm AFTER INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation='CONFIRM' AND (NEW.facts->>'rule_open'='true' OR NEW.facts ? 'round'))
 EXECUTE FUNCTION public.cq_vote_followup();

ALTER FUNCTION public.meeting_step(public.core_cqact,timestamptz) RENAME TO meeting_clarity_step;

CREATE FUNCTION public.meeting_step(a public.core_cqact,t timestamptz) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE x public.core_meetingmotion; m public.core_boardmeeting; h public.core_cqact; r jsonb;
 plan jsonb; base jsonb; who bigint; expected jsonb; prior jsonb;
BEGIN
 SELECT * INTO STRICT x FROM public.core_meetingmotion WHERE thread_uuid=a.thread_uuid;
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE id=x.meeting_id FOR UPDATE;
 PERFORM FROM public.core_event WHERE id=m.event_id FOR UPDATE;
 SELECT i.* INTO STRICT h FROM public.cq_phases p JOIN public.core_cqact i USING(act_uuid) WHERE p.thread_uuid=a.thread_uuid;
 IF public.meeting_phase(m.id,public.intevia_clock_instant())='CLOSED'
   AND a.operation<>'WITHDRAW' THEN PERFORM public.cq_refuse('CQ_ROOM'); END IF;
 IF (h.organism_id,h.board_uuid) IS DISTINCT FROM (a.organism_id,a.board_uuid)
 THEN PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
 base:=jsonb_build_object('motion',x.request_uuid,'meeting',m.meeting_uuid);
 prior:=h.facts->'plan';
 IF a.operation='PREPARED' AND a.request ? 'plan' THEN
   plan:=public.meeting_plan(a.thread_uuid,t);
   IF a.request IS DISTINCT FROM base||jsonb_build_object('plan',plan,'previous',h.act_uuid)
      OR h.facts->>'phase' NOT IN ('PREPARATION','CLARITY')
   THEN PERFORM public.cq_refuse('CQ_ROOM_CHANGED'); END IF;
   PERFORM public.meeting_motion_lead(m.id,a.actor_id,a.thread_uuid,t);
   IF jsonb_array_length(plan->'eligible')<(plan->>'needed')::int THEN PERFORM public.cq_refuse('CQ_ROOM_FEW'); END IF;
   RETURN base||jsonb_build_object('phase','CLARITY','plan',plan,'prepared',true,'clarity_gate',true,
     'version',plan->'version','wording_fingerprint',plan->'wording_fingerprint');
 ELSIF a.operation='OPEN_VOTE' THEN
   plan:=public.meeting_plan(a.thread_uuid,t);
   who:=(plan#>>'{leader,person}')::bigint;
   IF prior IS DISTINCT FROM plan OR h.facts->>'phase'<>'CLARITY'
     OR a.request IS DISTINCT FROM base||jsonb_build_object('round',h.act_uuid)
     OR h.actor_id<>who OR (a.actor_id<>who AND NOT EXISTS(SELECT FROM public.core_cqact c
       WHERE c.thread_uuid=a.thread_uuid AND c.operation='CONFIRM' AND c.actor_id=a.actor_id
       AND c.ordinal>h.ordinal AND c.execution_xid=pg_current_xact_id()))
   THEN PERFORM public.cq_refuse('CQ_ROOM_CHANGED'); END IF;
   r:=public.meeting_review(a.thread_uuid,t);
   IF r->>'ready' IS DISTINCT FROM 'true' OR jsonb_array_length(r->'eligible')<(plan->>'needed')::int
      OR public.cq_open_roster(r||'{"clarity_gate":true}'::jsonb,a.board_uuid,a.thread_uuid,t)<>r->'eligible'
   THEN PERFORM public.cq_refuse('CQ_ROOM_WAIT'); END IF;
   RETURN base||jsonb_build_object('phase','VOTING','plan',plan,'event_kind','DECISION','ballot',a.act_uuid,
     'attempt',1,'rules',plan->'rules','reporting_rule',plan->'reporting','pre_vote_act',h.act_uuid,
     'version',plan->'version','wording_fingerprint',plan->'wording_fingerprint','clarity',h.act_uuid,
     'clarity_gate',true,'roster',r->'eligible','deadline',plan->'ends');
 ELSIF h.facts->>'phase'='VOTING' THEN
   IF a.operation NOT IN ('ANSWER','CONFLICT') OR t>=(h.facts->>'deadline')::timestamptz
      OR public.meeting_phase(m.id,t)<>'OPEN' OR NOT EXISTS(SELECT FROM public.meeting_here_at(m.id,t) WHERE person=a.actor_id)
   THEN PERFORM public.cq_refuse('CQ_ROOM'); END IF;
   expected:=base||jsonb_build_object('ballot',h.act_uuid);
   IF a.operation='CONFLICT' THEN
     IF a.request IS DISTINCT FROM expected||jsonb_build_object('basis',a.request->'basis')
       OR jsonb_typeof(a.request->'basis') IS DISTINCT FROM 'string' OR btrim(a.request->>'basis')=''
     THEN PERFORM public.cq_refuse('CQ_CONFLICT_BASIS'); END IF;
     PERFORM public.cq_answer_eligible(a.board_uuid,a.thread_uuid,h.act_uuid::text,a.actor_id,t);
     RETURN expected||jsonb_build_object('basis',a.request->'basis');
   END IF;
   IF a.request IS DISTINCT FROM expected||jsonb_build_object('choice',a.request->'choice')
   THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
   RETURN base||public.cq_ballot_facts(a.organism_id,a.board_uuid,a.thread_uuid,'ANSWER',a.act_uuid,
            a.request,a.actor_id,t)||jsonb_build_object('commitment_nonce',gen_random_uuid());
 ELSIF prior IS NOT NULL AND a.operation IN ('QUESTION','CONFIRM','CONFLICT') THEN
   IF a.request->>'round' IS DISTINCT FROM h.act_uuid::text THEN PERFORM public.cq_refuse('CQ_ROOM_CHANGED'); END IF;
   IF a.operation<>'CONFLICT' AND prior IS DISTINCT FROM public.meeting_plan(a.thread_uuid,t)
   THEN PERFORM public.cq_refuse('CQ_ROOM_CHANGED'); END IF;
   RETURN public.meeting_clarity_step(
     jsonb_populate_record(a,jsonb_build_object('request',a.request-'round')),t)||jsonb_build_object('round',h.act_uuid);
 END IF;
 RETURN public.meeting_clarity_step(a,t);
END $$;
"""


def install(apps, schema_editor):
    with schema_editor.connection.cursor() as c:
        def amend(sig, before, after):
            c.execute("SELECT pg_get_functiondef(%s::regprocedure)", ["public." + sig])
            s, = c.fetchone()
            if s.count(before) != 1:
                raise RuntimeError(sig)
            c.execute(s.replace(before, after), params=None)

        source = "IF NEW.request ? 'expired' THEN"
        amend("cq_input()", source, """IF NEW.operation='OPEN_VOTE' THEN
     v_source:=jsonb_build_object('kind','RULE','reference','MEETING_CLARITY',
        'round',NEW.request->'round','meeting',NEW.request->'meeting');
   ELS""" + source)
        member = "AND a.facts->'member'=e"
        amend("meeting_review(uuid,timestamptz)", member, member + """
   AND a.ordinal>(SELECT coalesce(max(z.ordinal),0) FROM public.core_cqact z
       WHERE z.thread_uuid=topic AND z.operation='PREPARED')""")
        start = "IF NEW.operation IN ('PREPARED','PREPARATION_DUE','RESPONSE_DUE','CONFIRM')"
        amend("cq_vote_followup()", start, """IF NEW.facts ? 'motion' THEN
   IF NEW.operation='CONFIRM' AND NEW.facts ? 'round'
      AND (public.meeting_review(NEW.thread_uuid,public.intevia_clock_statement())->>'ready')::boolean THEN
     INSERT INTO public.core_cqact(act_uuid,organism_id,board_uuid,thread_uuid,operation,actor_id,actor_epoch,received_at,request)
     VALUES(gen_random_uuid(),NEW.organism_id,NEW.board_uuid,NEW.thread_uuid,'OPEN_VOTE',NEW.actor_id,
       NEW.actor_epoch,NEW.received_at,NEW.request-'version');
   END IF;
   RETURN NULL;
 END IF;
 """ + start)
        amend("cq_can_settle(uuid,timestamptz)", "SELECT CASE",
              "SELECT CASE WHEN o.facts ? 'motion' THEN false")
        close = "IF TG_TABLE_NAME='core_boardmeetingclose' THEN"
        amend("meeting_presence_guard()", close, close + """
   IF NEW.closed_by_id IS NOT NULL AND EXISTS(SELECT FROM public.core_meetingmotion x
     JOIN public.cq_phases h USING(thread_uuid) WHERE x.meeting_id=m.id AND h.phase='VOTING')
   THEN PERFORM public.cq_refuse('CQ_ROOM_LIVE'); END IF;""")


class Migration(migrations.Migration):
    dependencies = [('core', '0355_meeting_clarity')]
    operations = [migrations.RunSQL(SQL), migrations.RunPython(install)]
