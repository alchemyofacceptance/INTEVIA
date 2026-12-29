"""Meeting answers share the immutable CQ ledger and its event writer."""
from django.db import migrations


SQL = """
CREATE FUNCTION public.meeting_review(topic uuid,t timestamptz) RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE x public.core_meetingmotion; i public.core_cqact; room jsonb; pool jsonb; yeses jsonb;
 asks jsonb; v uuid; need int; total int; cfg jsonb; conflicts jsonb;
BEGIN
 SELECT * INTO STRICT x FROM public.core_meetingmotion WHERE thread_uuid=topic;
 SELECT * INTO STRICT i FROM public.core_cqact WHERE act_uuid=x.request_uuid;
 SELECT version_uuid INTO STRICT v FROM public.discp_posts WHERE thread_uuid=topic AND post_number=1;
 room:=public.meeting_roster(x.meeting_id,t);
 cfg:=public.cq_scoped_settings(i.facts->'baseline',(SELECT organism_id FROM public.core_livingorganism
   WHERE id=i.organism_id),i.board_uuid,topic,'CLARITY',t);
 total:=public.cq_board_total(i.board_uuid,t);
 need:=coalesce(ceil(total::numeric*(cfg->>'cdpt_percent')::int/100)::int,total/2+1);
 SELECT coalesce(jsonb_agg(e ORDER BY (e->>'person')::bigint),'[]') INTO pool
 FROM jsonb_array_elements(public.cq_roster(i.board_uuid,topic,t)) e
 WHERE room->'present' @> jsonb_build_array(e->'person');
 SELECT coalesce(jsonb_agg(e ORDER BY (e->>'person')::bigint),'[]') INTO yeses
 FROM jsonb_array_elements(pool) e WHERE (SELECT a.operation FROM public.core_cqact a
   WHERE a.thread_uuid=topic AND a.operation IN ('CONFIRM','QUESTION') AND a.facts->'member'=e
   AND a.facts->>'version'=v::text AND a.recorded_at<=t ORDER BY ordinal DESC LIMIT 1)='CONFIRM';
 asks:=public.cq_board_questions(i.board_uuid,topic,v,t,t);
 SELECT coalesce(jsonb_agg(actor_id ORDER BY actor_id),'[]') INTO conflicts FROM public.core_cqact
 WHERE thread_uuid=topic AND operation='CONFLICT' AND recorded_at<=t;
 RETURN room||jsonb_build_object('version',v,'eligible',pool,'confirmed',yeses,'questions',asks,
  'conflicts',conflicts,'required',need,'total',total,'settings',cfg,
  'ready',pool=yeses AND jsonb_array_length(yeses)>=need AND asks='[]'::jsonb
   AND public.cq_enough(i.board_uuid,topic,jsonb_array_length(pool),t)
   AND cfg->>'clarity_gate'='true' AND cfg->>'clarity_stage'='true');
END $$;

CREATE FUNCTION public.meeting_step(a public.core_cqact,t timestamptz) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE x public.core_meetingmotion; m public.core_boardmeeting; h public.cq_phases; r jsonb; who jsonb;
 first_post public.discp_posts; args jsonb; facts jsonb; ended boolean;
BEGIN
 SELECT * INTO STRICT x FROM public.core_meetingmotion WHERE thread_uuid=a.thread_uuid;
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE id=x.meeting_id FOR UPDATE;
 PERFORM FROM public.core_event WHERE id=m.event_id FOR UPDATE;
 SELECT * INTO STRICT h FROM public.cq_phases WHERE thread_uuid=a.thread_uuid;
 IF (h.organism_id,h.board_uuid) IS DISTINCT FROM (a.organism_id,a.board_uuid)
   OR NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
     WHERE i.id=a.actor_id AND i.access_state='active' AND u.is_active)
 THEN PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
 args:=jsonb_build_object('motion',x.request_uuid,'meeting',m.meeting_uuid);
 SELECT * INTO STRICT first_post FROM public.discp_posts WHERE thread_uuid=a.thread_uuid AND post_number=1;
 facts:=args||jsonb_build_object('version',first_post.version_uuid,'wording_fingerprint',first_post.body_fingerprint);
 ended:=public.meeting_phase(m.id,t)='CLOSED' OR EXISTS(SELECT FROM public.core_boardmeetingclose WHERE meeting_id=m.id);
 IF h.phase NOT IN ('PREPARATION','CLARITY') THEN PERFORM public.cq_refuse('CQ_MEETING_BOUND'); END IF;
 IF ended AND a.operation='WITHDRAW' AND a.request=args||'{"expired":true}'::jsonb THEN
   RETURN facts||jsonb_build_object('phase','WITHDRAWN','reason','MEETING_ENDED',
     'ended_at',least(m.starts_at+interval '12 hours',(SELECT closed_at FROM public.core_boardmeetingclose WHERE meeting_id=m.id)));
 END IF;
 IF ended OR public.meeting_phase(m.id,t)<>'OPEN' OR NOT EXISTS(SELECT FROM public.core_event WHERE id=m.event_id AND state='active')
  OR NOT EXISTS(SELECT FROM public.meeting_here_at(m.id,t) WHERE person=a.actor_id)
 THEN PERFORM public.cq_refuse('CQ_ROOM'); END IF;
 args:=args||jsonb_build_object('version',first_post.version_uuid);
 IF a.operation='CONFLICT' THEN
   IF jsonb_typeof(a.request->'basis') IS DISTINCT FROM 'string' OR btrim(a.request->>'basis')=''
   THEN PERFORM public.cq_refuse('CQ_CONFLICT_BASIS'); END IF;
   args:=args||jsonb_build_object('basis',a.request->'basis');
   facts:=facts||jsonb_build_object('basis',a.request->'basis');
 END IF;
 IF args IS DISTINCT FROM a.request THEN PERFORM public.cq_refuse('CQ_MEETING_WORDS'); END IF;
 IF a.operation IN ('PREPARED','WITHDRAW') THEN
   facts:=facts||jsonb_build_object('leader',public.meeting_motion_lead(m.id,a.actor_id,a.thread_uuid,t));
   IF a.operation='WITHDRAW' THEN RETURN facts||jsonb_build_object('phase','WITHDRAWN','reason','LEADER'); END IF;
 END IF;
 IF first_post.author_hidden OR first_post.coordinator_hidden OR NOT EXISTS(
   SELECT FROM public.discp_threads d JOIN public.disc_categories c USING(category_uuid)
   WHERE d.thread_uuid=a.thread_uuid AND NOT d.closed AND NOT c.retired AND c.access_level<>'COORDINATORS'
    AND public.disc_audience(a.organism_id,m.board_id,a.actor_id,c.access_level,t))
 THEN PERFORM public.cq_refuse('CQ_FULL_AUDIENCE'); END IF;
 r:=public.meeting_review(a.thread_uuid,t);
 IF r#>>'{settings,clarity_stage}' IS DISTINCT FROM 'true' OR r#>>'{settings,clarity_gate}' IS DISTINCT FROM 'true'
 THEN PERFORM public.cq_refuse('CQ_ROOM_RULE'); END IF;
 IF a.operation='PREPARED' AND h.phase='PREPARATION' THEN
   RETURN facts||jsonb_build_object('phase','CLARITY','prepared',true,'clarity_gate',true);
 END IF;
 IF h.phase<>'CLARITY' OR a.operation NOT IN ('CONFIRM','QUESTION','CONFLICT')
 THEN PERFORM public.cq_refuse('CQ_MEETING_BOUND'); END IF;
 SELECT e INTO who FROM jsonb_array_elements(r->'eligible') e WHERE e->>'person'=a.actor_id::text;
 IF who IS NULL THEN PERFORM public.cq_refuse('CQ_CONFIRM_ELIGIBLE'); END IF;
 RETURN facts||jsonb_build_object('member',who);
END $$;

CREATE FUNCTION public.meeting_finish(k bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE item record; p bigint;
BEGIN
 FOR item IN SELECT x.*,m.meeting_uuid,h.board_uuid,h.organism_id FROM public.core_meetingmotion x
   JOIN public.core_boardmeeting m ON m.id=x.meeting_id JOIN public.cq_phases h USING(thread_uuid)
   WHERE m.id=k AND h.phase IN ('PREPARATION','CLARITY') LOOP
   SELECT j.identity_id INTO STRICT p FROM public.core_organismmembership j
     JOIN public.core_identity i ON i.id=j.identity_id JOIN public.auth_user u ON u.id=i.credential_id
     WHERE j.living_organism_id=item.organism_id AND i.access_state='active' AND u.is_active
       AND public.disc_member_state(item.organism_id,i.id,public.intevia_clock_instant())='ACTIVE'
     ORDER BY (j.identity_id=item.leader_id) DESC,j.id LIMIT 1;
   INSERT INTO public.core_cqact(act_uuid,organism_id,board_uuid,thread_uuid,operation,actor_id,actor_epoch,received_at,request)
   SELECT gen_random_uuid(),item.organism_id,item.board_uuid,item.thread_uuid,'WITHDRAW',p,access_epoch,
    public.intevia_clock_statement(),jsonb_build_object('motion',item.request_uuid,'meeting',item.meeting_uuid,'expired',true)
   FROM public.core_identity WHERE id=p;
 END LOOP;
END $$;
"""


def install(apps, schema_editor):
    with schema_editor.connection.cursor() as c:
        def amend(name, *changes):
            c.execute("SELECT pg_get_functiondef(%s::regprocedure)", ["public." + name + "()"])
            sql, = c.fetchone()
            for old, new in changes:
                if sql.count(old) != 1:
                    raise RuntimeError(name)
                sql = sql.replace(old, new)
            c.execute(sql, params=None)

        # Bound commands share the epoch, event, ordinal and fingerprint checks.
        start = "IF NEW.operation='REFUSE_VOTING_OFF' THEN"
        end = "SELECT coalesce(max(a.ordinal),0)+1 INTO NEW.ordinal"
        amend("cq_input",
              ("IF NEW.operation<>'INITIATE' OR NOT EXISTS(", "IF NEW.operation='INITIATE' AND NOT EXISTS("),
              (start, """IF NEW.operation<>'INITIATE' AND EXISTS(SELECT FROM public.core_meetingmotion WHERE thread_uuid=NEW.thread_uuid) THEN
   NEW.facts:=public.meeting_step(NEW,v_stamp);
   IF NEW.request ? 'expired' THEN
     v_source:=jsonb_build_object('kind','RULE','reference','MEETING_END','meeting',NEW.request->'meeting');
   ELSE
     v_source:=jsonb_build_object('kind','MEMBER','reference',NEW.actor_id,'route','MEETING','meeting',NEW.request->'meeting');
     PERFORM public.meeting_activity((SELECT meeting_id FROM public.core_meetingmotion WHERE thread_uuid=NEW.thread_uuid),NEW.actor_id);
   END IF;
 ELSE
 """ + start),
              (end, "END IF;\n " + end))
        check = "IF v_act.operation IN ('CONFIRM','CONFLICT') AND"
        amend("cq_complete", (check, """IF v_act.operation<>'INITIATE' AND v_act.facts ? 'motion'
 AND EXISTS(SELECT FROM public.core_meetingmotion WHERE thread_uuid=v_act.thread_uuid
 AND request_uuid::text=v_act.facts->>'motion') THEN RETURN NULL; END IF;
 """ + check))
        close = "ELSIF TG_TABLE_NAME='core_boardmeetingclose' THEN"
        amend("departure_effect", (close, close + "\n   PERFORM public.meeting_finish(NEW.meeting_id);"))


class Migration(migrations.Migration):
    dependencies = [('core', '0354_meeting_entry')]
    operations = [migrations.RunSQL(SQL), migrations.RunPython(install)]
