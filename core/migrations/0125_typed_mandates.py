"""Dispatch the new mandates before the legacy missing-attachment shortcut."""
from django.db import migrations


FORWARD = """
CREATE VIEW public.c500_mandate_source AS
 SELECT s.thread_uuid,h.organism_id,h.board_uuid,h.binding_id,h.head_id,h.text_basis_id,
        jsonb_build_object('kind','PUBLISH_AND_ADOPT_POLICY','topic',s.thread_uuid,'policy',s.proposal_id,
            'policy_hash',h.content_sha256) AS mandate
 FROM public.core_policyproposalstart s JOIN public.core_heldpolicyproposal h ON h.request_uuid=s.proposal_id
 UNION ALL
 SELECT v.thread_uuid,v.organism_id,v.board_uuid,v.binding_id,v.head_id,v.text_basis_id,
        jsonb_build_object('kind','BUNDLED_BALLOT','topic',v.thread_uuid,'intent',v.thread_uuid,'pair',v.pair,
            'policy',v.policy_version,'payment',v.payment_version,
            'policy_hash',encode(sha256(convert_to(v.policy_words,'UTF8')),'hex'),
            'payment_hash',encode(sha256(convert_to(v.payment_words,'UTF8')),'hex'))
 FROM (SELECT DISTINCT ON(thread_uuid) * FROM public.c500_version_words ORDER BY thread_uuid,ordinal DESC) v;

DROP TRIGGER c500_require_instrument ON public.core_cqact;
DROP TRIGGER c500_bundle_mandate ON public.core_cqact;
ALTER FUNCTION public.cq3_attachment_facts(public.core_cqact,timestamptz) RENAME TO c500_legacy_attachment_facts;
CREATE FUNCTION public.cq3_attachment_facts(a public.core_cqact,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql VOLATILE AS $$
DECLARE expected public.c500_mandate_source; accepted jsonb;
BEGIN
 IF a.operation='INITIATE' THEN
   SELECT * INTO expected FROM public.c500_mandate_source WHERE thread_uuid=a.thread_uuid;
   IF FOUND THEN
     IF a.request->'attachment' IS DISTINCT FROM expected.mandate
       OR expected.organism_id<>a.organism_id OR expected.board_uuid<>a.board_uuid
       OR a.request ? 'referral_result' OR a.request->>'previous_thread' IS NOT NULL
       OR EXISTS(SELECT FROM public.core_policyproposalend WHERE thread_uuid=a.thread_uuid)
       OR NOT public.c500_revision_current(a.organism_id,
          ROW('REVISION',expected.binding_id,expected.head_id,expected.text_basis_id)::public.c500_basis,p_cut)
     THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
     RETURN jsonb_build_object('attachment_fingerprint',public.disc_fingerprint(expected.mandate),
                               'mandate',expected.mandate);
   ELSIF a.request#>>'{attachment,kind}' IN ('PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT') THEN
     PERFORM public.cq_refuse('CQ_ATTACHMENT');
   END IF;
 ELSE
   SELECT request->'attachment' INTO accepted FROM public.core_cqact WHERE thread_uuid=a.thread_uuid
     AND organism_id=a.organism_id AND board_uuid=a.board_uuid AND operation='INITIATE';
   IF accepted->>'kind' IN ('PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT') THEN
     IF a.operation='SETTLE' THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
     RETURN jsonb_build_object('attachment_fingerprint',public.disc_fingerprint(accepted));
   END IF;
 END IF;
 RETURN public.c500_legacy_attachment_facts(a,p_cut);
END $$;
"""
REVERSE = """
DROP FUNCTION public.cq3_attachment_facts(public.core_cqact,timestamptz);
ALTER FUNCTION public.c500_legacy_attachment_facts(public.core_cqact,timestamptz) RENAME TO cq3_attachment_facts;
CREATE TRIGGER c500_require_instrument BEFORE INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation='INITIATE') EXECUTE FUNCTION public.c500_require_instrument();
CREATE TRIGGER c500_bundle_mandate BEFORE INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation='INITIATE') EXECUTE FUNCTION public.c500_bundle_mandate();
DROP VIEW public.c500_mandate_source;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0124_bundle_versions")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
