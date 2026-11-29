"""Bind a held revision to its human START and retain its first pre-ballot ending."""
from django.db import migrations


FORWARD = """
CREATE TABLE public.core_policyproposalstart (
    proposal_id uuid PRIMARY KEY REFERENCES public.core_heldpolicyproposal,
    thread_uuid uuid NOT NULL UNIQUE REFERENCES public.core_discthread,
    alternative_to uuid REFERENCES public.core_policyproposalstart(thread_uuid)
);
CREATE TABLE public.core_policyproposalend (
    thread_uuid uuid PRIMARY KEY REFERENCES public.core_policyproposalstart(thread_uuid),
    request_uuid uuid NOT NULL UNIQUE,
    reason text NOT NULL CHECK(reason IN ('WITHDRAW','HIDE','CLOSE')),
    actor_id bigint NOT NULL REFERENCES public.core_identity,
    actor_epoch bigint NOT NULL, ended_at timestamptz NOT NULL
);
CREATE FUNCTION public.c500_start_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM public.core_heldpolicyproposal h
        JOIN public.core_discthread t ON t.thread_uuid=NEW.thread_uuid
        JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
        JOIN public.disc_categories c ON c.category_uuid=t.category_uuid
        WHERE h.request_uuid=NEW.proposal_id AND t.topic_type='SUGGESTION'
          AND a.operation='START' AND a.board_uuid=h.board_uuid AND c.functional_code='DISCUSSION'
          AND h.origin_kind IN ('POLICY','RESULT') AND a.actor_id=h.author_id
          AND a.actor_epoch=h.author_epoch AND a.execution_xid=pg_current_xact_id()
          AND h.execution_xid=a.execution_xid
          AND (NEW.alternative_to IS NULL OR EXISTS (
            SELECT FROM public.core_policyproposalstart prior
            JOIN public.core_heldpolicyproposal alt ON alt.request_uuid=prior.proposal_id
            JOIN public.discp_posts p ON p.thread_uuid=prior.thread_uuid AND p.post_number=1
            WHERE prior.thread_uuid=NEW.alternative_to AND alt.board_uuid=h.board_uuid
              AND alt.binding_id=h.binding_id AND NOT p.author_hidden AND NOT p.coordinator_hidden)))
    THEN RAISE EXCEPTION 'C500_START' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER c500_start BEFORE INSERT ON public.core_policyproposalstart
  FOR EACH ROW EXECUTE FUNCTION public.c500_start_check();

CREATE FUNCTION public.c500_end_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE h public.core_heldpolicyproposal; b public.core_discboard;
BEGIN
    SELECT p.* INTO STRICT h FROM public.core_policyproposalstart s
      JOIN public.core_heldpolicyproposal p ON p.request_uuid=s.proposal_id
      WHERE s.thread_uuid=NEW.thread_uuid FOR UPDATE OF s;
    SELECT * INTO STRICT b FROM public.core_discboard WHERE board_uuid=h.board_uuid;
    NEW.ended_at := public.intevia_clock_statement();
    IF EXISTS (SELECT FROM public.core_cqact WHERE thread_uuid=NEW.thread_uuid AND operation='INITIATE')
      OR (NEW.reason='WITHDRAW' AND NOT EXISTS (
        SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
        WHERE i.id=h.author_id AND i.id=NEW.actor_id AND i.access_epoch=NEW.actor_epoch
          AND i.access_state='active' AND u.is_active
          AND public.disc_board_place_ok(b.organism_id,b.circle_id,i.id,NEW.ended_at)
          AND public.disc_member_state(b.organism_id,i.id,NEW.ended_at)='ACTIVE'))
      OR (NEW.reason IN ('HIDE','CLOSE') AND NOT EXISTS (
        SELECT FROM public.core_discpostact a WHERE a.act_uuid=NEW.request_uuid
          AND a.actor_id=NEW.actor_id AND a.actor_epoch=NEW.actor_epoch AND a.operation=NEW.reason
          AND a.payload->>'thread'=NEW.thread_uuid::text AND a.execution_xid=pg_current_xact_id()
          AND (a.operation='CLOSE' OR EXISTS (SELECT FROM public.core_discpost p
            WHERE p.post_uuid::text=a.payload->>'post' AND p.thread_uuid=NEW.thread_uuid AND p.post_number=1))))
    THEN RAISE EXCEPTION 'C500_END' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER c500_end BEFORE INSERT ON public.core_policyproposalend
  FOR EACH ROW EXECUTE FUNCTION public.c500_end_check();

CREATE FUNCTION public.c500_moderation_end() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.core_policyproposalend(thread_uuid,request_uuid,reason,actor_id,actor_epoch)
      SELECT s.thread_uuid,NEW.act_uuid,NEW.operation,NEW.actor_id,NEW.actor_epoch
      FROM public.core_policyproposalstart s WHERE s.thread_uuid::text=NEW.payload->>'thread'
        AND (NEW.operation='CLOSE' OR EXISTS (SELECT FROM public.core_discpost p
          WHERE p.post_uuid::text=NEW.payload->>'post' AND p.post_number=1))
        AND NOT EXISTS (SELECT FROM public.core_cqact WHERE thread_uuid=s.thread_uuid AND operation='INITIATE')
        AND NOT EXISTS (SELECT FROM public.core_policyproposalend e WHERE e.thread_uuid=s.thread_uuid)
      ON CONFLICT(thread_uuid) DO NOTHING;
    RETURN NEW;
END $$;
CREATE TRIGGER c500_moderation_end AFTER INSERT ON public.core_discpostact FOR EACH ROW
  WHEN (NEW.operation IN ('HIDE','CLOSE')) EXECUTE FUNCTION public.c500_moderation_end();

CREATE FUNCTION public.c500_require_instrument() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM public.core_policyproposalstart WHERE thread_uuid=NEW.thread_uuid FOR UPDATE;
    IF FOUND THEN RAISE EXCEPTION 'CQ_ATTACHMENT' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER c500_require_instrument BEFORE INSERT ON public.core_cqact FOR EACH ROW
  WHEN (NEW.operation='INITIATE') EXECUTE FUNCTION public.c500_require_instrument();
"""
for table in ("core_policyproposalstart", "core_policyproposalend"):
    FORWARD += f"""
    CREATE TRIGGER c500_keep BEFORE UPDATE OR DELETE ON public.{table}
      FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
    CREATE TRIGGER c500_keep_all BEFORE TRUNCATE ON public.{table}
      FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
    """
REVERSE = """
DROP TRIGGER c500_require_instrument ON public.core_cqact;
DROP TRIGGER c500_moderation_end ON public.core_discpostact;
DROP TABLE public.core_policyproposalend, public.core_policyproposalstart;
DROP FUNCTION public.c500_require_instrument(), public.c500_moderation_end(),
              public.c500_end_check(), public.c500_start_check();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0121_held_policy_words")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
