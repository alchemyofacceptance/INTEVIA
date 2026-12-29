from django.db import migrations


SQL = """
CREATE FUNCTION public.meeting_cast_terms(i public.core_cqact,t timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE f jsonb:=i.facts; p bigint:=(f->>'holder')::bigint; m public.core_boardmeeting;
 due timestamptz:=greatest((f->>'deadline')::timestamptz,(f->>'closed_at')::timestamptz+interval '24 hours');
 prior text; allowed text[]:=ARRAY['QUALIFIED','NOT_QUALIFIED']; reason text; proof jsonb;
BEGIN
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE meeting_uuid=(f->>'meeting')::uuid;
 SELECT facts#>'{plan,proof,casting}' INTO STRICT proof FROM public.core_cqact WHERE act_uuid=(f->>'ballot')::uuid;
 SELECT choice INTO prior FROM public.cq_ballot_entries((f->>'ballot')::uuid,(f->>'closed_at')::timestamptz)
 WHERE person=p;
 IF NOT FOUND OR public.meeting_trustee(m.board_id,p,least(t,due)) IS NOT TRUE
    OR public.meeting_leads(m.id,least(t,due)) IS DISTINCT FROM f->'capacity'
    OR NOT EXISTS(SELECT FROM public.cq_ballot_entries((f->>'ballot')::uuid,least(t,due)) WHERE person=p)
 THEN reason:='LOST_AUTHORITY';
 ELSIF t>=due THEN reason:='EXPIRED';
 ELSIF f#>>'{casting,meaning}'='ONE_VOTE_DECIDES' THEN
    IF prior=ANY(allowed) THEN allowed:=ARRAY[prior]; END IF;
 ELSIF prior IS NOT NULL AND (f#>>'{casting,meaning}'='ONLY_IF_NOT_ANSWERED'
       OR f#>>'{casting,second}' IS DISTINCT FROM 'true') THEN reason:='EARLIER_ANSWER';
 END IF;
 RETURN jsonb_build_object('holder',p,'due',due,'reason',reason,'tie',i.act_uuid,
     'choices',CASE WHEN reason IS NULL THEN allowed ELSE ARRAY[]::text[] END,
     'rule',proof->'rule','agreement',proof->'agreement','clauses',proof#>'{evidence,citations}');
END $$;

ALTER FUNCTION public.meeting_step(public.core_cqact,timestamptz) RENAME TO meeting_count_step;
CREATE FUNCTION public.meeting_step(a public.core_cqact,t timestamptz) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE x public.core_meetingmotion; m public.core_boardmeeting; i public.core_cqact;
 terms jsonb; base jsonb; answer text:=a.request->>'choice'; verdict text:='NOT_QUALIFIED_TIE';
BEGIN
 IF a.operation<>'SETTLE' OR NOT a.request ? 'tie' THEN RETURN public.meeting_count_step(a,t); END IF;
 SELECT * INTO STRICT x FROM public.core_meetingmotion WHERE thread_uuid=a.thread_uuid;
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE id=x.meeting_id FOR UPDATE;
 PERFORM FROM public.core_event WHERE id=m.event_id FOR UPDATE;
 SELECT b.* INTO i FROM public.cq_phases h JOIN public.core_cqact b USING(act_uuid)
 WHERE h.phase='AWAITING_CAST' AND h.thread_uuid=x.thread_uuid AND b.operation='MEETING_TIE'
   AND b.board_uuid=a.board_uuid AND b.organism_id=a.organism_id AND b.act_uuid::text=a.request->>'tie';
 IF NOT FOUND THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
 base:=jsonb_build_object('meeting',m.meeting_uuid,'motion',x.request_uuid,'tie',i.act_uuid,'ballot',i.facts->'ballot');
 terms:=public.meeting_cast_terms(i,public.intevia_clock_instant());
 IF terms->>'reason' IS NULL THEN
   IF a.actor_id IS DISTINCT FROM (terms->>'holder')::bigint OR (terms->'choices' ? answer) IS NOT TRUE
      OR a.request IS DISTINCT FROM base||jsonb_build_object('choice',answer)
   THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
   verdict:=CASE WHEN answer='QUALIFIED' THEN 'QUALIFIED' ELSE 'NOT_QUALIFIED_VOTE' END;
 ELSE
   IF a.request IS DISTINCT FROM base OR public.disc_member_state(a.organism_id,a.actor_id,t) IS DISTINCT FROM 'ACTIVE'
   THEN PERFORM public.cq_refuse('CQ_ROOM_BALLOT'); END IF;
 END IF;
 RETURN (i.facts-'frozen')||jsonb_build_object('phase','RESULT','settled_at',t,
   'count',(i.facts->'frozen')||jsonb_build_object('kind',verdict),'post_number',public.cq_next_post(a.thread_uuid),
   'casting_record',(terms-'choices')||jsonb_build_object('direction',answer,
     'at',CASE WHEN terms->>'reason'='EXPIRED' THEN (terms->>'due')::timestamptz ELSE t END));
END $$;
"""


def install(apps, schema_editor):
    with schema_editor.connection.cursor() as c:
        for sig, old, replacement in (
            ("cq_input()", "IF NEW.request ? 'call' THEN", """
     IF NEW.request ? 'tie' THEN
       IF NEW.request ? 'choice' THEN
         v_source:=jsonb_build_object('kind','MEMBER','reference',NEW.actor_id,'route','CASTING_VOTE',
                                      'meeting',NEW.facts->'meeting');
         PERFORM public.meeting_activity((SELECT meeting_id FROM public.core_meetingmotion WHERE thread_uuid=NEW.thread_uuid),NEW.actor_id);
       ELSE
         v_source:=jsonb_build_object('kind','RULE','reference','CASTING_VOTE','reason',NEW.facts#>'{casting_record,reason}');
       END IF;
     ELSIF NEW.request ? 'call' THEN"""),
            ("meeting_count(core_cqact,timestamptz)", "THEN stop:=true; END IF;", """
     THEN
       IF power IS NULL AND rules#>>'{casting,second}' IS DISTINCT FROM 'true'
          AND EXISTS(SELECT FROM public.cq_ballot_entries(o.act_uuid,cut) e WHERE e.person=decider AND e.choice IS NOT NULL)
       THEN fail:='NO_DECISION_MEETING_CASTING';
       ELSE stop:=true; END IF;
     END IF;"""),
        ):
            c.execute("SELECT pg_get_functiondef(%s::regprocedure)", ["public." + sig])
            sql, = c.fetchone()
            if sql.count(old) != 1:
                raise RuntimeError(sig)
            c.execute(sql.replace(old, replacement), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0359_application_emails")]
    operations = [migrations.RunSQL(SQL), migrations.RunPython(install)]
