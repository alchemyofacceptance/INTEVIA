"""Append one authored part at a time and bind the changed words to an exact pair."""
from django.db import migrations


FORWARD = """
CREATE TABLE public.core_c500edition (
    edition_uuid uuid PRIMARY KEY, thread_uuid uuid NOT NULL REFERENCES public.core_c500bundle,
    predecessor uuid NOT NULL, ordinal integer NOT NULL,
    purpose text NOT NULL CHECK(purpose IN ('POLICY','PAYMENT')),
    actor_id bigint NOT NULL REFERENCES public.core_identity, actor_epoch bigint NOT NULL,
    wording text NOT NULL CHECK(btrim(wording)<>''), declaration text, recorded_at timestamptz NOT NULL,
    policy_version uuid NOT NULL, payment_version uuid NOT NULL,
    UNIQUE(thread_uuid,predecessor), UNIQUE(thread_uuid,ordinal)
);
CREATE VIEW public.c500_pairs AS
 SELECT b.thread_uuid, b.policy_signature AS pair,1 AS ordinal,b.policy_signature AS policy_version,
        b.payment_opening AS payment_version FROM public.core_c500bundle b
 UNION ALL
 SELECT e.thread_uuid,e.edition_uuid,e.ordinal,e.policy_version,e.payment_version FROM public.core_c500edition e;
CREATE VIEW public.c500_version_words AS
 SELECT p.*, h.author_id AS policy_author, opening.author_id AS payment_author, h.author_ids,
        coalesce(pe.wording,h.wording) AS policy_words,coalesce(me.wording,body.markdown) AS payment_words,
        h.binding_id,h.head_id,h.text_basis_id,h.organism_id,h.board_uuid
 FROM public.c500_pairs p JOIN public.core_c500bundle b USING(thread_uuid)
 JOIN public.core_heldpolicyproposal h ON h.request_uuid=b.policy_signature
 JOIN public.core_discpostversion v ON v.version_uuid=b.payment_opening
 JOIN public.core_discpost opening ON opening.post_uuid=v.post_uuid
 JOIN public.core_discbody body ON body.version_uuid=v.version_uuid
 LEFT JOIN public.core_c500edition pe ON pe.edition_uuid=p.policy_version
 LEFT JOIN public.core_c500edition me ON me.edition_uuid=p.payment_version;
CREATE FUNCTION public.c500_can_edit(p_thread uuid,p_cut timestamptz) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.discp_threads t JOIN public.discp_posts opening USING(thread_uuid)
   LEFT JOIN public.cq_phases phase USING(thread_uuid)
   WHERE t.thread_uuid=p_thread AND opening.post_number=1 AND NOT t.closed
     AND NOT opening.author_hidden AND NOT opening.coordinator_hidden
     AND (phase.phase IS NULL OR (phase.phase IN ('PREPARATION','CLARITY') AND p_cut<phase.deadline))
     AND NOT EXISTS(SELECT FROM public.core_cqact a WHERE a.thread_uuid=t.thread_uuid
        AND a.operation IN ('OPEN_VOTE','PROCEED','REOPEN_VOTE')))
$$;
CREATE FUNCTION public.c500_edition_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE prior public.c500_version_words;
BEGIN
    PERFORM public.s015_lock_organisms(ARRAY[o.organism_id]) FROM public.core_livingorganism o
      JOIN public.core_heldpolicyproposal h ON h.organism_id=o.id
      JOIN public.core_c500bundle b ON b.policy_signature=h.request_uuid WHERE b.thread_uuid=NEW.thread_uuid;
    SELECT * INTO STRICT prior FROM public.c500_version_words WHERE thread_uuid=NEW.thread_uuid
      ORDER BY ordinal DESC LIMIT 1;
    NEW.recorded_at:=public.intevia_clock_statement();
    IF prior.pair<>NEW.predecessor OR NOT public.c500_can_edit(NEW.thread_uuid,NEW.recorded_at)
       OR NOT public.c500_revision_current(prior.organism_id,
         ROW('REVISION',prior.binding_id,prior.head_id,prior.text_basis_id)::public.c500_basis,NEW.recorded_at)
       OR NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
         JOIN public.core_discboard b ON b.board_uuid=prior.board_uuid
         WHERE i.id=NEW.actor_id AND i.access_epoch=NEW.actor_epoch AND i.access_state='active' AND u.is_active
           AND public.disc_member_state(b.organism_id,i.id,NEW.recorded_at)='ACTIVE'
           AND public.disc_board_place_ok(b.organism_id,b.circle_id,i.id,NEW.recorded_at))
       OR EXISTS(SELECT FROM public.c500_pairs WHERE pair=NEW.edition_uuid)
       OR (NEW.purpose='POLICY' AND (NEW.actor_id<>prior.policy_author OR NEW.wording=prior.policy_words
           OR NEW.declaration IS DISTINCT FROM 'I wrote the changes shown here. The contributor list above is complete.'))
       OR (NEW.purpose='PAYMENT' AND (NEW.actor_id<>prior.payment_author OR NEW.wording=prior.payment_words
           OR NEW.declaration IS NOT NULL))
    THEN RAISE EXCEPTION 'C500_EDITION' USING ERRCODE='23514'; END IF;
    NEW.ordinal:=prior.ordinal+1;
    NEW.policy_version:=CASE WHEN NEW.purpose='POLICY' THEN NEW.edition_uuid ELSE prior.policy_version END;
    NEW.payment_version:=CASE WHEN NEW.purpose='PAYMENT' THEN NEW.edition_uuid ELSE prior.payment_version END;
    RETURN NEW;
END $$;
CREATE TRIGGER c500_edition BEFORE INSERT ON public.core_c500edition FOR EACH ROW
 EXECUTE FUNCTION public.c500_edition_check();
CREATE TRIGGER c500_keep BEFORE UPDATE OR DELETE ON public.core_c500edition FOR EACH ROW
 EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER c500_keep_all BEFORE TRUNCATE ON public.core_c500edition FOR EACH STATEMENT
 EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE FUNCTION public.c500_keep_opening() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM public.core_discpost p JOIN public.core_c500bundle b USING(thread_uuid)
   WHERE p.post_uuid::text=NEW.payload->>'post' AND p.post_number=1)
 THEN PERFORM public.cq_refuse('CQ_VOTE_LOCKED'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_keep_opening BEFORE INSERT ON public.core_discpostact FOR EACH ROW
 WHEN (NEW.operation='EDIT') EXECUTE FUNCTION public.c500_keep_opening();
"""
REVERSE = """
DROP TRIGGER c500_keep_opening ON public.core_discpostact;
DROP FUNCTION public.c500_keep_opening();
DROP VIEW public.c500_version_words,public.c500_pairs;
DROP TABLE public.core_c500edition;
DROP FUNCTION public.c500_edition_check(),public.c500_can_edit(uuid,timestamptz);
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0123_bundle_formation")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
