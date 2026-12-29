"""One frozen cut, with no result post while a casting decision is pending."""
from django.db import migrations


SQL = """
CREATE FUNCTION public.meeting_count(a public.core_cqact,t timestamptz) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE m public.core_boardmeeting; x public.core_meetingmotion; o public.core_cqact;
 cut timestamptz; deadline timestamptz; rules jsonb; total int; needed int; minimum_size int;
 eligible int; here_count int; yeses int; nos int; abstain int; answered int; leader jsonb;
 gaze jsonb; participation jsonb; result jsonb; tally jsonb; fail text; stop boolean:=false;
 called boolean:=a.request ? 'call'; why text; holder text; decider bigint; base jsonb; power text;
BEGIN
 SELECT * INTO STRICT x FROM public.core_meetingmotion WHERE thread_uuid=a.thread_uuid;
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE id=x.meeting_id FOR UPDATE;
 PERFORM FROM public.core_event WHERE id=m.event_id FOR UPDATE;
 SELECT i.* INTO o FROM public.cq_phases h JOIN public.core_cqact i USING(act_uuid)
 WHERE h.thread_uuid=x.thread_uuid AND h.phase='VOTING' AND h.board_uuid=a.board_uuid
   AND h.organism_id=a.organism_id AND h.act_uuid::text=a.request->>'ballot'
   AND i.facts->>'motion'=x.request_uuid::text AND i.facts->>'meeting'=m.meeting_uuid::text;
 IF o.act_uuid IS NULL THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
 deadline:=(o.facts->>'deadline')::timestamptz;
 cut:=least(deadline,t);
 rules:=o.facts->'rules';
 base:=jsonb_build_object('meeting',m.meeting_uuid,'motion',x.request_uuid,'ballot',o.act_uuid);
 IF called THEN
   IF a.request IS DISTINCT FROM base||'{"call":true}'::jsonb OR t>=deadline
      OR public.intevia_clock_instant()>=deadline THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
   leader:=public.meeting_motion_lead(m.id,a.actor_id,a.thread_uuid,t);
   IF EXISTS(SELECT FROM public.core_cqact WHERE thread_uuid=a.thread_uuid AND actor_id=a.actor_id AND operation='CONFLICT')
   THEN PERFORM public.cq_refuse('CQ_MEETING_LEAD'); END IF;
   why:='LEADER';
 ELSE
   IF NOT public.cq_can_settle(o.act_uuid,t) THEN PERFORM public.cq_refuse('CQ_NO_DUE'); END IF;
   IF a.request ? 'cause' THEN
     PERFORM public.cq_loss_source(a.organism_id,a.board_uuid,a.thread_uuid,a.actor_id,a.request);
   ELSIF a.request IS DISTINCT FROM jsonb_build_object('ballot',o.act_uuid)
     OR public.disc_member_state(a.organism_id,a.actor_id,t) IS DISTINCT FROM 'ACTIVE'
   THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
   why:=CASE WHEN t>=deadline THEN 'DEADLINE' ELSE 'ALL_ANSWERED' END;
 END IF;
 total:=public.cq_board_total(o.board_uuid,cut);
 minimum_size:=greatest(3,public.board_smallest(o.organism_id,cut));
 needed:=public.meeting_needed(rules,total);
 SELECT count(*),count(*) FILTER(WHERE h.person IS NOT NULL),
    count(*) FILTER(WHERE e.choice='QUALIFIED'),count(*) FILTER(WHERE e.choice='NOT_QUALIFIED'),
    count(*) FILTER(WHERE e.choice='ABSTAIN'),
    jsonb_agg(jsonb_build_object('identity',e.identity_uuid,'answer',e.choice) ORDER BY e.person)
       FILTER(WHERE e.choice IS NOT NULL),
    coalesce(jsonb_agg(jsonb_build_object('identity',e.identity_uuid,'status',
       CASE WHEN e.choice IS NULL THEN 'NO_ANSWER_BY_CLOSE' ELSE 'ANSWERED' END) ORDER BY e.person),'[]'::jsonb)
 INTO eligible,here_count,yeses,nos,abstain,gaze,participation
 FROM public.cq_ballot_entries(o.act_uuid,cut) e
 LEFT JOIN public.meeting_here_at(m.id,cut) h ON h.person=e.person;
 answered:=yeses+nos+abstain;
 IF called AND here_count<needed THEN PERFORM public.cq_refuse('CQ_ROOM_FEW'); END IF;
 IF called AND answered<needed THEN PERFORM public.cq_refuse('CQ_ROOM_ANSWERS'); END IF;
 tally:=public.cq_count_decision(rules,total,yeses,nos,abstain)||jsonb_build_object(
    'eligible',eligible,'board_total',total,'required',needed,'meeting_present',here_count,
    'meeting_minimum',minimum_size,'opening_total',o.facts#>'{plan,total}','opening_required',o.facts#>'{plan,needed}');
 IF total<minimum_size THEN
   tally:=tally||jsonb_build_object('board_seated',total,'board_smallest',minimum_size);
   fail:='NO_DECISION_BOARD_BELOW_SMALLEST';
 ELSIF here_count<needed THEN fail:='NO_DECISION_MEETING_PRESENCE';
 ELSIF answered<needed THEN fail:='NO_DECISION_MEETING_ANSWERS';
 ELSIF yeses=nos AND yeses>0 THEN
   holder:=rules#>>'{casting,holder}';
   power:=rules#>>'{casting,meaning}';
   decider:=(o.facts#>>'{plan,leader,person}')::bigint;
   IF holder IS NULL THEN fail:='NO_DECISION_MEETING_CASTING';
   ELSIF holder IN ('CHAIR','LEADER') THEN
     IF rules->>'threshold_base'<>'VOTES_CAST' OR rules->>'threshold'<>'MAJORITY' THEN
       IF public.cq_count_decision(rules,total,yeses+1,nos,abstain)->>'kind'='QUALIFIED'
       THEN fail:='NO_DECISION_MEETING_CASTING'; END IF;
     ELSIF (holder='LEADER' OR o.facts#>>'{plan,leader,capacity}'='CHAIR')
       AND public.meeting_leads(m.id,cut)=o.facts#>'{plan,leader}'
       AND EXISTS(SELECT FROM public.cq_ballot_entries(o.act_uuid,cut) e WHERE e.person=decider
         AND (power IS DISTINCT FROM 'ONLY_IF_NOT_ANSWERED' OR e.choice IS NULL))
     THEN stop:=true; END IF;
   END IF;
 END IF;
 IF fail IS NOT NULL THEN
   tally:=tally||jsonb_build_object('kind',fail,'cqt_applied',false,'qualification_denominator',NULL);
 END IF;
 IF NOT EXISTS(SELECT FROM public.cq_phases WHERE thread_uuid=x.thread_uuid AND act_uuid=o.act_uuid AND phase='VOTING')
 THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
 result:=base||jsonb_build_object('event_kind','DECISION','version',o.facts->'version',
   'wording_fingerprint',o.facts->'wording_fingerprint','attempt',1,'reporting_rule',o.facts->'reporting_rule',
   'opened_at',o.effective_at,'deadline',deadline,'closed_at',cut,'settled_at',t,'count_trigger',why,
   'count_leader',leader,'restart',false,'retry_requested',false,'participation_record',participation,
   'group_gaze',CASE WHEN o.facts#>>'{reporting_rule,value}'='NAMED' THEN coalesce(gaze,'[]'::jsonb) END);
 IF stop THEN
   RETURN result||jsonb_build_object('phase','AWAITING_CAST','frozen',tally-'kind','holder',decider,
      'capacity',o.facts#>'{plan,leader}','casting',rules->'casting');
 END IF;
 RETURN result||jsonb_build_object('phase','RESULT','count',tally,'post_number',public.cq_next_post(a.thread_uuid));
END $$;

ALTER FUNCTION public.meeting_step(public.core_cqact,timestamptz) RENAME TO meeting_ballot_step;
CREATE FUNCTION public.meeting_step(a public.core_cqact,t timestamptz) RETURNS jsonb LANGUAGE plpgsql AS $$
BEGIN
 IF a.operation='SETTLE' THEN RETURN public.meeting_count(a,t); END IF;
 RETURN public.meeting_ballot_step(a,t);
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

        # Only the input trigger can derive the pending operation.
        c.execute("""SELECT pg_get_expr(conbin,conrelid) FROM pg_constraint
                     WHERE conrelid='public.core_cqact'::regclass AND conname='core_cqact_operation_check'""")
        check, = c.fetchone()
        c.execute("ALTER TABLE public.core_cqact DROP CONSTRAINT core_cqact_operation_check")
        c.execute("ALTER TABLE public.core_cqact ADD CONSTRAINT core_cqact_operation_check "
                  "CHECK (operation='MEETING_TIE' OR (" + check + "))", params=None)
        lock = "PERFORM public.s015_lock_organisms(ARRAY[v_owner]);"
        amend("cq_input()", lock, lock + """
 IF NEW.operation='MEETING_TIE' THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;""")
        opened = "IF NEW.operation='OPEN_VOTE' THEN"
        amend("cq_input()", opened, """IF NEW.operation='SETTLE' THEN
     IF NEW.facts->>'phase'='AWAITING_CAST' THEN NEW.operation:='MEETING_TIE'; END IF;
     IF NEW.request ? 'call' THEN
       v_source:=jsonb_build_object('kind','MEMBER','reference',NEW.actor_id,'route','MEETING_COUNT',
         'leader',NEW.facts->'count_leader','meeting',NEW.facts->'meeting');
       PERFORM public.meeting_activity((SELECT meeting_id FROM public.core_meetingmotion WHERE thread_uuid=NEW.thread_uuid),NEW.actor_id);
     ELSE
       v_source:=jsonb_build_object('kind','RULE','reference','MEETING_COUNT','reason',NEW.facts->'count_trigger',
         'meeting',NEW.facts->'meeting');
     END IF;
   ELS""" + opened)
        amend("cq_can_settle(uuid,timestamptz)", "WHEN o.facts ? 'motion' THEN false",
              """WHEN o.facts ? 'motion' THEN EXISTS(SELECT FROM public.cq_phases h
                WHERE h.act_uuid=o.act_uuid AND h.phase='VOTING')
              AND (p_cut>=(o.facts->>'deadline')::timestamptz OR NOT EXISTS(
                  SELECT FROM public.cq_ballot_entries(o.act_uuid,p_cut) e WHERE e.choice IS NULL))""")
        start = "IF NEW.facts ? 'motion' THEN"
        amend("cq_vote_followup()", start, start + """
   IF NEW.operation IN ('ANSWER','CONFLICT') AND NEW.facts ? 'ballot'
     AND public.cq_can_settle((NEW.facts->>'ballot')::uuid,public.intevia_clock_statement()) THEN
     INSERT INTO public.core_cqact(act_uuid,organism_id,board_uuid,thread_uuid,operation,actor_id,actor_epoch,received_at,request)
     VALUES(gen_random_uuid(),NEW.organism_id,NEW.board_uuid,NEW.thread_uuid,'SETTLE',NEW.actor_id,NEW.actor_epoch,
       NEW.received_at,jsonb_build_object('ballot',NEW.facts->'ballot'));
   END IF;""")


class Migration(migrations.Migration):
    dependencies = [('core', '0356_meeting_open')]
    operations = [migrations.RunSQL(SQL), migrations.RunPython(install)]
