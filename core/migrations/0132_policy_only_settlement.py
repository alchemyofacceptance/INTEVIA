"""A gated, atomic publication and adoption from one qualified Policy vote."""
from django.db import migrations
from core.migrations._c500_rule_edits import edit_rules


SQL = """
-- Migration-owned release gate. A credential, request or session setting cannot open it.
CREATE FUNCTION public.c500_settlement_released(kind text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
 SELECT false
$$;

CREATE FUNCTION public.c500_settlement_facts(a public.core_cqact,p_cut timestamptz) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE ballot public.core_cqact; initial public.core_cqact; frozen jsonb; plan jsonb; extra jsonb; version_ bigint;
BEGIN
 SELECT * INTO STRICT initial FROM public.core_cqact WHERE thread_uuid=a.thread_uuid AND operation='INITIATE';
 SELECT * INTO STRICT ballot FROM public.core_cqact WHERE act_uuid=(a.facts->>'ballot')::uuid;
 frozen:=public.c500_ballot_instrument(ballot.act_uuid);
 IF frozen IS NULL OR initial.board_uuid<>a.board_uuid OR ballot.board_uuid<>a.board_uuid OR ballot.thread_uuid<>a.thread_uuid
   OR initial.organism_id<>a.organism_id OR ballot.organism_id<>a.organism_id
   OR initial.facts->>'attachment_fingerprint' IS DISTINCT FROM public.disc_fingerprint(initial.request->'attachment')
   OR ballot.facts->'attachment_fingerprint' IS DISTINCT FROM initial.facts->'attachment_fingerprint'
   OR ballot.facts->'version' IS DISTINCT FROM a.facts->'version'
   OR NOT public.c500_settlement_released(frozen->>'kind') THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
 extra:=jsonb_build_object('attachment_fingerprint',initial.facts->'attachment_fingerprint');
 IF NOT public.cq3_qualified(a.facts#>>'{count,kind}') THEN RETURN extra||'{"disposition":"NO_AUTHORITY"}'::jsonb; END IF;
 IF EXISTS(SELECT FROM public.core_policyproposalend WHERE thread_uuid=a.thread_uuid)
 OR EXISTS(SELECT FROM public.core_c500division WHERE parent=a.thread_uuid)
 THEN RETURN extra||jsonb_build_object('disposition','NO_EFFECT','reason','This proposal has ended.'); END IF;
 version_:=nextval(pg_get_serial_sequence('public.core_libraryresourceversion','id')::regclass);
 plan:=public.c500_law_plan(ballot.act_uuid,a.act_uuid,a.actor_id,a.actor_epoch,version_,p_cut,p_cut);
 IF plan ? 'reason' THEN
    RETURN extra||jsonb_build_object('disposition','NO_EFFECT','reason',plan->>'reason','settlement_row',plan->>'row');
 END IF;
 RETURN extra||jsonb_build_object('disposition','APPLIED','result_authority',plan->'result_authority',
     'domain_plan',plan||jsonb_build_object('domain',frozen->>'kind','instrument',frozen,'route','CQ_GOVERNANCE_CIRCLE'));
END $$;

CREATE FUNCTION public.c500_write_policy(a public.core_cqact) RETURNS void LANGUAGE plpgsql AS $$
DECLARE r public.core_cqact; plan jsonb; proof jsonb; src jsonb; ref text; at_ timestamptz; event_pk bigint;
 ver bigint; doc bigint; created bigint; published bigint; verified jsonb;
BEGIN
 SELECT * INTO STRICT r FROM public.core_cqact WHERE act_uuid=(a.request->>'result')::uuid;
 plan:=r.facts->'domain_plan'; src:=r.facts->'result_authority'; at_:=r.effective_at;
 ver:=(plan->>'version')::bigint; doc:=(plan->>'resource')::bigint; ref:='lib-policy:'||src::text;
 IF a.operation<>'IMPLEMENT' OR a.facts->'domain_plan' IS DISTINCT FROM plan
   OR src IS NULL OR src IS DISTINCT FROM public.cq3_implement_source(a)
   OR src IS DISTINCT FROM public.c500_result_source(r.organism_id,r.actor_id,ver,r.act_uuid,at_,r.recorded_at)
   OR NOT EXISTS(SELECT FROM public.core_cqact stored WHERE stored.act_uuid=a.act_uuid AND stored=a)
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 SELECT id INTO STRICT event_pk FROM public.core_livingorganismevent e WHERE e.event_uuid=a.act_uuid AND public.cq_event_matches(e);
 proof:=public.c500_claim_plan(r.thread_uuid,plan->'instrument');
 INSERT INTO public.core_libraryresourceversion(id,resource_id,predecessor_id,version_number,content,created_by_id,created_at)
 VALUES(ver,doc,(plan->>'predecessor')::bigint,(plan->>'ordinal')::integer,proof->>'wording',r.actor_id,at_);
 UPDATE public.core_libraryresource SET current_version_id=ver,state='draft',updated_at=at_ WHERE id=doc
   AND current_version_id=(plan->>'predecessor')::bigint AND state='published';
 IF NOT FOUND THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 INSERT INTO public.core_libraryresourcetransition(resource_id,version_id,from_state,to_state,command,actor_id,
    authority_reference,occurred_at,previous_transition_id,lineage_reference)
 VALUES(doc,ver,'published','draft','create_library_resource_version',r.actor_id,ref,at_,
    (plan->>'previous_transition')::bigint,'library-transition:'||gen_random_uuid()) RETURNING id INTO created;
 INSERT INTO public.core_libraryresourceevidencereference(resource_id,version_id,transition_id,reference,
    reference_type,supplied_by_id,authority_reference,occurred_at)
 VALUES(doc,ver,created,'c500-create:'||r.act_uuid,'version_creation',r.actor_id,ref,at_);
 INSERT INTO public.core_libpolicyversion(version_id,organism_id,request_uuid,actor_id,actor_epoch,authority_source,
    declared_self,author_ids,content_sha256,received_at)
 VALUES(ver,r.organism_id,r.act_uuid,r.actor_id,r.actor_epoch,src,false,
    ARRAY(SELECT value::bigint FROM jsonb_array_elements_text(proof->'authors')),proof->>'hash',at_);
 PERFORM public.c500_materialise_claims(ver);
 INSERT INTO public.core_libreleasepermission(permission_uuid,version_id,actor_id,actor_epoch,authority_source,received_at)
 VALUES(r.act_uuid,ver,r.actor_id,r.actor_epoch,src,at_);
 UPDATE public.core_libraryresource SET state='published',updated_at=at_ WHERE id=doc AND current_version_id=ver AND state='draft';
 IF NOT FOUND THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 INSERT INTO public.core_libraryresourcetransition(resource_id,version_id,from_state,to_state,command,actor_id,
    authority_reference,occurred_at,previous_transition_id,lineage_reference)
 VALUES(doc,ver,'draft','published','publish_library_resource',r.actor_id,ref,at_,created,
    'library-transition:'||gen_random_uuid()) RETURNING id INTO published;
 INSERT INTO public.core_libraryresourceevidencereference(resource_id,version_id,transition_id,reference,
    reference_type,supplied_by_id,authority_reference,occurred_at)
 VALUES(doc,ver,published,'c500-publish:'||r.act_uuid,'lifecycle_transition',r.actor_id,ref,at_);
 INSERT INTO public.core_libpublicationfact(fact_uuid,operation_uuid,kind,version_id,organism_id,actor_id,actor_epoch,
    authority_source,permission_uuid,transition_id,self_accepted,independent_review,received_at)
 VALUES(gen_random_uuid(),r.act_uuid,'PUBLICATION',ver,r.organism_id,r.actor_id,r.actor_epoch,src,r.act_uuid,published,false,false,at_);
 verified:=public.c500_law_plan((r.facts->>'ballot')::uuid,r.act_uuid,r.actor_id,r.actor_epoch,ver,at_,r.recorded_at,true);
 IF verified IS DISTINCT FROM plan-ARRAY['domain','instrument','route'] THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 INSERT INTO public.core_organismlawending(binding_id,end_event_id,decision_route,end_kind,successor_id)
 VALUES((plan->>'binding')::uuid,event_pk,'CQ_GOVERNANCE_CIRCLE','SUPERSEDED',r.act_uuid);
 INSERT INTO public.core_organismlawbinding SELECT b.* FROM jsonb_populate_record(NULL::public.core_organismlawbinding,
    (verified#>'{law,effect}')||jsonb_build_object('adoption_event_id',event_pk,'in_force_from',at_)) b;
END $$;

CREATE FUNCTION public.c500_check_policy(a public.core_cqact,p_event bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE r public.core_cqact; p jsonb; confirmed jsonb;
BEGIN
 SELECT * INTO STRICT r FROM public.core_cqact WHERE act_uuid=(a.request->>'result')::uuid;
 p:=a.facts->'domain_plan';
 IF a.operation<>'IMPLEMENT' OR a.execution_xid<>pg_current_xact_id()
   OR p IS DISTINCT FROM r.facts->'domain_plan' OR public.cq3_implement_source(a) IS DISTINCT FROM a.authority_source
   OR a.authority_source IS DISTINCT FROM r.facts->'result_authority'
   OR p->'instrument' IS DISTINCT FROM public.c500_ballot_instrument((r.facts->>'ballot')::uuid)
   THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 confirmed:=public.c500_law_plan((r.facts->>'ballot')::uuid,r.act_uuid,a.actor_id,a.actor_epoch,(p->>'version')::bigint,
     r.effective_at,r.recorded_at,true,p_event);
 IF confirmed IS DISTINCT FROM p-ARRAY['domain','instrument','route'] THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
END $$;
"""

DISPATCH = "     IF a.operation='SETTLE' THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;"
APPLY = " SELECT e.id INTO STRICT event_pk FROM public.core_livingorganismevent e WHERE e.event_uuid=NEW.act_uuid"
CHECK = " IF plan->>'domain'='BOARD_RESTORE' THEN"
LAW = " IF kind='ADOPT' AND public.cmt_terms_source"
PUBLICATION = "a.facts->'domain_plan'->>'domain'='PUBLISH_POLICY'"
RULES = (
 ("public.lib_publication_input()", "36d799377ad13e7e9cf5b67071d61bffb3b1d8988513484a1d55054b8d3c5a97", PUBLICATION,
  "(" + PUBLICATION + """ OR (a.facts#>>'{domain_plan,domain}'='PUBLISH_AND_ADOPT_POLICY'
    AND NEW.operation_uuid=NEW.permission_uuid AND a.actor_epoch=NEW.actor_epoch AND NEW.received_at=a.effective_at
    AND public.c500_result_source(NEW.organism_id,NEW.actor_id,NEW.version_id,NEW.operation_uuid,NEW.received_at,stamp) = NEW.authority_source))"""),
 ("public.cq3_attachment_facts(public.core_cqact,timestamptz)", "45c1dc92c4ee3bbfd9703a903e21f1eb7fec9f6a07f2edf3af4465e8d8c77494", DISPATCH,
  "     IF a.operation='SETTLE' THEN RETURN public.c500_settlement_facts(a,p_cut); END IF;"),
 ("public.cq3_apply()", "e052b1136e535251443ae25c13328fbfd8df60876d84dbd5a7fd8abc5526a4b3", APPLY, """
 IF plan->>'domain'='PUBLISH_AND_ADOPT_POLICY' THEN
    PERFORM public.c500_write_policy(NEW);
    RETURN NULL;
 END IF;
""" + APPLY),
 ("public.cq3_check_committed(public.core_cqact)", "10e69856309d85e3ad8e49b603397fbc7fd1ba050f27020a2c1c366283f4e8f4", CHECK, """
 IF plan->>'domain'='PUBLISH_AND_ADOPT_POLICY' THEN
    PERFORM public.c500_check_policy(a,e);
    RETURN;
 END IF;
""" + CHECK),
 ("public.l_require_source(bigint,bigint,timestamptz,text,jsonb)", "fb7be4a6d425bff6dab7b3995af5296acb68afc970a5a39e249312c31c4ac4dd", LAW, """
 IF kind='ADOPT' AND e.action='RECORD_CQ' AND e.living_organism_id=lo AND e.effective_at=cut
    AND EXISTS(SELECT FROM public.core_cqact a WHERE a.act_uuid=e.event_uuid AND a.operation='IMPLEMENT'
      AND a.organism_id=lo AND a.execution_xid=pg_current_xact_id() AND public.cq_event_matches(e)
      AND a.authority_source=public.cq3_implement_source(a) AND a.facts->>'disposition'='APPLIED'
      AND a.facts#>>'{domain_plan,domain}'='PUBLISH_AND_ADOPT_POLICY'
      AND a.facts#>'{domain_plan,law,effect}'=l_require_source.facts
      AND a.request->>'result'=l_require_source.facts->>'binding_uuid') THEN RETURN; END IF;
""" + LAW)
)


def install(apps, schema_editor):
    edit_rules(schema_editor, RULES, forward=True)


def uninstall(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""SELECT EXISTS(SELECT FROM public.core_cqact WHERE operation='IMPLEMENT'
            AND facts#>>'{domain_plan,domain}'='PUBLISH_AND_ADOPT_POLICY')""")
        if cursor.fetchone()[0]:
            raise RuntimeError("Reversal would strand an adopted C1-500 Policy.")
    edit_rules(schema_editor, RULES, forward=False)


class Migration(migrations.Migration):
    dependencies = [("core", "0131_prospective_law")]
    operations = [migrations.RunSQL(SQL, """
      DROP FUNCTION public.c500_check_policy(public.core_cqact,bigint),public.c500_write_policy(public.core_cqact),
       public.c500_settlement_facts(public.core_cqact,timestamptz),public.c500_settlement_released(text);
    """), migrations.RunPython(install, uninstall)]
