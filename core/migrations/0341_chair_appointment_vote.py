"""Direction 489. A carried Board vote composes END of one exact Chair appointment.
Forward only; two empty record tables, no existing row rewrite.
"""
from django.db import migrations

SQL = r"""
CREATE TABLE public.core_chairappointmentvote (
 thread_uuid uuid PRIMARY KEY REFERENCES public.core_discthread(thread_uuid),
 assignment_id bigint NOT NULL REFERENCES public.core_contextualroleassignment(id),
 head_id bigint NOT NULL REFERENCES public.core_contextualroleassignmentstateevent(id),
 version_uuid uuid NOT NULL UNIQUE REFERENCES public.core_discpostversion(version_uuid)
);
CREATE INDEX chair_appointment_vote_target ON public.core_chairappointmentvote(assignment_id);

CREATE TABLE public.core_chairappointmentdecision (
 result_uuid uuid PRIMARY KEY REFERENCES public.core_cqact(act_uuid),
 thread_uuid uuid NOT NULL REFERENCES public.core_chairappointmentvote(thread_uuid),
 outcome text NOT NULL CHECK(outcome IN ('ENDED','UNCHANGED','APPOINTMENT_CHANGED','CONSTITUTION_UNRESOLVED','WORDS_CHANGED'))
);

-- The existing checked facts do not encode a removal route. Do not infer silence
-- from a keyword search or use a Discussion rule in place of constitutional law.
CREATE FUNCTION public.chair_end_default(p_lo bigint,p_cut timestamptz) RETURNS boolean
LANGUAGE sql STABLE AS $$
 -- Only an approved copy is the organisation's checked constitution. A copy that its founder has opened and
 -- not approved is one person's draft: it must not stop the Board's vote, or undo one that carried (direction 497).
 SELECT NOT EXISTS(SELECT FROM public.core_constitutionimport r WHERE r.living_organism_id=p_lo
   AND r.approved_at IS NOT NULL)
 AND NOT EXISTS(
   SELECT FROM public.core_livingorganism lo
   CROSS JOIN LATERAL public.l_laws_at(lo.organism_id,p_cut,p_cut) law
   JOIN public.core_libraryresourceversion v ON v.id=law.version
   CROSS JOIN LATERAL (SELECT public.elect_document(v.content) AS doc) parsed
   WHERE lo.id=p_lo AND NOT law.inherited AND law.scope='LO:'||lo.organism_id AND law.class_name='ARTICLE'
   -- Only the already implemented, closed structured Board-size object can be
   -- known not to contain a removal rule. All free text and other fields refuse.
   AND NOT coalesce(CASE WHEN jsonb_typeof(doc)='object' AND jsonb_typeof(doc->'board_makeup')='object'
       THEN doc-'board_makeup'='{}'::jsonb
        AND (doc->'board_makeup')-'minimum'-'maximum'='{}'::jsonb
        AND jsonb_typeof(doc->'board_makeup'->'minimum')='number'
        AND (NOT (doc->'board_makeup' ? 'maximum') OR jsonb_typeof(doc->'board_makeup'->'maximum')='number')
       ELSE false END,false)
 )
$$;

CREATE FUNCTION public.chair_end_words(p_assignment bigint) RETURNS text LANGUAGE sql STABLE AS $$
 SELECT 'End the appointment as Chair of '||
   CASE WHEN EXISTS(SELECT FROM public.core_identityresolutionsevered s WHERE s.identity_id=m.identity_id)
     THEN 'Former member' ELSE coalesce((SELECT nullif(btrim(n.display_name),'')
       FROM public.core_identityresolution n WHERE n.identity_id=m.identity_id),'Member') END||
   '. Their trustee seat and membership stay as they are.'||
   E'\n\nAppointment reference: '||a.assignment_uuid::text||'.'
 FROM public.core_contextualroleassignment a JOIN public.core_organismmembership m ON m.id=a.membership_id
 WHERE a.id=p_assignment
$$;

CREATE FUNCTION public.chair_end_subject_input() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE cut timestamptz:=public.intevia_clock_statement();
BEGIN
 IF NOT EXISTS(
   SELECT FROM public.core_discthread t
   JOIN public.core_discpostact born ON born.act_uuid=t.creation_act
   JOIN public.core_discboard b ON b.board_uuid=born.board_uuid
   JOIN public.core_circle c ON c.id=b.circle_id AND c.kind='GOVERNANCE' AND c.parent_organism_id=b.organism_id
   JOIN public.core_discpost p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
   JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid AND v.version_number=1
   JOIN public.core_contextualroleassignment a ON a.id=NEW.assignment_id AND a.head_state_event_id=NEW.head_id
   JOIN public.core_contextualroleassignmentstateevent h ON h.id=NEW.head_id AND h.assignment_id=a.id
   JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id AND d.living_organism_id=b.organism_id
   JOIN public.core_organismmembership m ON m.id=a.membership_id AND m.living_organism_id=b.organism_id
   WHERE t.thread_uuid=NEW.thread_uuid AND t.topic_type='SUGGESTION' AND t.title='End an appointment as Chair'
     AND NOT EXISTS(SELECT FROM public.core_cqact q WHERE q.thread_uuid=t.thread_uuid)
     AND born.operation='START' AND born.execution_xid=pg_current_xact_id()
     AND v.version_uuid=NEW.version_uuid AND v.body_fingerprint=(
       SELECT CASE WHEN k.fingerprint_key IS NULL THEN public.discp_body_fingerprint(public.chair_end_words(a.id))
         ELSE public.discp_body_fingerprint(k.fingerprint_key,public.chair_end_words(a.id)) END
       FROM public.core_discbody k WHERE k.version_uuid=v.version_uuid)
     AND a.circle_id IS NULL AND d.code='CHAIR' AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM'
     AND h.resulting_state='ACTIVE' AND public.elect_office_effective(a.id,cut,cut)
     AND c.state='ACTIVE' AND public.disc_member_state(b.organism_id,born.actor_id,cut)='ACTIVE'
     AND public.disc_board_place_ok(b.organism_id,c.id,born.actor_id,cut)
     AND public.chair_end_default(b.organism_id,cut)
 ) THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 RETURN NEW;
END $$;

CREATE FUNCTION public.chair_end_no_edit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.operation='EDIT' AND EXISTS(SELECT FROM public.core_chairappointmentvote s
   JOIN public.core_discpost p ON p.thread_uuid=s.thread_uuid AND p.post_number=1
   WHERE s.thread_uuid::text=NEW.payload->>'thread' AND p.post_uuid::text=NEW.payload->>'post')
 THEN PERFORM public.cq_refuse('VOTE_WORDS'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER chair_end_no_edit BEFORE INSERT ON public.core_discpostact
 FOR EACH ROW EXECUTE FUNCTION public.chair_end_no_edit();

CREATE FUNCTION public.chair_end_subject_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM public.core_cqact a JOIN public.core_discthread t ON t.thread_uuid=a.thread_uuid
   JOIN public.core_discpostact b ON b.act_uuid=t.creation_act
   WHERE a.thread_uuid=NEW.thread_uuid AND a.operation='INITIATE' AND a.actor_id=b.actor_id
   AND a.execution_xid=pg_current_xact_id() AND a.request->>'version'=NEW.version_uuid::text
   AND NOT (a.request ? 'attachment') AND NOT (a.request ? 'referral_result'))
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 RETURN NULL;
END $$;

CREATE TRIGGER chair_end_subject_input BEFORE INSERT ON public.core_chairappointmentvote
 FOR EACH ROW EXECUTE FUNCTION public.chair_end_subject_input();
CREATE CONSTRAINT TRIGGER chair_end_subject_complete AFTER INSERT ON public.core_chairappointmentvote
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.chair_end_subject_complete();
CREATE TRIGGER chair_end_subject_immutable BEFORE UPDATE OR DELETE ON public.core_chairappointmentvote
 FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER chair_end_subject_no_truncate BEFORE TRUNCATE ON public.core_chairappointmentvote
 FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

-- Bind the proposed END to its result, exact original version, target head, current
-- constitution and effective appointment. The result has already been counted by
-- the normal Board rules. This function grants nothing on its own.
CREATE FUNCTION public.chair_end_result_source(p_result uuid,p_assignment bigint,p_head bigint,
 p_actor bigint,p_basis bigint,p_decision text,p_cut timestamptz,p_received timestamptz,p_payload text)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(
   SELECT FROM public.core_cqact r
   JOIN public.core_chairappointmentvote s ON s.thread_uuid=r.thread_uuid
   JOIN public.core_discpostversion v ON v.version_uuid=s.version_uuid
   JOIN public.core_discboard b ON b.board_uuid=r.board_uuid AND b.organism_id=r.organism_id
   JOIN public.core_circle c ON c.id=b.circle_id AND c.kind='GOVERNANCE' AND c.parent_organism_id=r.organism_id
   JOIN public.core_contextualroleassignment a ON a.id=s.assignment_id AND a.head_state_event_id=s.head_id
   JOIN public.core_contextualroleassignmentstateevent h ON h.id=s.head_id AND h.assignment_id=a.id
   JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id AND d.living_organism_id=r.organism_id
   JOIN public.core_organismmembership m ON m.id=a.membership_id AND m.living_organism_id=r.organism_id
   JOIN public.core_livingorganism lo ON lo.id=r.organism_id
   WHERE r.act_uuid=p_result AND r.operation='SETTLE' AND r.execution_xid=pg_current_xact_id()
    AND pg_trigger_depth()>0
    AND r.facts->'count'->>'kind'='QUALIFIED' AND r.facts->>'event_kind'='DECISION'
    AND r.facts->>'version'=s.version_uuid::text
    AND EXISTS(SELECT FROM public.core_cqact i WHERE i.thread_uuid=r.thread_uuid AND i.operation='INITIATE'
      AND i.request->>'version'=s.version_uuid::text AND NOT (i.request ? 'attachment') AND NOT (i.request ? 'referral_result'))
    AND r.facts->>'wording_fingerprint'=v.body_fingerprint
    AND r.actor_id=p_actor AND lo.founding_authority_basis_id=p_basis
    AND public.disc_decision(r.authority_source,r.fingerprint)=p_decision
    AND r.effective_at=p_cut AND r.received_at=p_received AND r.fingerprint=p_payload
    AND a.id=p_assignment AND h.id=p_head AND h.resulting_state='ACTIVE'
    AND d.code='CHAIR' AND d.scope='LIVING_ORGANISM' AND d.kind='BOARD_OFFICE' AND a.circle_id IS NULL
    AND public.elect_office_effective(a.id,p_cut,p_cut) AND public.chair_end_default(r.organism_id,p_cut)
 )
$$;

CREATE FUNCTION public.chair_end_decision_input() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM public.core_cqact r
     JOIN public.core_chairappointmentvote s ON s.thread_uuid=r.thread_uuid
     WHERE r.act_uuid=NEW.result_uuid AND r.thread_uuid=NEW.thread_uuid AND r.operation='SETTLE'
     AND r.execution_xid=pg_current_xact_id() AND pg_trigger_depth()>1)
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 IF NEW.outcome='ENDED' AND NOT EXISTS(SELECT FROM public.core_contextualroleassignmentstateevent e
     JOIN public.core_chairappointmentvote s ON s.assignment_id=e.assignment_id
     WHERE s.thread_uuid=NEW.thread_uuid AND e.event_uuid=NEW.result_uuid AND e.action='END'
     AND e.evidence_reference='chair-end-vote:'||NEW.result_uuid)
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER chair_end_decision_input BEFORE INSERT ON public.core_chairappointmentdecision
 FOR EACH ROW EXECUTE FUNCTION public.chair_end_decision_input();
CREATE TRIGGER chair_end_decision_immutable BEFORE UPDATE OR DELETE ON public.core_chairappointmentdecision
 FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER chair_end_decision_no_truncate BEFORE TRUNCATE ON public.core_chairappointmentdecision
 FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE FUNCTION public.chair_end_result() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE s public.core_chairappointmentvote; a public.core_contextualroleassignment;
 h public.core_contextualroleassignmentstateevent; lo public.core_livingorganism;
 ref text; marker text; disposition text; cut timestamptz:=NEW.effective_at;
BEGIN
 SELECT * INTO s FROM public.core_chairappointmentvote WHERE thread_uuid=NEW.thread_uuid;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT * INTO STRICT lo FROM public.core_livingorganism WHERE id=NEW.organism_id;
 PERFORM public.s015_lock_organisms(ARRAY[lo.organism_id]);
 SELECT * INTO STRICT a FROM public.core_contextualroleassignment WHERE id=s.assignment_id FOR UPDATE;
 SELECT * INTO STRICT h FROM public.core_contextualroleassignmentstateevent WHERE id=s.head_id;
 IF NEW.facts->'count'->>'kind' IS DISTINCT FROM 'QUALIFIED' THEN disposition:='UNCHANGED';
 ELSIF NEW.facts->>'version' IS DISTINCT FROM s.version_uuid::text OR
    NEW.facts->>'wording_fingerprint' IS DISTINCT FROM
      (SELECT v.body_fingerprint FROM public.core_discpostversion v WHERE v.version_uuid=s.version_uuid)
 THEN disposition:='WORDS_CHANGED';
 ELSIF NOT public.chair_end_default(lo.id,cut) THEN disposition:='CONSTITUTION_UNRESOLVED';
 ELSIF a.head_state_event_id IS DISTINCT FROM s.head_id OR NOT public.elect_office_effective(a.id,cut,cut)
 THEN disposition:='APPOINTMENT_CHANGED';
 ELSE
   ref:=public.disc_decision(NEW.authority_source,NEW.fingerprint);
   marker:='chair-end-vote:'||NEW.act_uuid;
   IF NOT public.chair_end_result_source(NEW.act_uuid,a.id,h.id,NEW.actor_id,lo.founding_authority_basis_id,
      ref,cut,NEW.received_at,NEW.fingerprint) THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
   PERFORM public.s015_append_event('core_contextualroleassignment',a.id,'END','ENDED',cut,
     NEW.received_at,NEW.received_at,NEW.actor_id,lo.founding_authority_basis_id,ref,marker,marker,
     NEW.fingerprint,'{}',NULL,NEW.act_uuid,h.id,h.sequence::integer,NULL,marker,marker);
   PERFORM public.s015_refresh_governed_cache('core_contextualroleassignment',a.id,cut,NULL);
   disposition:='ENDED';
 END IF;
 INSERT INTO public.core_chairappointmentdecision VALUES(NEW.act_uuid,s.thread_uuid,disposition);
 RETURN NULL;
END $$;
CREATE TRIGGER zz_chair_end_result AFTER INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation='SETTLE') EXECUTE FUNCTION public.chair_end_result();
"""

# Both the shared writer AND independent office input guard must bind the
# composed END to its qualified, same-transaction result. Verify the live
# installed function anchor exactly once; retain ownership and all other code.
WRITER_ANCHOR = " ELSIF token='core_contextualroleassignment' AND starts_with(command_rule,'c108-stand-down:') THEN"
WRITER_BRANCH = """ ELSIF token='core_contextualroleassignment' AND starts_with(command_rule,'chair-end-vote:') THEN
    IF NOT is_command OR action_name IS DISTINCT FROM 'END' OR outcome IS DISTINCT FROM 'ENDED'
       OR deadline IS NOT NULL OR access_epoch IS NOT NULL OR occurred IS DISTINCT FROM received
       OR command_rule IS DISTINCT FROM 'chair-end-vote:'||command_event
       OR evidence IS DISTINCT FROM command_rule OR command_key IS DISTINCT FROM command_rule
       OR request_key IS DISTINCT FROM command_rule
       OR NOT public.chair_end_result_source(command_event,anchor,supplied_head,actor,basis,
           decision,at_time,received,payload)
    THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
"""
GUARD_ANCHOR = "    IF starts_with(NEW.evidence_reference,'c108-stand-down:') THEN"
GUARD_BRANCH = """    IF starts_with(NEW.evidence_reference,'chair-end-vote:') THEN
      IF NEW.action IS DISTINCT FROM 'END' OR NEW.prior_state IS DISTINCT FROM 'ACTIVE'
       OR NEW.resulting_state IS DISTINCT FROM 'ENDED' OR NEW.actor_state IS DISTINCT FROM 'NONE'
       OR NEW.actor_id IS NOT NULL OR NEW.actor_access_epoch IS NOT NULL
       OR NEW.actor_capacity IS DISTINCT FROM 'NA_NO_PARTY' OR NEW.entry_mode IS DISTINCT FROM 'COMPOSED'
       OR NEW.composing_rule_state IS DISTINCT FROM 'REFERENCE' OR NEW.composer_state IS DISTINCT FROM 'REFERENCE'
       OR NEW.composer_identity_id IS DISTINCT FROM NEW.enterer_identity_id
       OR NEW.effective_until IS NOT NULL OR NEW.effective_until_state IS DISTINCT FROM 'NONE'
       OR NEW.occurred_at IS DISTINCT FROM NEW.received_at
       OR NEW.evidence_reference IS DISTINCT FROM 'chair-end-vote:'||NEW.event_uuid
       OR NEW.composing_rule_reference IS DISTINCT FROM NEW.evidence_reference
       OR NEW.request_reference IS DISTINCT FROM NEW.evidence_reference OR NEW.idempotency_key IS DISTINCT FROM NEW.evidence_reference
       OR NOT public.chair_end_result_source(NEW.event_uuid,NEW.assignment_id,NEW.predecessor_id,
          NEW.enterer_identity_id,NEW.authority_basis_id,NEW.authority_decision_reference,
          NEW.effective_at,NEW.received_at,NEW.payload_fingerprint)
      THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
      RETURN NEW;
    END IF;
"""

def install(apps, schema_editor):
    schema_editor.execute(SQL)
    signatures = (
        ("public.s015_append_event(text,bigint,text,text,timestamptz,timestamptz,timestamptz,bigint,bigint,text,text,text,text,jsonb,timestamptz,uuid,bigint,integer,bigint,text,text)",
         WRITER_ANCHOR, WRITER_BRANCH),
        ("public.s2b_guard_office_attribution()", GUARD_ANCHOR, GUARD_BRANCH),
    )
    with schema_editor.connection.cursor() as cursor:
        for signature, anchor, branch in signatures:
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
            definition = cursor.fetchone()[0]
            if definition.count(anchor) != 1:
                raise RuntimeError("Direction 489: installed office writer/guard anchor differs")
            cursor.execute(definition.replace(anchor, branch + anchor, 1))


class Migration(migrations.Migration):
    dependencies = [("core", "0336_discussion_body_grammar")]
    operations = [migrations.RunPython(install)]
