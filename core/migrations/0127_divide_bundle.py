"""Record the two derivative starts and terminal division as a single transaction."""
from django.db import migrations


PHASE = """SELECT DISTINCT ON (a.thread_uuid) a.thread_uuid,a.organism_id,a.board_uuid,a.act_uuid,
       a.facts->>'phase' AS phase,(a.facts->>'deadline')::timestamptz AS deadline,a.ordinal,
       (a.facts->>'response_deadline')::timestamptz AS response_deadline
 FROM public.core_cqact a WHERE a.facts ? 'phase' ORDER BY a.thread_uuid,a.ordinal DESC"""

FORWARD = """
CREATE TABLE public.core_c500division (
 request_uuid uuid PRIMARY KEY,parent uuid NOT NULL UNIQUE REFERENCES public.core_c500bundle(thread_uuid),
 pair uuid NOT NULL,creator bigint NOT NULL REFERENCES public.core_identity,actor_epoch bigint NOT NULL,
 policy_child uuid NOT NULL UNIQUE REFERENCES public.core_discthread,payment_child uuid NOT NULL UNIQUE REFERENCES public.core_discthread,
 recorded_at timestamptz NOT NULL,CHECK(policy_child<>payment_child AND parent<>policy_child AND parent<>payment_child)
);
CREATE VIEW public.c500_divided_parts AS
 SELECT parent,request_uuid,pair,creator,policy_child AS child,'POLICY'::text AS purpose FROM public.core_c500division
 UNION ALL SELECT parent,request_uuid,pair,creator,payment_child,'PAYMENT' FROM public.core_c500division;

CREATE FUNCTION public.c500_split_ok(p_thread uuid,p_actor bigint,p_cut timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.core_c500bundle b JOIN public.core_heldpolicyproposal h ON h.request_uuid=b.policy_signature
  JOIN public.discp_threads t USING(thread_uuid) JOIN public.discp_posts first ON first.thread_uuid=t.thread_uuid AND first.post_number=1
  LEFT JOIN public.cq_phases phase ON phase.thread_uuid=t.thread_uuid
  WHERE t.thread_uuid=p_thread AND NOT t.closed AND NOT first.author_hidden AND NOT first.coordinator_hidden
   AND (phase.phase IS NULL OR phase.phase IN ('PREPARATION','CLARITY'))
   AND NOT EXISTS(SELECT FROM public.core_cqact a WHERE a.thread_uuid=p_thread AND a.operation IN ('OPEN_VOTE','PROCEED','REOPEN_VOTE'))
   AND NOT EXISTS(SELECT FROM public.core_c500division d WHERE d.parent=p_thread)
   AND NOT EXISTS(SELECT FROM public.core_discpostact act WHERE act.payload->>'thread'=p_thread::text
    AND act.recorded_at>=h.signed_at AND (act.operation='CLOSE' OR
       (act.operation='HIDE' AND act.payload->>'post'=first.post_uuid::text)))
   AND EXISTS(SELECT FROM jsonb_array_elements(public.cq_roster(h.board_uuid,p_thread,p_cut)) member
              WHERE member->>'person'=p_actor::text))
$$;

CREATE FUNCTION public.c500_divide_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source public.c500_version_words; valid_children integer;
BEGIN
 PERFORM public.s015_lock_organisms(ARRAY[o.organism_id]) FROM public.core_livingorganism o
  JOIN public.core_heldpolicyproposal h ON h.organism_id=o.id JOIN public.core_c500bundle b ON b.policy_signature=h.request_uuid
  WHERE b.thread_uuid=NEW.parent;
 SELECT * INTO STRICT source FROM public.c500_version_words WHERE thread_uuid=NEW.parent ORDER BY ordinal DESC LIMIT 1;
 NEW.recorded_at:=public.intevia_clock_statement();
 IF source.pair<>NEW.pair OR NOT public.c500_split_ok(NEW.parent,NEW.creator,NEW.recorded_at)
 THEN RAISE EXCEPTION 'C500_DIVISION' USING ERRCODE='23514'; END IF;
 SELECT count(*) INTO valid_children FROM
   (VALUES (NEW.policy_child,'The Policy change was brought here by division.'),
           (NEW.payment_child,'The payment was brought here by division.')) AS expected(child,note)
 JOIN public.core_discthread t ON t.thread_uuid=expected.child
 JOIN public.core_discthread parent ON parent.thread_uuid=NEW.parent AND parent.category_uuid=t.category_uuid
 JOIN public.core_discpostact act ON act.act_uuid=t.creation_act
 JOIN public.discp_posts opening ON opening.thread_uuid=t.thread_uuid AND opening.post_number=1
 JOIN public.core_discbody body ON body.version_uuid=opening.version_uuid
 WHERE t.topic_type='SUGGESTION' AND act.operation='START' AND act.actor_id=NEW.creator
   AND act.actor_epoch=NEW.actor_epoch AND act.board_uuid=source.board_uuid
   AND act.execution_xid=pg_current_xact_id() AND opening.version_number=1 AND body.markdown=expected.note
   AND NOT EXISTS(SELECT FROM public.c500_divided_parts d WHERE d.child=t.thread_uuid)
   AND NOT EXISTS(SELECT FROM public.core_cqact a WHERE a.thread_uuid=t.thread_uuid)
   AND NOT EXISTS(SELECT FROM public.core_c500bundle b WHERE b.thread_uuid=t.thread_uuid)
   AND NOT EXISTS(SELECT FROM public.core_policyproposalstart ps WHERE ps.thread_uuid=t.thread_uuid);
 IF valid_children<>2 THEN RAISE EXCEPTION 'C500_DIVISION' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_division BEFORE INSERT ON public.core_c500division FOR EACH ROW EXECUTE FUNCTION public.c500_divide_check();
CREATE TRIGGER c500_keep BEFORE UPDATE OR DELETE ON public.core_c500division FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER c500_keep_all BEFORE TRUNCATE ON public.core_c500division FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE FUNCTION public.c500_divided_formation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM public.c500_divided_parts d WHERE d.child=NEW.thread_uuid)
 THEN RAISE EXCEPTION 'C500_FORMATION' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_split_formation BEFORE INSERT ON public.core_c500bundle FOR EACH ROW EXECUTE FUNCTION public.c500_divided_formation();
CREATE FUNCTION public.c500_division_floor() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM public.core_c500division d WHERE d.parent=NEW.thread_uuid)
   OR EXISTS(SELECT FROM public.c500_divided_parts d WHERE d.child=NEW.thread_uuid)
 THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_division_floor BEFORE INSERT ON public.core_cqact FOR EACH ROW EXECUTE FUNCTION public.c500_division_floor();
CREATE FUNCTION public.c500_no_edition_after_split() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM public.core_c500division d WHERE d.parent=NEW.thread_uuid)
 THEN RAISE EXCEPTION 'C500_DIVISION' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_split_ended BEFORE INSERT ON public.core_c500edition FOR EACH ROW EXECUTE FUNCTION public.c500_no_edition_after_split();
CREATE OR REPLACE VIEW public.cq_phases AS SELECT p.thread_uuid,p.organism_id,p.board_uuid,p.act_uuid,
 CASE WHEN d.parent IS NULL THEN p.phase ELSE 'DIVIDED' END AS phase,
 CASE WHEN d.parent IS NULL THEN p.deadline END AS deadline,p.ordinal,
 CASE WHEN d.parent IS NULL THEN p.response_deadline END AS response_deadline
 FROM (""" + PHASE + """) p LEFT JOIN public.core_c500division d ON d.parent=p.thread_uuid;
"""
REVERSE = "CREATE OR REPLACE VIEW public.cq_phases AS "+PHASE+""";
DROP TRIGGER c500_split_formation ON public.core_c500bundle;
DROP FUNCTION public.c500_divided_formation();
DROP TRIGGER c500_split_ended ON public.core_c500edition;
DROP TRIGGER c500_division_floor ON public.core_cqact;
DROP FUNCTION public.c500_no_edition_after_split(),public.c500_division_floor();
DROP VIEW public.c500_divided_parts;
DROP TABLE public.core_c500division;
DROP FUNCTION public.c500_divide_check(),public.c500_split_ok(uuid,bigint,timestamptz);
"""


class Migration(migrations.Migration):
    dependencies=[("core","0126_pair_clarity")]
    operations=[migrations.RunSQL(FORWARD,REVERSE)]
