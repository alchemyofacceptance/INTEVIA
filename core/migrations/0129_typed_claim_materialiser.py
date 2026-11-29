"""Resolve voted text and typed author evidence before materialising a new Policy."""
from importlib import import_module

from django.db import migrations
from core.migrations._clock_conversion import swap

authority = import_module("core.migrations.0076_cq_authority")
clock100 = import_module("core.migrations.0100_clock_storage_0073_0080")
clock = import_module("core.migrations.0099_clock_storage_0059_0072")

FORWARD = """
ALTER TABLE public.core_libauthorclaim ADD COLUMN held_proof jsonb
 CHECK (held_proof IS NULL OR (jsonb_typeof(held_proof)='object' AND inherited_from IS NULL));

-- Each signing act is immutable. The enterer's current epoch is a separate fact.
CREATE VIEW public.c500_signature_evidence AS
 SELECT 'HELD'::text AS family,h.request_uuid AS signature,h.binding_id,h.head_id,h.text_basis_id,h.organism_id,h.board_uuid,
        h.wording,h.author_ids,h.author_id AS signer,h.author_epoch AS epoch,h.signed_at,
        h.declaration_code AS code,h.declaration,h.content_sha256 AS digest
 FROM public.core_heldpolicyproposal h
 UNION ALL
 SELECT 'EDITION',e.edition_uuid,h.binding_id,h.head_id,h.text_basis_id,h.organism_id,h.board_uuid,
        e.wording,h.author_ids,e.actor_id,e.actor_epoch,e.recorded_at,'C500_R4_1',e.declaration,
        encode(sha256(convert_to(e.wording,'UTF8')),'hex')
 FROM public.core_c500edition e JOIN public.core_c500bundle b USING(thread_uuid)
 JOIN public.core_heldpolicyproposal h ON h.request_uuid=b.policy_signature WHERE e.purpose='POLICY'
 UNION ALL
 SELECT 'COPY',a.request_uuid,i.binding_id,i.head_id,i.text_basis_id,i.organism_id,i.board_uuid,
        a.changed_words,i.credits,a.proposer,a.actor_epoch,opening.recorded_at,'C500_R4_1',a.declaration,
        encode(sha256(convert_to(a.changed_words,'UTF8')),'hex')
 FROM public.core_c500alternative a JOIN public.c500_independent_words i ON i.child=a.child
 JOIN public.core_discthread t ON t.thread_uuid=a.child
 JOIN public.core_discpostact opening ON opening.act_uuid=t.creation_act
 WHERE i.purpose='POLICY' AND a.changed_words IS NOT NULL;

-- A bundle can have historical pairs. Never resolve a frozen vote through the current pair.
CREATE VIEW public.c500_policy_instruments AS
 SELECT m.thread_uuid,m.mandate,(m.mandate->>'policy')::uuid AS signature,
        CASE WHEN a.changed_words IS NOT NULL AND NOT a.base_is_law THEN i.source_version END AS prior_signature,
        CASE WHEN a.changed_words IS NOT NULL THEN 'COPY' WHEN i.source_version<>b.policy_signature THEN 'EDITION'
             ELSE 'HELD' END AS family,
        CASE WHEN i.source_version=b.policy_signature THEN 'HELD' ELSE 'EDITION' END AS prior_family
 FROM public.c500_mandate_source m
 LEFT JOIN public.c500_independent_words i ON i.child=m.thread_uuid AND i.purpose='POLICY'
 LEFT JOIN public.core_c500alternative a ON a.child=i.child
 LEFT JOIN public.core_c500bundle b ON b.thread_uuid=i.parent
 WHERE m.mandate->>'kind'='PUBLISH_AND_ADOPT_POLICY'
 UNION ALL
 SELECT v.thread_uuid,jsonb_build_object('kind','BUNDLED_BALLOT','topic',v.thread_uuid,'intent',v.thread_uuid,
        'pair',v.pair,'policy',v.policy_version,'payment',v.payment_version,
        'policy_hash',encode(sha256(convert_to(v.policy_words,'UTF8')),'hex'),
        'payment_hash',encode(sha256(convert_to(v.payment_words,'UTF8')),'hex')),v.policy_version,NULL::uuid,
        CASE WHEN v.policy_version=b.policy_signature THEN 'HELD' ELSE 'EDITION' END,NULL::text
 FROM public.c500_version_words v JOIN public.core_c500bundle b USING(thread_uuid);

CREATE FUNCTION public.c500_claim_plan(p_thread uuid,p_instrument jsonb) RETURNS jsonb
 LANGUAGE plpgsql STABLE AS $$
DECLARE signing public.c500_signature_evidence; instrument public.c500_policy_instruments;
        source public.c500_signature_evidence; credit bigint; previous_claim uuid; claims jsonb:='[]';
BEGIN
 SELECT * INTO instrument FROM public.c500_policy_instruments
 WHERE thread_uuid=p_thread AND mandate=p_instrument;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT * INTO STRICT signing FROM public.c500_signature_evidence WHERE signature=instrument.signature AND family=instrument.family;
 IF signing.digest IS DISTINCT FROM p_instrument->>'policy_hash'
    OR signing.digest IS DISTINCT FROM encode(sha256(convert_to(signing.wording,'UTF8')),'hex')
 THEN RETURN NULL; END IF;
 FOREACH credit IN ARRAY signing.author_ids LOOP
   SELECT c.claim_uuid INTO previous_claim FROM public.core_libauthorclaim c
   WHERE c.version_id=signing.text_basis_id AND c.author_id=credit
   ORDER BY (c.inherited_from IS NULL) DESC,c.claim_uuid LIMIT 1;
   IF FOUND THEN
     claims:=claims||jsonb_build_array(jsonb_build_object('author',credit,'kind','CARRIED','claim',previous_claim));
   END IF;
   SELECT e.* INTO source FROM public.c500_signature_evidence e
   WHERE ((e.signature=instrument.signature AND e.family=instrument.family)
       OR (e.signature=instrument.prior_signature AND e.family=instrument.prior_family)) AND e.signer=credit
     AND e.binding_id=signing.binding_id AND e.board_uuid=signing.board_uuid
     AND e.organism_id=signing.organism_id AND e.head_id=signing.head_id AND e.text_basis_id=signing.text_basis_id
   ORDER BY (e.signature=instrument.signature) DESC LIMIT 1;
   IF FOUND THEN
     IF source.code<>'C500_R4_1' OR source.declaration IS DISTINCT FROM
       'I wrote the changes shown here. The contributor list above is complete.'
       OR source.digest IS DISTINCT FROM encode(sha256(convert_to(source.wording,'UTF8')),'hex')
     THEN RETURN NULL; END IF;
     claims:=claims||jsonb_build_array(jsonb_build_object('kind','HELD','author',credit,
       'signature',source.signature,'source_kind',source.family,'epoch',source.epoch,'signed_at',to_char(source.signed_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
       'binding',source.binding_id,'predecessor',source.text_basis_id,'roster',source.author_ids,
       'hash',source.digest,'code',source.code,'declaration',source.declaration));
   ELSIF previous_claim IS NULL THEN RETURN NULL;
   END IF;
 END LOOP;
 RETURN jsonb_build_object('policy',signing.signature,'binding',signing.binding_id,'head',signing.head_id,
   'text_basis',signing.text_basis_id,'organism',signing.organism_id,'board',signing.board_uuid,
   'wording',signing.wording,'hash',signing.digest,'authors',signing.author_ids,'claims',claims);
END $$;

CREATE FUNCTION public.c500_ballot_instrument(p_ballot uuid) RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT CASE initial.facts#>>'{mandate,kind}' WHEN 'BUNDLED_BALLOT' THEN opened.facts->'frozen_instrument'
        WHEN 'PUBLISH_AND_ADOPT_POLICY' THEN initial.facts->'mandate' END
 FROM public.core_cqact opened JOIN public.core_cqact initial USING(organism_id,board_uuid,thread_uuid)
 WHERE opened.act_uuid=p_ballot AND opened.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
   AND initial.operation='INITIATE' AND initial.ordinal<opened.ordinal
   AND initial.facts->'mandate'=initial.request->'attachment'
   AND initial.facts->>'attachment_fingerprint'=opened.facts->>'attachment_fingerprint'
$$;

CREATE FUNCTION public.c500_successor_identity(p_result uuid,p_thread uuid,p_instrument jsonb)
RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT jsonb_build_object('successor',p_result,'resource',v.resource_id,'predecessor',v.id,'ordinal',v.version_number+1)
 FROM public.c500_policy_instruments i JOIN public.c500_signature_evidence e ON e.signature=i.signature AND e.family=i.family
 JOIN public.core_libraryresourceversion v ON v.id=e.head_id
 WHERE i.thread_uuid=p_thread AND i.mandate=p_instrument AND p_result IS NOT NULL
$$;

-- The symbolic successor key is the immutable result UUID. Its physical version lives in
-- domain_plan.version. Minting and independent reverse proof share this one-to-one map.
CREATE FUNCTION public.c500_result_source(p_org bigint,p_actor bigint,p_version bigint,p_result uuid,
                                         p_cut timestamptz,p_known timestamptz)
RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT r.facts->'result_authority' FROM public.core_cqact r
 JOIN public.core_cqact opened ON opened.act_uuid=(r.facts->>'ballot')::uuid
  AND opened.organism_id=r.organism_id AND opened.board_uuid=r.board_uuid AND opened.thread_uuid=r.thread_uuid
 CROSS JOIN LATERAL (SELECT public.c500_ballot_instrument(opened.act_uuid) AS instrument) frozen
 WHERE r.act_uuid=p_result AND r.operation='SETTLE' AND r.organism_id=p_org AND r.actor_id=p_actor
   AND r.execution_xid=pg_current_xact_id() AND r.effective_at<=p_cut AND r.recorded_at<=p_known
   AND r.facts->>'disposition'='APPLIED' AND public.cq3_qualified(r.facts#>>'{count,kind}')
   AND frozen.instrument->>'kind' IN ('PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT')
   AND r.facts#>>'{domain_plan,domain}'=frozen.instrument->>'kind'
   AND r.facts#>'{domain_plan,instrument}'=frozen.instrument
   AND r.facts->'domain_plan' @> public.c500_successor_identity(p_result,r.thread_uuid,frozen.instrument)
   AND r.facts#>>'{domain_plan,successor}'=p_result::text AND r.facts#>>'{domain_plan,version}'=p_version::text
   AND r.facts->'result_authority'=jsonb_build_object('kind','CQ_RESULT','route','CQ_GOVERNANCE_CIRCLE','reference',p_result)
$$;

CREATE FUNCTION public.c500_metadata_source(m public.core_libpolicyversion,p_cut timestamptz,p_known timestamptz)
RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT public.c500_result_source(m.organism_id,m.actor_id,m.version_id,r.act_uuid,p_cut,p_known)
 FROM public.core_cqact r JOIN public.core_libraryresourceversion v ON v.id=m.version_id
 CROSS JOIN LATERAL (SELECT public.c500_claim_plan(r.thread_uuid,
     public.c500_ballot_instrument((r.facts->>'ballot')::uuid)) AS p) claim
 WHERE r.act_uuid=m.request_uuid AND m.authority_source->>'reference'=r.act_uuid::text
 AND m.received_at=r.effective_at AND m.actor_epoch=r.actor_epoch AND NOT m.declared_self
 AND v.resource_id::text=r.facts#>>'{domain_plan,resource}' AND v.version_number::text=r.facts#>>'{domain_plan,ordinal}'
 AND v.predecessor_id::text=claim.p->>'head' AND v.content=claim.p->>'wording'
 AND m.content_sha256=claim.p->>'hash' AND to_jsonb(m.author_ids)=claim.p->'authors'
$$;

CREATE FUNCTION public.c500_claim_evidence(p_version bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT plan.value FROM public.core_libpolicyversion meta
 JOIN public.core_libraryresourceversion actual ON actual.id=meta.version_id
 JOIN public.core_cqact r ON meta.authority_source->>'reference'=r.act_uuid::text
 CROSS JOIN LATERAL (SELECT public.c500_claim_plan(r.thread_uuid,
      public.c500_ballot_instrument((r.facts->>'ballot')::uuid)) AS value) plan
 WHERE meta.version_id=p_version AND NOT meta.declared_self AND r.actor_epoch=meta.actor_epoch
 AND public.c500_result_source(meta.organism_id,meta.actor_id,p_version,r.act_uuid,
      meta.received_at,public.intevia_clock_statement())=meta.authority_source
 AND actual.content=plan.value->>'wording' AND meta.content_sha256=plan.value->>'hash'
 AND actual.predecessor_id::text=plan.value->>'head' AND to_jsonb(meta.author_ids)=plan.value->'authors'
$$;

CREATE FUNCTION public.c500_materialise_claims(p_version bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE meta public.core_libpolicyversion; evidence jsonb; entry jsonb;
BEGIN
 SELECT * INTO STRICT meta FROM public.core_libpolicyversion WHERE version_id=p_version;
 evidence:=public.c500_claim_evidence(p_version);
 IF evidence IS NULL THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
 FOR entry IN SELECT value FROM jsonb_array_elements(evidence->'claims') LOOP
   INSERT INTO public.core_libauthorclaim(claim_uuid,version_id,author_id,actor_id,actor_epoch,
          inherited_from,held_proof,declaration,received_at)
   VALUES(gen_random_uuid(),p_version,(entry->>'author')::bigint,meta.actor_id,meta.actor_epoch,
          (entry->>'claim')::uuid,CASE WHEN entry->>'kind'='HELD' THEN entry END,
          coalesce(entry->>'declaration','Attribution carried from the cited predecessor declaration; no new declaration by that author.'),
          meta.received_at);
 END LOOP;
END $$;
"""

REVERSE = """
DROP FUNCTION public.c500_materialise_claims(bigint),public.c500_claim_evidence(bigint),
 public.c500_result_source(bigint,bigint,bigint,uuid,timestamptz,timestamptz),
 public.c500_metadata_source(public.core_libpolicyversion,timestamptz,timestamptz),
 public.c500_successor_identity(uuid,uuid,jsonb),public.c500_ballot_instrument(uuid),public.c500_claim_plan(uuid,jsonb);
DROP VIEW public.c500_policy_instruments,public.c500_signature_evidence;
ALTER TABLE public.core_libauthorclaim DROP COLUMN held_proof;
"""

# Preserve the legacy branch for personal and carried claims. A HELD entry cannot be
# manufactured by supplying the right declaration or by using the original author's account.
HELD = """
 IF meta.authority_source->>'kind'='CQ_RESULT' AND NEW.held_proof IS NULL THEN
   IF NOT EXISTS (SELECT FROM jsonb_array_elements(public.c500_claim_evidence(meta.version_id)->'claims') c
      WHERE c->>'kind'='CARRIED' AND c->>'author'=NEW.author_id::text AND c->>'claim'=NEW.inherited_from::text)
   THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
 END IF;
 IF NEW.held_proof IS NOT NULL THEN
   IF NEW.inherited_from IS NOT NULL OR NEW.actor_id<>meta.actor_id OR NEW.actor_epoch<>meta.actor_epoch
      OR NEW.received_at<>meta.received_at OR NEW.received_at>stamp
      OR NEW.held_proof->>'kind' IS DISTINCT FROM 'HELD'
      OR NEW.held_proof->>'author' IS DISTINCT FROM NEW.author_id::text
      OR NEW.declaration IS DISTINCT FROM NEW.held_proof->>'declaration'
      OR NOT EXISTS(SELECT FROM jsonb_array_elements(public.c500_claim_evidence(NEW.version_id)->'claims') e
                    WHERE e=NEW.held_proof)
      OR EXISTS(SELECT FROM public.core_libpublicationfact WHERE version_id=v.id)
      OR EXISTS(SELECT FROM public.core_libraryresourceversion WHERE predecessor_id=v.id)
   THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
   RETURN NEW;
 END IF;
"""
anchor = " IF NEW.received_at>stamp"
before = clock.LIB_AUTHOR_INPUT_CLOCK
assert before.count(anchor) == 1
after = before.replace(anchor, HELD + anchor)


def bodies():
    yield "public.lib_author_input()", before, after
    for name, body, row in (
        ("lib_policy_input", clock100.LIB_POLICY_INPUT_CLOCK, "NEW"),
        ("lib_policy_commit", clock100.LIB_POLICY_COMMIT_CLOCK, "meta"),
    ):
        revised = body
        for cut in ("stamp", row + ".received_at"):
            legacy = f"public.lib_policy_source({row}.organism_id,{row}.actor_id,{row}.authority_source->>'route',{cut},{cut})"
            if legacy in revised:
                typed = f"public.c500_metadata_source({row},{cut},{cut})"
                revised = revised.replace(legacy, f"(CASE WHEN {row}.authority_source->>'kind'='CQ_RESULT' THEN {typed} ELSE {legacy} END)")
        assert revised != body
        yield f"public.{name}()", body, revised
    body = authority.ATTACHMENT.split("CREATE FUNCTION public.cq3_release_source(", 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
    anchor = " IF p_source->>'kind'='CQ_RESULT' THEN"
    assert body.count(anchor) == 1
    extra = """
   IF EXISTS(SELECT FROM public.core_cqact r WHERE r.act_uuid::text=p_source->>'reference'
      AND r.facts#>>'{domain_plan,domain}' IN ('BUNDLED_BALLOT','PUBLISH_AND_ADOPT_POLICY')) THEN
     RETURN public.c500_result_source(p_lo,p_person,p_version,(p_source->>'reference')::uuid,p_cut,p_known);
   END IF;"""
    yield "public.cq3_release_source(bigint,bigint,bigint,jsonb,timestamptz,timestamptz)", body, body.replace(anchor, anchor + extra)


def install(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for signature, previous, revised in bodies():
            swap(cursor, signature, previous, revised)


def uninstall(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS(SELECT FROM public.core_libauthorclaim WHERE held_proof IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError("Reversal would discard a recorded C1-500 author declaration.")
        for signature, previous, revised in reversed(list(bodies())):
            swap(cursor, signature, revised, previous)


class Migration(migrations.Migration):
    dependencies = [("core", "0128_independent_suggestions")]
    operations = [migrations.RunSQL(FORWARD, REVERSE), migrations.RunPython(install, uninstall)]
