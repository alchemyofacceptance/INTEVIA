"""Evaluate a future Policy row with the same law and nomination rules as a stored row."""
from hashlib import sha256

from django.db import migrations
from core.migrations._clock_conversion import swap


# The two legacy signatures remain the ordinary stored-row entry points. Each delegates
# to a shared body. Reversal restores those bodies byte-for-byte from the installed helpers.
ROW = "public.core_libraryresourceversion"
PENDING = "public.l_pending(bigint,boolean,bigint,bigint,text,text,text,text,timestamptz,timestamptz,uuid)"
ASSESS = "public.cq3_law_assess(jsonb,bigint,uuid,timestamptz,timestamptz,bigint)"
PENDING_ARGS = ("lo bigint, platform boolean, old_version bigint, new_version bigint, old_class text, "
                "new_class text, old_consequence text, new_consequence text, cut timestamptz, known timestamptz, "
                "previous_binding uuid, candidate " + ROW)
ASSESS_ARGS = "s jsonb, person bigint, p_board uuid, cut timestamptz, known timestamptz, own_event bigint, candidate " + ROW

PENDING_EDITS = [
    ("LEFT JOIN public.core_libraryresourceversion successor ON successor.id=new_version",
     "LEFT JOIN LATERAL (SELECT (candidate).*) successor ON successor.id=new_version")
]
ASSESS_EDITS = [
    ("   SELECT * INTO v FROM public.core_libraryresourceversion WHERE resource_id=doc.id",
     "   IF candidate.id IS NOT NULL THEN\n     v:=candidate;\n   ELSE\n   SELECT * INTO v FROM public.core_libraryresourceversion WHERE resource_id=doc.id"),
    ("   IF v.id IS NULL OR doc.state='archived' OR NOT EXISTS",
     "   END IF;\n   IF v.id IS NULL OR v.resource_id<>doc.id OR v.version_number<>(s->>'version')::integer\n      OR doc.state='archived' OR (candidate.id IS NULL AND NOT EXISTS"),
    ("AND t.to_state='published' AND t.occurred_at<=cut) THEN",
     "AND t.to_state='published' AND t.occurred_at<=cut)) THEN"),
    ("(SELECT ver.content FROM public.core_libraryresourceversion ver WHERE ver.id=v.id),cls,cut,known);",
     "v.content,cls,cut,known);"),
    ("affected:=public.l_pending(", "affected:=public.c500_pending_version("),
    ("previous.consequence_class,s->>'consequence_class',cut,known,previous.binding_uuid);",
     "previous.consequence_class,s->>'consequence_class',cut,known,previous.binding_uuid,v);")
]
PENDING_CALL = """
 SELECT public.c500_pending_version(lo,platform,old_version,new_version,old_class,new_class,
   old_consequence,new_consequence,cut,known,previous_binding,
   (SELECT ver FROM public.core_libraryresourceversion ver WHERE ver.id=new_version))
"""
ASSESS_CALL = """
BEGIN
 RETURN public.c500_assess_version(s,person,p_board,cut,known,own_event,NULL::public.core_libraryresourceversion);
END """
RULES = (
    (PENDING, "c3bf2c27d42774f6d18bb8b53f684394f1a61c2296df78504e0dee4bdf017847", "c500_pending_version", PENDING_ARGS, "sql", PENDING_EDITS, PENDING_CALL),
    (ASSESS, "d6b80d693e35faf546185036bb131cc2d963e598a10e05d03341ceae3af8428e", "c500_assess_version", ASSESS_ARGS, "plpgsql", ASSESS_EDITS, ASSESS_CALL),
)


def change(schema_editor, forward):
    with schema_editor.connection.cursor() as cur:
        for signature, digest, name, args, lang, edits, wrapper in (RULES if forward else reversed(RULES)):
            candidate_sig = "public." + name + signature[signature.index("("):-1] + "," + ROW + ")"
            cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure",
                        [signature if forward else candidate_sig])
            body, = cur.fetchone()
            converted = body
            for old, new in (edits if forward else reversed(edits)):
                if not forward:
                    old, new = new, old
                if converted.count(old) != 1:
                    raise RuntimeError("Unexpected law rule while converting " + signature)
                converted = converted.replace(old, new)
            original = body if forward else converted
            if sha256(original.encode()).hexdigest() != digest:
                raise RuntimeError("The installed law rule differs from the reviewed rule " + signature)
            if forward:
                cur.execute(f"CREATE FUNCTION public.{name}({args}) RETURNS jsonb LANGUAGE {lang} STABLE AS $law$"
                            + converted + "$law$")
                swap(cur, signature, original, wrapper)
            else:
                swap(cur, signature, wrapper, original)
                cur.execute("DROP FUNCTION " + candidate_sig)


def install(apps, schema_editor):
    change(schema_editor, True)


def uninstall(apps, schema_editor):
    change(schema_editor, False)


SQL = """
-- Use the same predicate for early advice, preflight and commit. The relation fences
-- cover inserts into initially empty nomination/locator sets, including legacy writers.
CREATE FUNCTION public.c500_lock_law_inputs() RETURNS void LANGUAGE plpgsql AS $$
BEGIN
 LOCK TABLE public.core_contextualroleassignment,public.core_contextualroleassignmentstateevent,
   public.core_organismroledefinitionprovision,public.core_lawprovisionlocator IN SHARE MODE;
END $$;

CREATE FUNCTION public.c500_pending_words(p_binding uuid,p_words text,p_cut timestamptz,p_known timestamptz)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE b public.core_organismlawbinding; v public.core_libraryresourceversion;
BEGIN
 SELECT * INTO STRICT b FROM public.core_organismlawbinding WHERE binding_uuid=p_binding;
 PERFORM public.c500_lock_law_inputs();
 SELECT * INTO STRICT v FROM public.core_libraryresourceversion WHERE id=b.version_id;
 v.predecessor_id:=v.id; v.id:=-1; v.version_number:=v.version_number+1; v.content:=p_words;
 RETURN public.c500_pending_version(b.organism_id,false,b.version_id,v.id,b.law_class,'POLICY',
    b.consequence_class,b.consequence_class,p_cut,p_known,b.binding_uuid,v);
END $$;

CREATE FUNCTION public.c500_early_nomination() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE bind uuid; words text; at_ timestamptz:=public.intevia_clock_statement(); p jsonb;
BEGIN
 IF TG_TABLE_NAME='core_c500bundle' THEN
   SELECT h.binding_id,h.wording INTO STRICT bind,words FROM public.core_heldpolicyproposal h
     WHERE h.request_uuid=NEW.policy_signature;
 ELSE
   SELECT public.c500_claim_plan(NEW.thread_uuid,m.mandate) INTO p FROM public.c500_mandate_source m
     WHERE m.thread_uuid=NEW.thread_uuid AND m.mandate=NEW.request->'attachment';
   IF p IS NULL THEN RETURN NEW; END IF;
   bind:=(p->>'binding')::uuid; words:=p->>'wording';
 END IF;
 IF jsonb_array_length(public.c500_pending_words(bind,words,at_,at_)->'nominations')>0 THEN
    PERFORM public.cq_refuse('C500_NOMINATION');
 END IF;
 RETURN NEW;
END $$;
-- After the existing input trigger has checked authority and the exact mandate.
CREATE TRIGGER zz_c500_early_nomination BEFORE INSERT ON public.core_c500bundle FOR EACH ROW
 EXECUTE FUNCTION public.c500_early_nomination();
CREATE TRIGGER zz_c500_early_nomination BEFORE INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation='INITIATE' AND NEW.request#>>'{attachment,kind}' IN ('PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT'))
 EXECUTE FUNCTION public.c500_early_nomination();

CREATE FUNCTION public.c500_law_plan(p_ballot uuid,p_result uuid,p_actor bigint,p_epoch bigint,p_version bigint,
 p_cut timestamptz,p_known timestamptz,p_published boolean DEFAULT false,p_own_event bigint DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE lib jsonb; frozen jsonb; signature jsonb; b public.core_organismlawbinding; v public.core_libraryresourceversion;
 ballot public.core_cqact; lo public.core_livingorganism; ref text; spec jsonb; law jsonb; own_binding public.core_organismlawbinding;
BEGIN
 lib:=public.c500_library_plan(p_ballot,p_result,p_actor,p_epoch,p_cut,p_known,CASE WHEN p_published THEN p_version END);
 IF lib ? 'reason' THEN RETURN lib; END IF;
 IF p_version IS NULL OR p_version<=0 OR (NOT p_published AND EXISTS(
   SELECT FROM public.core_libraryresourceversion WHERE id=p_version)) THEN
   RETURN jsonb_build_object('row','04','reason','The reserved successor identity is unavailable.'); END IF;
 SELECT * INTO STRICT ballot FROM public.core_cqact WHERE act_uuid=p_ballot;
 SELECT * INTO STRICT lo FROM public.core_livingorganism WHERE id=ballot.organism_id;
 frozen:=public.c500_ballot_instrument(p_ballot); signature:=public.c500_claim_plan(ballot.thread_uuid,frozen);
 SELECT * INTO STRICT b FROM public.core_organismlawbinding WHERE binding_uuid=(lib->>'binding')::uuid FOR UPDATE;
 SELECT resource_id INTO STRICT ref FROM public.core_libraryresource WHERE id=b.resource_id;
 IF p_own_event IS NOT NULL THEN
    SELECT successor.* INTO own_binding FROM public.core_organismlawbinding successor
    JOIN public.core_organismlawending close_ ON close_.binding_id=b.binding_uuid
     AND close_.successor_id=successor.binding_uuid AND close_.end_event_id=successor.adoption_event_id
    JOIN public.core_livingorganismevent ev ON ev.id=successor.adoption_event_id
    JOIN public.core_cqact impl ON impl.act_uuid=ev.event_uuid AND impl.organism_id=ev.living_organism_id
    WHERE p_published AND successor.binding_uuid=p_result AND successor.predecessor_id=b.binding_uuid
    AND successor.adoption_event_id=p_own_event AND successor.version_id=p_version AND successor.organism_id=lo.id
    AND ev.effective_at=p_cut AND successor.in_force_from=p_cut AND b.in_force_until=p_cut
    AND impl.operation='IMPLEMENT' AND impl.request->>'result'=p_result::text AND impl.execution_xid=pg_current_xact_id()
    AND impl.facts#>>'{domain_plan,version}'=p_version::text AND public.cq_event_matches(ev)
    AND close_.end_kind='SUPERSEDED' AND close_.decision_route='CQ_GOVERNANCE_CIRCLE';
    IF NOT FOUND THEN RETURN jsonb_build_object('row','09','reason','The adopted version has a different recorded cause.'); END IF;
 END IF;
 IF b.in_force_from>=p_cut OR (b.in_force_until IS NOT NULL AND p_own_event IS NULL)
 OR EXISTS(SELECT FROM public.core_organismlawending e WHERE e.binding_id=b.binding_uuid AND e.end_event_id IS DISTINCT FROM p_own_event)
 OR EXISTS(SELECT FROM public.core_organismlawbinding x WHERE x.adoption_event_id IS DISTINCT FROM p_own_event
   AND (x.binding_uuid=p_result OR x.predecessor_id=b.binding_uuid OR (x.resource_id=b.resource_id
       AND x.binding_uuid<>b.binding_uuid AND (x.scope_kind='PLATFORM' OR x.scope_key=b.scope_key)
       AND (x.in_force_until IS NULL OR x.in_force_until>p_cut))))
 OR EXISTS(SELECT FROM public.core_cqact impl JOIN public.core_cqact initial ON initial.thread_uuid=impl.thread_uuid
    AND initial.operation='INITIATE' WHERE impl.operation='IMPLEMENT' AND impl.facts#>>'{domain_plan,domain}'='LAW'
    AND initial.request#>>'{attachment,spec,proposal}'=p_result::text)
 THEN RETURN jsonb_build_object('row','09','reason','The effective dates or successor conflict with a recorded law.'); END IF;
 spec:=jsonb_build_object('organism',lo.organism_id,'resource',ref,'proposal',p_result,'law_class','POLICY',
   'operation','ADOPT','intent','ADOPT','version',(lib->>'ordinal')::integer,'predecessor',b.binding_uuid,
   'scope','LIVING_ORGANISM','consequence_class',b.consequence_class,'reserves_bylaws',false,'requested_route','CQ_GOVERNANCE_CIRCLE');
 PERFORM public.c500_lock_law_inputs();
 PERFORM public.l_lock_dependencies(spec,lo.id,p_actor);
 IF p_published THEN
    law:=public.cq3_law_assess(spec,p_actor,ballot.board_uuid,p_cut,p_known,p_own_event);
 ELSE
    v.resource_id:=b.resource_id; v.id:=p_version; v.predecessor_id:=b.version_id;
    v.version_number:=(lib->>'ordinal')::integer; v.content:=signature->>'wording'; v.created_by_id:=p_actor; v.created_at:=p_cut;
    law:=public.c500_assess_version(spec,p_actor,ballot.board_uuid,p_cut,p_known,NULL,v);
 END IF;
 IF law ? 'reason' THEN RETURN law||jsonb_build_object('row',CASE WHEN law ? 'affected' THEN '08' ELSE '07' END); END IF;
 IF law->>'route' IS DISTINCT FROM 'CQ_GOVERNANCE_CIRCLE' OR law->'open_prior'<>'true'::jsonb THEN
    RETURN jsonb_build_object('row','07','reason','This Board cannot adopt the proposed Policy.'); END IF;
 -- An instrument carrying a separately governed transfer/committee formation is outside the local revision route.
 IF public.elect_document(signature->>'wording') ?| ARRAY['authority_transfer','committee','committee_adoption'] THEN
    RETURN jsonb_build_object('row','07','reason','Use the governed route for this change of authority.'); END IF;
 IF p_own_event IS NOT NULL AND public.l_adoption_facts(own_binding) IS DISTINCT FROM law->'effect' THEN
    RETURN jsonb_build_object('row','09','reason','The stored binding differs from the voted effect.'); END IF;
 RETURN lib||jsonb_build_object('version',p_version,'law',law);
END $$;
"""

REVERSE = """
DROP TRIGGER zz_c500_early_nomination ON public.core_cqact;
DROP TRIGGER zz_c500_early_nomination ON public.core_c500bundle;
DROP FUNCTION public.c500_early_nomination(),public.c500_pending_words(uuid,text,timestamptz,timestamptz),
 public.c500_lock_law_inputs(),public.c500_law_plan(uuid,uuid,bigint,bigint,bigint,timestamptz,timestamptz,boolean,bigint);
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0130_prospective_library")]
    operations = [migrations.RunPython(install, uninstall), migrations.RunSQL(SQL, REVERSE)]
