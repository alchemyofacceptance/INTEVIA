from django.db import migrations, models


SQL = """
-- Only the rule's expiry of unfinished meeting business releases a Topic.
-- Existing expiry receipts already carry the same proof.
CREATE VIEW public.meeting_returns AS
 SELECT x.id AS motion_id,x.thread_uuid,x.meeting_id,e.act_uuid AS receipt,e.ordinal,
        (e.facts->>'ended_at')::timestamptz AS ended_at
 FROM public.core_meetingmotion x
 JOIN public.core_boardmeeting m ON m.id=x.meeting_id
 JOIN public.core_cqact i ON i.act_uuid=x.request_uuid AND i.thread_uuid=x.thread_uuid AND i.operation='INITIATE'
 JOIN public.core_cqact e ON e.thread_uuid=x.thread_uuid AND e.ordinal>i.ordinal AND e.board_uuid=i.board_uuid
 WHERE e.operation='WITHDRAW' AND e.facts->>'phase'='WITHDRAWN' AND e.facts->>'reason'='MEETING_ENDED'
 AND e.facts->>'motion'=x.request_uuid::text AND e.facts->>'meeting'=m.meeting_uuid::text
 AND e.authority_source->>'reference'='MEETING_END' AND e.request->>'expired'='true';

CREATE VIEW public.meeting_current AS
 SELECT x.* FROM public.core_meetingmotion x
 WHERE NOT EXISTS(SELECT FROM public.meeting_returns r WHERE r.motion_id=x.id);

-- Read the current beginning and its Clarity answers. Conflicts, the
-- append-only chain, the original receipts and the ballot guards persist.
CREATE VIEW public.cq_round_acts AS
 SELECT a.* FROM public.core_cqact a
 WHERE a.operation NOT IN ('INITIATE','PREPARED','CONFIRM','QUESTION','WITHDRAW')
 OR NOT EXISTS(SELECT FROM public.meeting_returns r WHERE r.thread_uuid=a.thread_uuid AND r.ordinal>=a.ordinal);

CREATE VIEW public.cq_round_phases AS
 SELECT h.* FROM public.cq_phases h
 WHERE NOT EXISTS(SELECT FROM public.meeting_returns r WHERE r.receipt=h.act_uuid);

-- Exactly one first initiation, then at most one per distinct return.
-- The key is supplied by the input trigger, never by a client.
CREATE UNIQUE INDEX cq_once_per_return ON public.core_cqact(thread_uuid,(facts->>'returned_by'))
 WHERE operation='INITIATE' AND facts ? 'returned_by';
CREATE UNIQUE INDEX cq_first_initiation ON public.core_cqact(thread_uuid)
 WHERE operation='INITIATE' AND NOT (facts ? 'returned_by');
DROP INDEX public.cq_thread_once;
ALTER INDEX public.cq_first_initiation RENAME TO cq_thread_once;
"""


def install(apps, schema_editor):
    with schema_editor.connection.cursor() as c:
        def amend(name, *changes):
            c.execute("""SELECT pg_get_functiondef(oid) FROM pg_proc
                         WHERE pronamespace='public'::regnamespace AND proname=%s""", [name])
            [(body,)] = c.fetchall()
            for old, new in changes:
                if old not in body:
                    raise RuntimeError(f"561 unexpected definition of {name}")
                body = body.replace(old, new)
            c.execute(body, params=None)

        ownership = ("FROM public.core_meetingmotion", "FROM public.meeting_current")
        acts = ("FROM public.core_cqact", "FROM public.cq_round_acts")
        for name in ("meeting_ballot_step", "meeting_clarity_step", "meeting_count", "meeting_plan",
                     "meeting_step", "meeting_finish", "meeting_presence_guard"):
            amend(name, ownership)
        # A refusal raises. Evaluate it only after selecting the current
        # owner, regardless of the planner's order for join predicates.
        amend("cq_source", ownership, (
            "AND public.meeting_motion_lead(m.id,p_person,p_thread,p_cut)=x.capacity;\n   IF v_office IS NULL THEN",
            """;
   IF v_office IS NULL OR public.meeting_motion_lead(
      (SELECT meeting_id FROM public.meeting_current WHERE thread_uuid=p_thread),
      p_person,p_thread,p_cut) IS DISTINCT FROM v_office->'capacity' THEN"""))
        amend("meeting_motion", ownership, acts)
        amend("meeting_review", ownership, acts)
        amend("cq_phase_facts", ownership, acts)
        for name in ("cq_board_questions", "cq3_attachment_facts", "cq3_referral", "cq4_small_result",
                     "cq_ballot_facts", "cq3_accept_referral"):
            amend(name, acts)
        ordinal = "SELECT coalesce(max(a.ordinal),0)+1 INTO NEW.ordinal"
        amend("cq_input", ownership, (ordinal, """
 IF NEW.operation='WITHDRAW' AND NEW.facts->>'reason'='MEETING_ENDED' THEN
   NEW.facts:=NEW.facts||jsonb_build_object('returned_to_board',true);
 ELSIF NEW.operation='INITIATE' AND EXISTS(SELECT FROM public.meeting_returns WHERE thread_uuid=NEW.thread_uuid) THEN
   IF NEW.request ?| ARRAY['attachment','referral_result'] OR NEW.request->>'previous_thread' IS NOT NULL
      OR EXISTS(SELECT FROM public.core_cqact a WHERE a.thread_uuid=NEW.thread_uuid
                AND a.operation IN ('OPEN_VOTE','PROCEED','NO_BALLOT','SETTLE','CLOSE'))
   THEN PERFORM public.cq_refuse('CQ_EXISTS'); END IF;
   NEW.facts:=NEW.facts||jsonb_build_object('returned_by',(SELECT receipt FROM public.meeting_returns
       WHERE thread_uuid=NEW.thread_uuid ORDER BY ordinal DESC LIMIT 1));
 END IF;
 """ + ordinal))


class Migration(migrations.Migration):
    dependencies = [("core", "0366_edit_a_scheduled_class")]
    operations = [
        migrations.AlterField(model_name="meetingmotion", name="thread_uuid", field=models.UUIDField(db_index=True)),
        migrations.AddConstraint(model_name="meetingmotion", constraint=models.UniqueConstraint(
            fields=("meeting", "thread_uuid"), name="meeting_takes_topic_once")),
        migrations.RunSQL(SQL),
        migrations.RunPython(install),
    ]
