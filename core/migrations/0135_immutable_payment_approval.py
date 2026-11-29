"""BB-F. The exact human payment and its ordered, immutable approval child.

The settlement writer is connected in a later migration after the VC's catalogue review.
"""
from django.db import migrations


SQL = """
CREATE TABLE public.core_c500paymentapproval (
 implementation uuid PRIMARY KEY REFERENCES public.core_cqact(act_uuid),
 result uuid NOT NULL UNIQUE REFERENCES public.core_cqact(act_uuid),
 ballot uuid NOT NULL REFERENCES public.core_cqact(act_uuid),
 organism_id bigint NOT NULL REFERENCES public.core_livingorganism(id),
 board_uuid uuid NOT NULL REFERENCES public.core_discboard(board_uuid),
 intent uuid NOT NULL UNIQUE REFERENCES public.core_c500bundle(thread_uuid),
 pair_version uuid NOT NULL,
 payment_version uuid NOT NULL,
 wording text NOT NULL,
 wording_sha256 text NOT NULL CHECK (wording_sha256=encode(sha256(convert_to(wording,'UTF8')),'hex')),
 payment_author bigint NOT NULL REFERENCES public.core_identity(id),
 binding_id uuid NOT NULL UNIQUE REFERENCES public.core_organismlawbinding(binding_uuid),
 law_version bigint NOT NULL REFERENCES public.core_libraryresourceversion(id),
 position smallint NOT NULL CHECK (position=2),
 effective_at timestamptz NOT NULL,
 recorded_at timestamptz NOT NULL,
 execution_xid xid8 NOT NULL
);

-- Resolve the frozen edition. A later edit to a Topic or its Policy cannot replace it.
CREATE FUNCTION public.c500_payment_evidence(p_ballot uuid) RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT jsonb_build_object('ballot',opened.act_uuid,'organism_id',opened.organism_id,'board_uuid',opened.board_uuid,
   'intent',bundle.thread_uuid,'pair_version',v.pair,'payment_version',v.payment_version,'wording',v.payment_words,
   'wording_sha256',frozen->>'payment_hash','payment_author',v.payment_author,'position',2)
 FROM public.core_cqact opened CROSS JOIN LATERAL public.c500_ballot_instrument(opened.act_uuid) frozen
 JOIN public.core_c500bundle bundle ON bundle.thread_uuid=opened.thread_uuid
 JOIN public.c500_version_words v ON v.thread_uuid=bundle.thread_uuid AND v.board_uuid=opened.board_uuid
      AND v.organism_id=opened.organism_id AND v.pair=(frozen->>'pair')::uuid
 JOIN public.core_discpostversion original ON original.version_uuid=bundle.payment_opening
 JOIN public.core_discpost opening ON opening.post_uuid=original.post_uuid AND opening.thread_uuid=bundle.thread_uuid
      AND opening.post_number=1 AND opening.author_id=v.payment_author
 LEFT JOIN public.core_c500edition edit ON edit.edition_uuid=v.payment_version AND edit.thread_uuid=bundle.thread_uuid
      AND edit.purpose='PAYMENT' AND edit.actor_id=opening.author_id
 WHERE opened.act_uuid=p_ballot AND frozen->>'kind'='BUNDLED_BALLOT'
 AND frozen->>'intent'=bundle.thread_uuid::text AND frozen->>'topic'=bundle.thread_uuid::text
 AND v.payment_version::text=frozen->>'payment' AND v.policy_version::text=frozen->>'policy'
 AND (v.payment_version=bundle.payment_opening OR (edit.edition_uuid IS NOT NULL AND edit.wording=v.payment_words))
 AND frozen->>'payment_hash'=encode(sha256(convert_to(v.payment_words,'UTF8')),'hex')
 AND frozen->>'policy_hash'=encode(sha256(convert_to(v.policy_words,'UTF8')),'hex')
$$;

-- Part 16 consumes this projection before any approval is promised.
CREATE FUNCTION public.c500_payment_plan(p_ballot uuid,p_result uuid,p_law_version bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE instrument jsonb:=public.c500_ballot_instrument(p_ballot); evidence jsonb;
BEGIN
 IF instrument->>'kind'='PUBLISH_AND_ADOPT_POLICY' THEN RETURN NULL; END IF;
 evidence:=public.c500_payment_evidence(p_ballot);
 IF evidence IS NULL OR p_result IS NULL OR p_law_version IS NULL OR p_law_version<1 THEN
    PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 IF EXISTS(SELECT FROM public.core_c500paymentapproval receipt WHERE receipt.intent=(evidence->>'intent')::uuid)
    OR EXISTS(SELECT FROM public.core_cqact decided WHERE decided.operation='SETTLE'
      AND decided.organism_id=(evidence->>'organism_id')::bigint AND decided.board_uuid=(evidence->>'board_uuid')::uuid
      AND decided.facts#>>'{independent_payment,purpose}'='PAYMENT'
      AND decided.facts#>>'{independent_payment,intent}'=evidence->>'intent'
      AND public.cq3_qualified(decided.facts#>>'{count,kind}')) THEN
   RETURN jsonb_build_object('row','10','reason','This payment has already been approved.'); END IF;
 RETURN evidence || jsonb_build_object('result',p_result,'binding_id',p_result,'law_version',p_law_version);
END $$;

CREATE FUNCTION public.c500_approval_input() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE impl public.core_cqact; counted public.core_cqact; event_pk bigint; exact jsonb;
BEGIN
 SELECT * INTO impl FROM public.core_cqact WHERE act_uuid=NEW.implementation AND operation='IMPLEMENT';
 SELECT * INTO counted FROM public.core_cqact WHERE act_uuid=NEW.result AND operation='SETTLE';
 exact:=public.c500_payment_plan(NEW.ballot,NEW.result,NEW.law_version);
 IF pg_trigger_depth()<2 OR impl.act_uuid IS NULL OR counted.act_uuid IS NULL OR exact IS NULL OR exact ? 'reason'
    OR impl.execution_xid<>pg_current_xact_id() OR counted.execution_xid<>impl.execution_xid
    OR impl.organism_id<>NEW.organism_id OR counted.organism_id<>impl.organism_id
    OR counted.board_uuid<>NEW.board_uuid OR impl.board_uuid<>counted.board_uuid
    OR impl.thread_uuid<>NEW.intent OR counted.thread_uuid<>impl.thread_uuid
    OR impl.request->>'result' IS DISTINCT FROM counted.act_uuid::text
    OR counted.facts->>'ballot' IS DISTINCT FROM NEW.ballot::text
    OR NOT public.cq3_qualified(counted.facts#>>'{count,kind}')
    OR counted.facts->>'disposition' IS DISTINCT FROM 'APPLIED'
    OR impl.facts->>'disposition' IS DISTINCT FROM 'APPLIED'
    OR counted.facts#>>'{domain_plan,domain}' IS DISTINCT FROM 'BUNDLED_BALLOT'
    OR counted.facts->'domain_plan' IS DISTINCT FROM impl.facts->'domain_plan'
    OR counted.facts#>'{domain_plan,approval}' IS DISTINCT FROM exact
    OR impl.authority_source IS DISTINCT FROM public.cq3_implement_source(impl)
    OR counted.facts->'result_authority' IS DISTINCT FROM impl.authority_source
    OR NEW.binding_id<>counted.act_uuid OR NEW.effective_at<>counted.effective_at
    OR to_jsonb(NEW)-ARRAY['implementation','effective_at','recorded_at','execution_xid'] IS DISTINCT FROM exact
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 SELECT e.id INTO STRICT event_pk FROM public.core_livingorganismevent e
 WHERE e.event_uuid=impl.act_uuid AND e.living_organism_id=impl.organism_id AND public.cq_event_matches(e);
 IF NOT EXISTS(SELECT FROM public.core_organismlawbinding b
    JOIN public.core_organismlawending h ON h.binding_id=b.predecessor_id AND h.successor_id=b.binding_uuid
    JOIN public.core_libpublicationfact f ON f.version_id=b.version_id AND f.kind='PUBLICATION'
      AND f.operation_uuid=counted.act_uuid AND f.organism_id=b.organism_id AND f.authority_source=impl.authority_source
    WHERE b.binding_uuid=NEW.binding_id AND b.adoption_event_id=event_pk AND h.end_event_id=event_pk
      AND h.end_kind='SUPERSEDED' AND b.organism_id=NEW.organism_id AND b.version_id=NEW.law_version
      AND b.decision_route='CQ_GOVERNANCE_CIRCLE' AND b.scope_kind='LIVING_ORGANISM' AND b.law_class='POLICY'
      AND b.in_force_from=NEW.effective_at AND b.in_force_until IS NULL)
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 NEW.recorded_at:=public.intevia_clock_statement();
 NEW.execution_xid:=pg_current_xact_id();
 RETURN NEW;
END $$;

CREATE TRIGGER c500_approval_input BEFORE INSERT ON public.core_c500paymentapproval
 FOR EACH ROW EXECUTE FUNCTION public.c500_approval_input();
CREATE TRIGGER c500_keep BEFORE UPDATE OR DELETE ON public.core_c500paymentapproval
 FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER c500_keep_all BEFORE TRUNCATE ON public.core_c500paymentapproval
 FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
"""

REVERSE = """
DO $$ BEGIN
 IF EXISTS(SELECT FROM public.core_c500paymentapproval) THEN
    RAISE EXCEPTION 'Reversal would discard a recorded payment approval.';
 END IF;
END $$;
DROP TABLE public.core_c500paymentapproval;
DROP FUNCTION public.c500_approval_input(),public.c500_payment_plan(uuid,uuid,bigint),public.c500_payment_evidence(uuid);
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0134_committee_refresh_projection")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
