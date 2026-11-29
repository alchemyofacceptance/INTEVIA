"""Form the two-part instrument without changing the human opening or requiring CARE."""
from django.db import migrations


FORWARD = """
CREATE TABLE public.core_c500bundle (
    thread_uuid uuid PRIMARY KEY REFERENCES public.core_discthread,
    policy_signature uuid NOT NULL UNIQUE REFERENCES public.core_heldpolicyproposal,
    payment_opening uuid NOT NULL REFERENCES public.core_discpostversion
);
CREATE FUNCTION public.c500_bundle_formation() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE signed public.core_heldpolicyproposal;
BEGIN
    SELECT * INTO STRICT signed FROM public.core_heldpolicyproposal WHERE request_uuid=NEW.policy_signature;
    PERFORM public.s015_lock_organisms(ARRAY[o.organism_id])
      FROM public.core_livingorganism o WHERE o.id=signed.organism_id;
    IF signed.execution_xid<>pg_current_xact_id() OR signed.origin_kind<>'LIVE_PAYMENT'
       OR signed.origin_thread IS DISTINCT FROM NEW.thread_uuid
       OR EXISTS(SELECT FROM public.core_policyproposalstart WHERE thread_uuid=NEW.thread_uuid)
       OR NOT public.c500_origin_ok(signed.organism_id,signed.board_uuid,
           ROW('LIVE_PAYMENT',NEW.thread_uuid,NULL)::public.c500_origin)
       OR NOT EXISTS(SELECT FROM public.discp_posts opening WHERE opening.thread_uuid=NEW.thread_uuid
                     AND opening.post_number=1 AND opening.version_uuid=NEW.payment_opening)
    THEN RAISE EXCEPTION 'C500_FORMATION' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER c500_form BEFORE INSERT ON public.core_c500bundle FOR EACH ROW
 EXECUTE FUNCTION public.c500_bundle_formation();
CREATE TRIGGER c500_keep BEFORE UPDATE OR DELETE ON public.core_c500bundle FOR EACH ROW
 EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER c500_keep_all BEFORE TRUNCATE ON public.core_c500bundle FOR EACH STATEMENT
 EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE VIEW public.c500_initial_parts AS
 SELECT thread_uuid,1 AS position,'POLICY'::text AS purpose,policy_signature AS version_id FROM public.core_c500bundle
 UNION ALL
 SELECT thread_uuid,2,'PAYMENT',payment_opening FROM public.core_c500bundle;

CREATE FUNCTION public.c500_bundle_mandate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM public.s015_lock_organisms(ARRAY[o.organism_id])
      FROM public.core_livingorganism o WHERE o.id=NEW.organism_id;
    IF EXISTS(SELECT FROM public.core_c500bundle WHERE thread_uuid=NEW.thread_uuid)
    THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER c500_bundle_mandate BEFORE INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation='INITIATE') EXECUTE FUNCTION public.c500_bundle_mandate();
"""
REVERSE = """
DROP TRIGGER c500_bundle_mandate ON public.core_cqact;
DROP VIEW public.c500_initial_parts;
DROP TABLE public.core_c500bundle;
DROP FUNCTION public.c500_bundle_mandate(), public.c500_bundle_formation();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0122_policy_suggestion")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
