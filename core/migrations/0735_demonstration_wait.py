"""Two time comparisons only. Keep each native writer and all its other checks."""
from django.db import migrations


SQL = """
CREATE TABLE demo_wait (
 k uuid PRIMARY KEY, org bigint NOT NULL REFERENCES demo_room, principal bigint NOT NULL REFERENCES core_identity,
 thread uuid NOT NULL, head uuid NOT NULL UNIQUE, board uuid NOT NULL,
 nominations timestamptz, notice timestamptz, called timestamptz NOT NULL,
 at timestamptz NOT NULL, tx xid8 NOT NULL
);
CREATE TRIGGER s015_demo_wait_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON demo_wait
 FOR EACH STATEMENT EXECUTE FUNCTION demo_fixed();

CREATE FUNCTION demo_times(owner_id bigint, topic uuid, moment timestamptz)
RETURNS TABLE(head uuid, board uuid, called timestamptz, nominations timestamptz, notice timestamptz)
LANGUAGE sql STABLE AS $$
 SELECT h.act_uuid,h.board_uuid,i.effective_at,
        CASE WHEN h.deadline>moment THEN h.deadline END,
        CASE WHEN span.ends>moment THEN span.ends END
 FROM cq_phases h JOIN demo_room d ON d.org=h.organism_id AND d.closed IS NULL
 JOIN core_discboard b ON b.board_uuid=h.board_uuid AND b.organism_id=d.org
 JOIN core_circle c ON c.id=b.circle_id AND c.kind='GOVERNANCE' AND c.parent_organism_id=d.org
 JOIN cq_round_acts i ON i.thread_uuid=h.thread_uuid AND i.operation='INITIATE'
 CROSS JOIN LATERAL (SELECT elect_plan(d.org,b.board_uuid,i.request->'attachment',moment) AS rule) p
 CROSS JOIN LATERAL (SELECT i.effective_at+make_interval(days=>(p.rule->>'notice_days')::int) AS ends) span
 WHERE h.organism_id=owner_id AND h.thread_uuid=topic AND h.phase='PREPARATION'
 AND i.request#>>'{attachment,kind}'='ELECTION' AND p.rule->>'type'='OFFICE'
 AND NOT EXISTS(SELECT FROM meeting_current WHERE thread_uuid=topic)
 AND (h.deadline>moment OR span.ends>moment)
 AND jsonb_array_length(elect_slate(topic,p.rule,moment))>0
$$;

CREATE FUNCTION demo_wait_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_wait record;
BEGIN
 PERFORM FROM demo_room d JOIN core_identity i ON i.id=d.founder
   JOIN auth_user u ON u.id=i.credential_id
   WHERE d.org=NEW.org AND d.closed IS NULL AND d.founder=NEW.principal
   AND i.access_state='active' AND u.is_active FOR UPDATE OF d;
 IF NOT FOUND THEN PERFORM demo_reject('only the demonstration founder'); END IF;
 NEW.at:=intevia_clock_statement();
 SELECT * INTO current_wait FROM demo_times(NEW.org, NEW.thread, NEW.at);
 IF NOT FOUND OR (NEW.head,NEW.board,NEW.nominations,NEW.notice,NEW.called) IS DISTINCT FROM
 (current_wait.head,current_wait.board,current_wait.nominations,current_wait.notice,current_wait.called)
 THEN PERFORM demo_reject('different election wait'); END IF;
 NEW.tx:=pg_current_xact_id();
 RETURN NEW;
END $$;
CREATE TRIGGER demo_wait_check BEFORE INSERT ON demo_wait FOR EACH ROW EXECUTE FUNCTION demo_wait_check();
CREATE FUNCTION demo_wait_pair() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM core_cqact a WHERE a.act_uuid=NEW.k AND a.actor_id=NEW.principal
    AND a.execution_xid=NEW.tx AND a.operation='PREPARATION_DUE' AND a.organism_id=NEW.org
    AND a.thread_uuid=NEW.thread AND a.board_uuid=NEW.board)
 THEN PERFORM demo_reject('no matching end of wait'); END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER demo_wait_pair AFTER INSERT ON demo_wait DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION demo_wait_pair();
"""


def install(apps, schema_editor):
    with schema_editor.connection.cursor() as cur:
        for name, old, extra in (
            ("cq_phase_facts", "p_op='PREPARATION_DUE' AND p_cut<v_head.deadline",
             """ AND NOT EXISTS(SELECT FROM public.demo_wait w WHERE w.head=v_head.act_uuid AND w.org=p_lo
                AND w.thread=p_thread AND w.principal=p_actor AND w.board=p_board
                AND w.nominations=v_head.deadline AND w.tx=pg_current_xact_id())"""),
            ("cq_ballot_facts", "WHERE i.thread_uuid=p_thread AND i.operation='INITIATE')+make_interval(days=>(mandate->>'notice_days')::integer)",
             """ AND NOT EXISTS(SELECT FROM public.demo_wait w JOIN public.cq_round_acts i
                ON i.thread_uuid=w.thread AND i.operation='INITIATE' AND i.effective_at=w.called
                WHERE w.org=p_lo AND w.board=p_board AND w.thread=p_thread
                AND w.notice=w.called+make_interval(days=>(mandate->>'notice_days')::integer)
                AND p_op='RULE_OPEN' AND NOT EXISTS(SELECT FROM public.cq_round_acts prior
                   WHERE prior.thread_uuid=p_thread AND prior.operation IN ('OPEN_VOTE','PROCEED','REOPEN_VOTE')))"""),
        ):
            cur.execute("SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='public'::regnamespace AND proname=%s", [name])
            (source,), = cur.fetchall()
            if source.count(old) != 1:
                raise RuntimeError("Unexpected time guard in " + name)
            cur.execute(source.replace(old, old + extra))


class Migration(migrations.Migration):
    dependencies = [("core", "0734_demonstration_learning")]
    operations = [migrations.RunSQL(SQL), migrations.RunPython(install)]
