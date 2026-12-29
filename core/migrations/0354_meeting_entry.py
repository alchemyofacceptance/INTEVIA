# The owner key and its initiation commit together.

import django.db.models.deletion
from django.db import migrations, models


BINDING = """
CREATE FUNCTION public.meeting_motion_lead(k bigint, p bigint, topic uuid, t timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE leader jsonb;
BEGIN
 SELECT public.meeting_leads(m.id,t) INTO leader FROM public.core_boardmeeting m
 JOIN public.core_event e ON e.id=m.event_id AND e.state='active'
 WHERE m.id=k AND public.meeting_phase(k,t)='OPEN'
 AND public.meeting_trustee(m.board_id,p,t)
 AND EXISTS(SELECT FROM public.meeting_here_at(k,t) h WHERE h.person=p);
 IF (leader->>'person')::bigint IS DISTINCT FROM p OR public.cq3_carried_conflict(topic,p,t)
 THEN PERFORM public.cq_refuse('CQ_MEETING_LEAD'); END IF;
 RETURN leader;
END $$;

CREATE FUNCTION public.meeting_motion() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE m public.core_boardmeeting; t timestamptz;
BEGIN
 IF TG_OP<>'INSERT' THEN PERFORM public.cq_refuse('CQ_MEETING_BOUND'); END IF;
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE id=NEW.meeting_id;
 PERFORM public.meeting_lock(m.board_id);
 PERFORM FROM public.core_boardmeeting WHERE id=m.id FOR UPDATE;
 PERFORM FROM public.core_event WHERE id=m.event_id FOR UPDATE;
 t:=public.intevia_clock_instant();
 NEW.recorded:=t;
 NEW.capacity:=public.meeting_motion_lead(m.id,NEW.leader_id,NEW.thread_uuid,t);
 IF NOT EXISTS(
   SELECT FROM public.discp_threads d
   JOIN public.core_discthread r USING(thread_uuid)
   JOIN public.core_discboard b ON b.board_uuid=d.board_uuid
   JOIN public.core_circle c ON c.id=m.board_id AND c.parent_organism_id=b.organism_id
   WHERE d.thread_uuid=NEW.thread_uuid AND b.circle_id=m.board_id
     AND public.cq3_board(b.organism_id,t,t)=m.board_id
     AND public.cq_board_vote(b.board_uuid,d.thread_uuid)
     AND d.topic_type='SUGGESTION' AND r.record_kind='ORDINARY' AND r.office_definition_uuid IS NULL)
 OR public.c500_governed_topic(NEW.thread_uuid) OR public.c500_pair_at(NEW.thread_uuid) IS NOT NULL
 OR EXISTS(SELECT FROM public.c500_independent_words WHERE child=NEW.thread_uuid)
 OR EXISTS(SELECT FROM public.core_boardvotesubject WHERE thread_uuid=NEW.thread_uuid)
 OR public.elect_attachment(NEW.thread_uuid) IS NOT NULL
 THEN PERFORM public.cq_refuse('CQ_MEETING_ORDINARY'); END IF;
 IF EXISTS(SELECT FROM public.core_cqact WHERE thread_uuid=NEW.thread_uuid AND operation='INITIATE')
 THEN PERFORM public.cq_refuse('CQ_EXISTS'); END IF;
 IF EXISTS(SELECT FROM public.core_meetingmotion x LEFT JOIN public.cq_phases h USING(thread_uuid)
   WHERE x.meeting_id=m.id AND coalesce(h.phase,'') NOT IN ('RESULT','CLOSED','WITHDRAWN'))
 THEN PERFORM public.cq_refuse('CQ_MEETING_BUSY'); END IF;
 RETURN NEW;
END $$;

-- No independent write of the owner key can leave an unstarted motion.
CREATE FUNCTION public.meeting_motion_start() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE org uuid; board uuid; occasion uuid; receipt uuid;
BEGIN
 SELECT lo.organism_id,b.board_uuid,m.meeting_uuid INTO STRICT org,board,occasion
 FROM public.core_boardmeeting m JOIN public.core_discboard b ON b.circle_id=m.board_id
 JOIN public.core_livingorganism lo ON lo.id=b.organism_id WHERE m.id=NEW.meeting_id;
 receipt:=public.cq_execute(org,board,NEW.thread_uuid,'INITIATE',NEW.request_uuid,
   jsonb_build_object('version',NEW.version_uuid,'meeting',occasion),
   NEW.leader_id,NEW.actor_epoch,public.intevia_clock_statement());
 IF receipt IS DISTINCT FROM NEW.request_uuid THEN PERFORM public.cq_refuse('CQ_DISABLED'); END IF;
 PERFORM public.meeting_activity(NEW.meeting_id,NEW.leader_id);
 RETURN NEW;
END $$;
CREATE TRIGGER meeting_motion BEFORE INSERT OR UPDATE OR DELETE ON public.core_meetingmotion
 FOR EACH ROW EXECUTE FUNCTION public.meeting_motion();
CREATE TRIGGER meeting_motion_start AFTER INSERT ON public.core_meetingmotion
 FOR EACH ROW EXECUTE FUNCTION public.meeting_motion_start();
"""


def bind(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        def amend(signature, changes):
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
            source, = cursor.fetchone()
            for before, after in changes:
                if source.count(before) != 1:
                    raise RuntimeError(f"539: unexpected definition of {signature}")
                source = source.replace(before, after)
            cursor.execute(source, params=None)

        # A bound Topic has no generic next step. The leader takes the motion
        # in their recorded capacity. The words remain the author's.
        source_gate = "IF p_op='INITIATE' AND v_first.author_id<>p_person THEN"
        amend("public.cq_source(bigint,uuid,uuid,text,bigint,timestamptz)", [
            (source_gate, """IF p_op='INITIATE' AND EXISTS(SELECT FROM public.core_meetingmotion WHERE thread_uuid=p_thread) THEN
   SELECT jsonb_build_object('kind','MEMBER','reference',p_person,'route','MEETING_LEADER',
       'meeting',m.meeting_uuid,'capacity',x.capacity) INTO v_office
     FROM public.core_meetingmotion x JOIN public.core_boardmeeting m ON m.id=x.meeting_id
     WHERE x.thread_uuid=p_thread AND x.leader_id=p_person AND m.board_id=v_board.circle_id
       AND public.meeting_motion_lead(m.id,p_person,p_thread,p_cut)=x.capacity;
   IF v_office IS NULL THEN PERFORM public.cq_refuse('CQ_MEETING_LEAD'); END IF;
   RETURN v_office;
 END IF;
 """ + source_gate),
        ])
        lock = "PERFORM public.s015_lock_organisms(ARRAY[v_owner]);"
        keys = "ARRAY['version','previous_thread','attachment','referral_result']"
        amend("public.cq_input()", [
            (lock, lock + """
 IF EXISTS(SELECT FROM public.core_meetingmotion WHERE thread_uuid=NEW.thread_uuid) THEN
   IF NEW.operation<>'INITIATE' OR NOT EXISTS(
     SELECT FROM public.core_meetingmotion x JOIN public.core_boardmeeting m ON m.id=x.meeting_id
     WHERE x.thread_uuid=NEW.thread_uuid AND x.request_uuid=NEW.act_uuid
       AND x.leader_id=NEW.actor_id AND x.actor_epoch=NEW.actor_epoch
       AND NEW.request=jsonb_build_object('version',x.version_uuid,'meeting',m.meeting_uuid))
   THEN PERFORM public.cq_refuse('CQ_MEETING_BOUND'); END IF;
 ELSIF NEW.request ? 'meeting' THEN PERFORM public.cq_refuse('CQ_MEETING_BOUND'); END IF;"""),
            (keys, keys[:-1] + ",'meeting']"),
        ])
        # The existing floor exempts nested automatic acts. Our nested
        # INITIATE is a human press and must pass the identical floor.
        floor = "IF pg_trigger_depth()=1 THEN PERFORM public.cq_refuse('CQ_BOARD_SMALLEST'); END IF;"
        amend("public.board_smallest_gate(public.core_cqact,timestamptz)", [
            (floor, """IF pg_trigger_depth()=1 OR (p_act.operation='INITIATE' AND p_act.request ? 'meeting')
 THEN PERFORM public.cq_refuse('CQ_BOARD_SMALLEST'); END IF;"""),
        ])
        gate = "IF public.cq_meeting_only(p_lo,p_board,p_thread) THEN"
        deadline = "public.cq_deadline(p_cut,(v_settings->>'preparation_days')::int)"
        start = "SELECT * INTO v_topic FROM public.discp_threads WHERE thread_uuid=p_thread;"
        amend("public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)", [
            (start, """IF EXISTS(SELECT FROM public.core_meetingmotion WHERE thread_uuid=p_thread)
    AND p_op<>'INITIATE' THEN PERFORM public.cq_refuse('CQ_MEETING_BOUND'); END IF;
 """ + start),
            (gate, """IF EXISTS(SELECT FROM public.core_meetingmotion x JOIN public.core_boardmeeting m ON m.id=x.meeting_id
         JOIN public.core_discboard b ON b.circle_id=m.board_id
         WHERE x.thread_uuid=p_thread AND x.leader_id=p_actor AND m.meeting_uuid::text=p_args->>'meeting'
           AND b.board_uuid=p_board AND b.organism_id=p_lo) THEN
       v_facts:=v_facts||jsonb_build_object('meeting',p_args->'meeting');
     ELS""" + gate),
            (deadline, "CASE WHEN v_facts ? 'meeting' THEN NULL ELSE " + deadline + " END"),
        ])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0353_meeting_departures'),
    ]

    operations = [
        migrations.CreateModel(
            name='MeetingMotion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('actor_epoch', models.BigIntegerField()),
                ('thread_uuid', models.UUIDField(unique=True)),
                ('version_uuid', models.UUIDField()),
                ('request_uuid', models.UUIDField(unique=True)),
                ('recorded', models.DateTimeField()),
                ('capacity', models.JSONField()),
                ('leader', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('meeting', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.boardmeeting')),
            ],
            options={
                'default_permissions': (),
            },
        ),
        migrations.RunSQL(BINDING),
        migrations.RunPython(bind),
    ]
