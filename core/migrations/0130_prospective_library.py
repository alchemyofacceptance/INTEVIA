"""Assess a frozen C1-500 successor and its publication before either is written."""
from django.db import migrations


SQL = r"""
-- Evidence for removing our own writes from a deferred reassessment. A caller-supplied
-- version id alone never identifies our write. Check both physical transitions, both
-- receipts, exact claims, release permission, and the publication, back to one result.
CREATE FUNCTION public.c500_library_receipt(p_result uuid,p_version bigint,p_cut timestamptz,p_known timestamptz)
RETURNS bigint LANGUAGE sql STABLE AS $$
 SELECT made.previous_transition_id
 FROM public.core_libpolicyversion m
 JOIN public.core_libraryresourceversion v ON v.id=m.version_id
 JOIN public.core_libreleasepermission perm ON perm.version_id=v.id
 JOIN public.core_libpublicationfact pub ON pub.permission_uuid=perm.permission_uuid AND pub.version_id=v.id
 JOIN public.core_libraryresourcetransition released ON released.id=pub.transition_id
 JOIN public.core_libraryresourcetransition made ON made.id=released.previous_transition_id
 JOIN public.core_libraryresourceevidencereference ec ON ec.transition_id=made.id
 JOIN public.core_libraryresourceevidencereference ep ON ep.transition_id=released.id
 CROSS JOIN LATERAL (SELECT public.c500_claim_evidence(v.id) AS proof) verified
 WHERE v.id=p_version AND m.request_uuid=p_result AND m.received_at=p_cut
 AND m.authority_source=public.c500_metadata_source(m,p_cut,p_known)
 AND v.created_at=p_cut AND v.created_by_id=m.actor_id AND verified.proof IS NOT NULL
 AND perm.permission_uuid=p_result AND perm.actor_id=m.actor_id AND perm.actor_epoch=m.actor_epoch
 AND perm.authority_source=m.authority_source AND perm.received_at=p_cut
 AND pub.operation_uuid=p_result AND pub.kind='PUBLICATION' AND pub.organism_id=m.organism_id
 AND pub.actor_id=m.actor_id AND pub.actor_epoch=m.actor_epoch AND pub.received_at=p_cut
 AND pub.authority_source=m.authority_source AND NOT pub.self_accepted AND NOT pub.independent_review
 AND pub.declaration_id IS NULL
 AND made.resource_id=v.resource_id AND released.resource_id=v.resource_id
 AND made.version_id=v.id AND released.version_id=v.id
 AND made.actor_id=m.actor_id AND released.actor_id=m.actor_id
 AND made.occurred_at=p_cut AND released.occurred_at=p_cut
 AND made.command='create_library_resource_version' AND released.command='publish_library_resource'
 AND made.from_state='published' AND made.to_state='draft'
 AND released.from_state='draft' AND released.to_state='published'
 AND made.authority_reference='lib-policy:'||m.authority_source::text AND released.authority_reference=made.authority_reference
 AND ec.reference='c500-create:'||p_result AND ep.reference='c500-publish:'||p_result
 AND ec.reference_type='version_creation' AND ep.reference_type='lifecycle_transition'
 AND ec.resource_id=v.resource_id AND ep.resource_id=v.resource_id AND ec.version_id=v.id AND ep.version_id=v.id
 AND ec.supplied_by_id=m.actor_id AND ep.supplied_by_id=m.actor_id AND ec.occurred_at=p_cut AND ep.occurred_at=p_cut
 AND ec.authority_reference=made.authority_reference AND ep.authority_reference=released.authority_reference
 AND (SELECT count(*) FROM public.core_libauthorclaim WHERE version_id=v.id)=jsonb_array_length(verified.proof->'claims')
 AND NOT EXISTS(SELECT FROM jsonb_array_elements(verified.proof->'claims') x WHERE NOT EXISTS(
   SELECT FROM public.core_libauthorclaim c WHERE c.version_id=v.id AND c.actor_id=m.actor_id
   AND c.actor_epoch=m.actor_epoch AND c.received_at=p_cut AND c.author_id=(x->>'author')::bigint
   AND ((x->>'kind'='HELD' AND c.held_proof=x AND c.inherited_from IS NULL AND c.declaration=x->>'declaration')
     OR (x->>'kind'='CARRIED' AND c.held_proof IS NULL AND c.inherited_from=(x->>'claim')::uuid))))
$$;

CREATE FUNCTION public.c500_library_plan(p_ballot uuid,p_result uuid,p_actor bigint,p_epoch bigint,
 p_cut timestamptz,p_known timestamptz,p_own_version bigint DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql VOLATILE AS $$
DECLARE ballot public.core_cqact; lo public.core_livingorganism; doc public.core_libraryresource;
 head public.core_libraryresourceversion; basis public.core_organismlawbinding; meta public.core_libpolicyversion;
 last_step public.core_libraryresourcetransition; instrument jsonb; proof jsonb; ident jsonb; own_previous bigint;
 auth jsonb; authors bigint[];
BEGIN
 SELECT * INTO ballot FROM public.core_cqact WHERE act_uuid=p_ballot;
 instrument:=public.c500_ballot_instrument(p_ballot);
 IF instrument IS NULL OR p_result IS NULL OR p_cut IS NULL OR p_known IS NULL OR p_cut>p_known
    OR ballot.effective_at>p_cut OR ballot.recorded_at>p_known THEN
    RETURN jsonb_build_object('reason','The vote or its recorded wording is unavailable.','row','04'); END IF;
 SELECT * INTO STRICT lo FROM public.core_livingorganism WHERE id=ballot.organism_id;
 PERFORM public.s015_lock_organisms(ARRAY[lo.organism_id]);
 PERFORM 1 FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
   WHERE i.id=p_actor AND i.access_epoch=p_epoch AND i.access_state='active' AND u.is_active FOR SHARE OF i,u;
 IF NOT FOUND THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 SELECT * INTO STRICT lo FROM public.core_livingorganism WHERE id=ballot.organism_id;
 IF public.cq3_body_route(lo,ballot.board_uuid,'LO_COORDINATOR','POLICY','LIVING_ORGANISM',false,p_cut,p_known)
     IS DISTINCT FROM 'CQ_GOVERNANCE_CIRCLE' THEN
    RETURN jsonb_build_object('reason','The Board no longer holds publication authority.','row','06'); END IF;
 proof:=public.c500_claim_plan(ballot.thread_uuid,instrument);
 IF proof IS NULL OR proof->>'board'<>ballot.board_uuid::text OR proof->>'organism'<>lo.id::text THEN
    RETURN jsonb_build_object('reason','The signed wording and contributor record could not be confirmed.','row','05'); END IF;
 ident:=public.c500_successor_identity(p_result,ballot.thread_uuid,instrument);
 SELECT * INTO STRICT head FROM public.core_libraryresourceversion WHERE id=(ident->>'predecessor')::bigint;
 SELECT * INTO STRICT doc FROM public.core_libraryresource WHERE id=head.resource_id FOR UPDATE;
 SELECT * INTO meta FROM public.core_libpolicyversion WHERE version_id=head.id AND organism_id=lo.id;
 SELECT array_agg(a::bigint ORDER BY a::bigint) INTO authors FROM jsonb_array_elements_text(proof->'authors') a;
 IF meta.version_id IS NULL OR meta.received_at>p_cut OR meta.recorded_at>p_known OR NOT meta.author_ids<@authors
 OR to_jsonb(authors)<>proof->'authors' OR cardinality(authors)<>(SELECT count(DISTINCT a) FROM unnest(authors) a)
 OR length(btrim(proof->>'wording'))=0 THEN
    RETURN jsonb_build_object('reason','The proposed version must retain the complete contributor record.','row','04'); END IF;
 SELECT * INTO basis FROM public.core_organismlawbinding WHERE binding_uuid=(proof->>'binding')::uuid
  AND organism_id=lo.id AND resource_id=doc.id AND version_id=head.id AND scope_kind='LIVING_ORGANISM'
  AND law_class='POLICY' AND in_force_from<=p_cut AND EXISTS(SELECT FROM public.core_livingorganismevent ev
    WHERE ev.id=adoption_event_id AND ev.recorded_at<=p_known);
 IF p_own_version IS NOT NULL THEN
    own_previous:=public.c500_library_receipt(p_result,p_own_version,p_cut,p_known);
    IF own_previous IS NULL OR NOT EXISTS(SELECT FROM public.core_cqact r WHERE r.act_uuid=p_result
        AND r.actor_id=p_actor AND r.actor_epoch=p_epoch AND r.facts->>'ballot'=p_ballot::text)
    THEN RETURN jsonb_build_object('reason','The publication receipt differs from this result.','row','06'); END IF;
 END IF;
 -- Ending of the prior binding is tested by the law evaluator, including its exact own-event exclusion.
 IF basis.binding_uuid IS NULL OR (p_own_version IS NULL AND NOT public.l_visible_window(basis,p_cut,p_known))
 OR doc.current_version_id IS DISTINCT FROM coalesce(p_own_version,head.id) OR doc.state<>'published'
 OR doc.archived_at IS NOT NULL OR EXISTS(SELECT FROM public.core_libraryresourcetransition
     WHERE resource_id=doc.id AND to_state='archived' AND occurred_at<=p_cut)
 OR EXISTS(SELECT FROM public.core_libraryresourceversion v WHERE (v.predecessor_id=head.id
      OR (v.resource_id=doc.id AND v.version_number=head.version_number+1)) AND v.id IS DISTINCT FROM p_own_version)
 THEN RETURN jsonb_build_object('reason','The governing Policy or its published head has changed.','row','03'); END IF;
 SELECT * INTO last_step FROM public.core_libraryresourcetransition t WHERE t.resource_id=doc.id
 AND (p_own_version IS NULL OR t.version_id<>p_own_version) ORDER BY occurred_at DESC,id DESC LIMIT 1;
 IF last_step.id IS NULL OR last_step.version_id<>head.id OR last_step.to_state<>'published'
 OR last_step.occurred_at>p_cut OR (own_previous IS NOT NULL AND last_step.id<>own_previous)
 OR NOT EXISTS(SELECT FROM public.core_libpublicationfact f WHERE f.kind='PUBLICATION' AND f.version_id=head.id
      AND f.organism_id=lo.id AND f.received_at<=p_cut AND f.recorded_at<=p_known AND f.transition_id=last_step.id)
 THEN RETURN jsonb_build_object('reason','The predecessor has no matching publication at this vote.','row','03'); END IF;
 IF EXISTS(SELECT FROM public.core_libpolicyversion WHERE request_uuid=p_result AND version_id IS DISTINCT FROM p_own_version)
 OR EXISTS(SELECT FROM public.core_libraryresourceevidencereference WHERE resource_id=doc.id AND
    reference IN ('c500-create:'||p_result,'c500-publish:'||p_result) AND version_id IS DISTINCT FROM p_own_version)
 OR EXISTS(SELECT FROM public.core_libreleasepermission WHERE permission_uuid=p_result AND version_id IS DISTINCT FROM p_own_version)
 OR EXISTS(SELECT FROM public.core_libpublicationfact WHERE operation_uuid=p_result AND version_id IS DISTINCT FROM p_own_version)
 THEN RETURN jsonb_build_object('reason','This result reference already identifies a different Policy act.','row','04'); END IF;
 auth:=jsonb_build_object('kind','CQ_RESULT','route','CQ_GOVERNANCE_CIRCLE','reference',p_result);
 RETURN ident||jsonb_build_object('binding',basis.binding_uuid,'hash',proof->>'hash','previous_transition',last_step.id,
    'result_authority',auth,'permission',p_result,'publication',p_result);
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0129_typed_claim_materialiser")]
    operations = [migrations.RunSQL(SQL, """
        DROP FUNCTION public.c500_library_plan(uuid,uuid,bigint,bigint,timestamptz,timestamptz,bigint),
         public.c500_library_receipt(uuid,bigint,timestamptz,timestamptz);
    """)]
