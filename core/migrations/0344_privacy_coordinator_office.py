"""Direction 501: a root-only, recorded Privacy Coordinator handover.

No rewrite of existing rows. The founding appointment stays the first act.
"""
from django.db import migrations

SQL = r"""
CREATE TABLE public.core_privacyofficeact (
 ordinal bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
 act_uuid uuid PRIMARY KEY,
 root_id bigint NOT NULL REFERENCES public.core_livingorganism(id),
 operation text NOT NULL CHECK(operation IN ('PROPOSE','ACCEPT','DECLINE','TAKE_BACK','RESIGN','MEMBERSHIP_END','ACCOUNT_CLOSE')),
 actor_id bigint NOT NULL REFERENCES public.core_identity(id),
 actor_epoch bigint NOT NULL,
 holder_id bigint NOT NULL REFERENCES public.core_contextualroleassignment(id),
 head_id bigint NOT NULL REFERENCES public.core_contextualroleassignmentstateevent(id),
 nominee_id bigint REFERENCES public.core_organismmembership(id),
 revision uuid REFERENCES public.core_privacyofficeact(act_uuid),
 proposal_id uuid REFERENCES public.core_privacyofficeact(act_uuid),
 at_time timestamptz NOT NULL,
 effective_at timestamptz NOT NULL,
 occurred_at timestamptz NOT NULL,
 received_at timestamptz NOT NULL,
 execution_xid xid8 NOT NULL DEFAULT pg_current_xact_id(),
 source_ref text
);
CREATE UNIQUE INDEX privacy_501_one_answer ON public.core_privacyofficeact(proposal_id)
 WHERE operation IN ('ACCEPT','DECLINE','TAKE_BACK','RESIGN','MEMBERSHIP_END','ACCOUNT_CLOSE');
CREATE TABLE public.core_privacyofficeevent (
 event_uuid uuid PRIMARY KEY,
 act_uuid uuid NOT NULL REFERENCES public.core_privacyofficeact(act_uuid),
 assignment_id bigint NOT NULL REFERENCES public.core_contextualroleassignment(id),
 predecessor_id bigint REFERENCES public.core_contextualroleassignmentstateevent(id),
 action text NOT NULL CHECK(action IN ('PROPOSE','ASSIGN','END')),
 outcome text NOT NULL,
 payload text NOT NULL
);
CREATE FUNCTION public.privacy_501_record_owner() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF current_user<>(SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid=TG_RELID)
 THEN RAISE EXCEPTION 'PRIVACY_501_SOURCE' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER privacy_act_input BEFORE INSERT ON public.core_privacyofficeact
 FOR EACH ROW EXECUTE FUNCTION public.privacy_501_record_owner();
CREATE TRIGGER privacy_event_input BEFORE INSERT ON public.core_privacyofficeevent
 FOR EACH ROW EXECUTE FUNCTION public.privacy_501_record_owner();
CREATE TRIGGER privacy_act_immutable BEFORE UPDATE OR DELETE ON public.core_privacyofficeact
 FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER privacy_act_no_truncate BEFORE TRUNCATE ON public.core_privacyofficeact
 FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER privacy_event_immutable BEFORE UPDATE OR DELETE ON public.core_privacyofficeevent
 FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER privacy_event_no_truncate BEFORE TRUNCATE ON public.core_privacyofficeevent
 FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

-- One answer to a pending proposal. The office itself remains with its holder until acceptance.
CREATE FUNCTION public.privacy_501_pending(p_root bigint) RETURNS uuid LANGUAGE sql STABLE AS $$
 SELECT a.act_uuid FROM public.core_privacyofficeact a
 WHERE a.root_id=p_root AND a.operation='PROPOSE' AND NOT EXISTS
 (SELECT FROM public.core_privacyofficeact answer WHERE answer.proposal_id=a.act_uuid)
 ORDER BY a.ordinal DESC LIMIT 1
$$;
CREATE FUNCTION public.privacy_501_seats(p_root bigint,p_code text,p_cut timestamptz)
RETURNS TABLE(assignment_id bigint,head_id bigint,membership_id bigint,identity_id bigint)
LANGUAGE sql STABLE AS $$
 SELECT a.id,a.head_state_event_id,m.id,m.identity_id
 FROM public.core_livingorganism lo
 CROSS JOIN LATERAL public.c2_seat_facts(lo.id,p_cut,p_cut) f
 JOIN public.core_contextualroleassignment a ON a.id=f.assignment_id
 JOIN public.core_organismmembership m ON m.id=f.membership_id
 JOIN public.core_identity i ON i.id=m.identity_id
 WHERE lo.id=p_root AND lo.platform_root AND f.role_code=p_code
   AND f.role_scope='LIVING_ORGANISM' AND f.standing='QUALIFIED'
   AND a.circle_id IS NULL AND i.access_state='active'
$$;

-- Source checked by both the shared writer and the independent input guard.
-- Only the owner-owned writer below may create a source row.
CREATE FUNCTION public.privacy_501_source(p_event uuid,p_assignment bigint,p_head bigint,p_action text,
 p_outcome text,p_actor bigint,p_basis bigint,p_decision text,p_cut timestamptz,p_occurred timestamptz,p_received timestamptz,p_payload text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 SELECT EXISTS(
 SELECT FROM public.core_privacyofficeevent e JOIN public.core_privacyofficeact c ON c.act_uuid=e.act_uuid
 JOIN public.core_livingorganism lo ON lo.id=c.root_id AND lo.platform_root
 JOIN public.core_contextualroleassignment a ON a.id=e.assignment_id AND a.circle_id IS NULL
 JOIN public.core_organismmembership m ON m.id=a.membership_id AND m.living_organism_id=lo.id
 JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id AND d.living_organism_id=lo.id
 WHERE e.event_uuid=p_event AND e.assignment_id=p_assignment
 AND e.predecessor_id IS NOT DISTINCT FROM p_head AND a.head_state_event_id IS NOT DISTINCT FROM p_head
 AND e.action=p_action AND e.outcome=p_outcome AND c.actor_id=p_actor
 AND c.execution_xid=pg_current_xact_id() AND (c.effective_at,c.occurred_at,c.received_at)=(p_cut,p_occurred,p_received) AND e.payload=p_payload
 AND p_basis=lo.founding_authority_basis_id AND p_decision=public.disc_decision(jsonb_build_object('privacy_act',c.act_uuid),e.payload)
 AND d.code='INTEVIA_PRIVACY_COORDINATOR' AND d.scope='LIVING_ORGANISM'
 )
$$;

CREATE FUNCTION public.privacy_501_append(p_act uuid,p_assignment bigint,p_action text,p_outcome text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE c public.core_privacyofficeact; a public.core_contextualroleassignment;
 h public.core_contextualroleassignmentstateevent; ev uuid:=gen_random_uuid(); mark text; fp text; result bigint; basis bigint;
BEGIN
 SELECT * INTO STRICT c FROM public.core_privacyofficeact WHERE act_uuid=p_act AND execution_xid=pg_current_xact_id();
 SELECT * INTO STRICT a FROM public.core_contextualroleassignment WHERE id=p_assignment FOR UPDATE;
 SELECT * INTO h FROM public.core_contextualroleassignmentstateevent WHERE id=a.head_state_event_id;
 SELECT founding_authority_basis_id INTO STRICT basis FROM public.core_livingorganism WHERE id=c.root_id AND platform_root;
 mark:='privacy-501:'||ev;
 fp:=encode(sha256(convert_to(jsonb_build_array(c.act_uuid,ev,a.assignment_uuid,h.event_uuid,p_action,p_outcome,c.actor_id,c.effective_at,c.occurred_at,c.received_at)::text,'UTF8')),'hex');
 INSERT INTO public.core_privacyofficeevent VALUES(ev,p_act,a.id,h.id,p_action,p_outcome,fp);
 result:=public.s015_append_event('core_contextualroleassignment',a.id,p_action,p_outcome,c.effective_at,c.occurred_at,c.received_at,
  c.actor_id,basis,public.disc_decision(jsonb_build_object('privacy_act',c.act_uuid),fp),mark,mark,fp,'{}'::jsonb,NULL,ev,h.id,h.sequence::integer,NULL,mark,mark);
 PERFORM public.s015_refresh_governed_cache('core_contextualroleassignment',a.id,c.at_time,NULL);
 RETURN result;
END $$;

CREATE FUNCTION public.privacy_501_propose_anchor(p_act uuid,p_member bigint) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE c public.core_privacyofficeact; role_id bigint; a_id bigint; anchor uuid:=gen_random_uuid();
BEGIN
 SELECT * INTO STRICT c FROM public.core_privacyofficeact WHERE act_uuid=p_act AND execution_xid=pg_current_xact_id();
 SELECT d.id INTO STRICT role_id FROM public.core_organismroledefinition d
 WHERE d.living_organism_id=c.root_id AND d.active AND d.scope='LIVING_ORGANISM' AND d.code='INTEVIA_PRIVACY_COORDINATOR';
 INSERT INTO public.core_contextualroleassignment(assignment_uuid,membership_id,role_definition_id,circle_id,state,
  created_at,current_state_effective_at,state_known_at,state_source_event_set_fingerprint,head_state_event_id)
 VALUES(anchor,p_member,role_id,NULL,'PROPOSED',c.at_time,c.effective_at,c.received_at,
 public.s015_digest_envelope(public.s015_canonical_envelope('core_contextualroleassignment',anchor,'{}'::text[])),NULL)
 RETURNING id INTO a_id;
 PERFORM public.privacy_501_append(p_act,a_id,'PROPOSE','PROPOSED');
 RETURN a_id;
END $$;

CREATE FUNCTION public.privacy_501_conflict(p_actor bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.core_supportrequest r WHERE r.sender_id=p_actor
 AND r.kind='REMOVAL' AND r.status<>'CLOSED')
$$;

-- Internal one-command writer: root lock serializes both contenders and the automatic fallback.
-- Expected current head AND pending proposal are part of every command; exact replay is harmless.
CREATE FUNCTION public.privacy_501_act(p_key uuid,p_actor bigint,p_epoch bigint,p_operation text,
 p_holder bigint,p_head bigint,p_revision uuid,p_proposal uuid,p_nominee bigint,p_source text DEFAULT NULL,p_effective timestamptz DEFAULT NULL,p_occurred timestamptz DEFAULT NULL,p_received timestamptz DEFAULT NULL)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE root public.core_livingorganism; holder record; founder record; pending uuid;
 prior public.core_privacyofficeact; nomination public.core_privacyofficeact; nominee record;
 cut timestamptz; successor bigint; target bigint; founder_n integer; holder_n integer;
BEGIN
 SELECT * INTO STRICT root FROM public.core_livingorganism WHERE platform_root;
 PERFORM public.s015_lock_organisms(ARRAY[root.organism_id]);
 -- Every event is recorded at the time of its own statement, and may not be received after it. The website takes the
 -- root's lock in an earlier statement, so that this time is read once nobody else holds the office's record.
 cut:=public.intevia_clock_statement();
 SELECT * INTO prior FROM public.core_privacyofficeact WHERE act_uuid=p_key;
 IF FOUND THEN
   IF (prior.actor_id,prior.actor_epoch,prior.operation,prior.holder_id,prior.head_id,prior.revision,prior.proposal_id,
       prior.nominee_id,prior.source_ref) IS NOT DISTINCT FROM
      (p_actor,p_epoch,p_operation,p_holder,p_head,p_revision,p_proposal,p_nominee,p_source) THEN RETURN 'RECORDED'; END IF;
   RAISE EXCEPTION 'PRIVACY_501_CHANGED' USING ERRCODE='23514';
 END IF;
 IF NOT EXISTS(SELECT FROM public.core_identity i WHERE i.id=p_actor AND i.access_epoch=p_epoch AND i.access_state='active')
 THEN RAISE EXCEPTION 'PRIVACY_501_AUTHORITY' USING ERRCODE='23514'; END IF;
 SELECT count(*) INTO holder_n FROM public.privacy_501_seats(root.id,'INTEVIA_PRIVACY_COORDINATOR',cut);
 SELECT * INTO holder FROM public.privacy_501_seats(root.id,'INTEVIA_PRIVACY_COORDINATOR',cut);
 SELECT count(*) INTO founder_n FROM public.privacy_501_seats(root.id,'INTEVIA_FOUNDER_STEWARD',cut);
 SELECT * INTO founder FROM public.privacy_501_seats(root.id,'INTEVIA_FOUNDER_STEWARD',cut);
 pending:=public.privacy_501_pending(root.id);
 IF holder_n<>1 OR holder.assignment_id IS DISTINCT FROM p_holder OR holder.head_id IS DISTINCT FROM p_head
    OR pending IS DISTINCT FROM p_proposal
    OR p_revision IS DISTINCT FROM (SELECT act_uuid FROM public.core_privacyofficeact WHERE root_id=root.id ORDER BY ordinal DESC LIMIT 1) THEN RAISE EXCEPTION 'PRIVACY_501_CHANGED' USING ERRCODE='23514'; END IF;
 IF pending IS NOT NULL THEN SELECT * INTO STRICT nomination FROM public.core_privacyofficeact WHERE act_uuid=pending; END IF;
 IF p_operation IN ('PROPOSE','TAKE_BACK') THEN
   IF founder_n<>1 OR founder.identity_id IS DISTINCT FROM p_actor THEN RAISE EXCEPTION 'PRIVACY_501_AUTHORITY' USING ERRCODE='23514'; END IF;
 ELSIF p_operation IN ('ACCEPT','DECLINE') THEN
   IF pending IS NULL OR (p_operation='ACCEPT' AND founder_n<>1) THEN RAISE EXCEPTION 'PRIVACY_501_CHANGED' USING ERRCODE='23514'; END IF;
   IF NOT EXISTS(SELECT FROM public.core_organismmembership m WHERE m.id=nomination.nominee_id AND m.identity_id=p_actor
        AND m.living_organism_id=root.id) THEN RAISE EXCEPTION 'PRIVACY_501_AUTHORITY' USING ERRCODE='23514'; END IF;
 ELSIF p_operation IN ('RESIGN','MEMBERSHIP_END','ACCOUNT_CLOSE') THEN
   IF holder.identity_id IS DISTINCT FROM p_actor OR founder_n<>1 OR founder.identity_id=p_actor
   THEN RAISE EXCEPTION 'PRIVACY_501_NO_FOUNDER' USING ERRCODE='23514'; END IF;
 ELSE RAISE EXCEPTION 'PRIVACY_501_AUTHORITY' USING ERRCODE='23514';
 END IF;
 IF (p_operation IN ('MEMBERSHIP_END','ACCOUNT_CLOSE')) IS DISTINCT FROM (p_source IS NOT NULL)
    OR (p_operation<>'PROPOSE' AND p_nominee IS NOT NULL) THEN RAISE EXCEPTION 'PRIVACY_501_CHANGED' USING ERRCODE='23514'; END IF;
 IF p_operation='PROPOSE' THEN
   IF pending IS NOT NULL THEN RAISE EXCEPTION 'PRIVACY_501_CHANGED' USING ERRCODE='23514'; END IF;
   SELECT m.id,m.identity_id INTO nominee FROM public.core_organismmembership m JOIN public.core_identity i ON i.id=m.identity_id
   WHERE m.id=p_nominee AND m.living_organism_id=root.id AND i.access_state='active'
   AND public.s015_fold_effective_state('core_organismmembership',m.id,cut,cut)='ACTIVE';
   IF NOT FOUND OR nominee.identity_id IN (holder.identity_id,founder.identity_id) THEN RAISE EXCEPTION 'PRIVACY_501_NOMINEE' USING ERRCODE='23514'; END IF;
 ELSIF p_operation='ACCEPT' THEN
   IF NOT EXISTS(SELECT FROM public.core_organismmembership m WHERE m.id=nomination.nominee_id
         AND public.s015_fold_effective_state('core_organismmembership',m.id,cut,cut)='ACTIVE')
   THEN RAISE EXCEPTION 'PRIVACY_501_NOMINEE' USING ERRCODE='23514'; END IF;
   IF public.privacy_501_conflict(p_actor) THEN RAISE EXCEPTION 'PRIVACY_501_CONFLICT' USING ERRCODE='23514'; END IF;
 END IF;
 INSERT INTO public.core_privacyofficeact(act_uuid,root_id,operation,actor_id,actor_epoch,holder_id,head_id,
 nominee_id,revision,proposal_id,at_time,effective_at,occurred_at,received_at,source_ref) VALUES(p_key,root.id,p_operation,p_actor,p_epoch,p_holder,p_head,p_nominee,p_revision,p_proposal,cut,coalesce(p_effective,cut),coalesce(p_occurred,cut),coalesce(p_received,cut),p_source);
 IF p_operation='PROPOSE' THEN
   PERFORM public.privacy_501_propose_anchor(p_key,p_nominee);
 ELSIF p_operation='ACCEPT' THEN
   SELECT e.assignment_id INTO STRICT target FROM public.core_privacyofficeevent e WHERE e.act_uuid=pending AND e.action='PROPOSE';
   PERFORM public.privacy_501_append(p_key,holder.assignment_id,'END','ENDED');
   PERFORM public.privacy_501_append(p_key,target,'ASSIGN','ACTIVE');
 ELSIF p_operation IN ('TAKE_BACK','RESIGN','MEMBERSHIP_END','ACCOUNT_CLOSE') AND holder.identity_id<>founder.identity_id THEN
   PERFORM public.privacy_501_append(p_key,holder.assignment_id,'END','ENDED');
   successor:=public.privacy_501_propose_anchor(p_key,founder.membership_id);
   PERFORM public.privacy_501_append(p_key,successor,'ASSIGN','ACTIVE');
 ELSIF p_operation='TAKE_BACK' AND pending IS NULL THEN
   RAISE EXCEPTION 'PRIVACY_501_CHANGED' USING ERRCODE='23514';
 END IF;
 RETURN 'RECORDED';
END $$;

CREATE FUNCTION public.privacy_501_command(p_key uuid,p_actor bigint,p_epoch bigint,p_operation text,
 p_holder bigint,p_head bigint,p_revision uuid,p_proposal uuid,p_nominee bigint)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
BEGIN
 IF p_operation NOT IN ('PROPOSE','ACCEPT','DECLINE','TAKE_BACK','RESIGN') OR p_key IS NULL
 THEN RAISE EXCEPTION 'PRIVACY_501_AUTHORITY' USING ERRCODE='23514'; END IF;
 RETURN public.privacy_501_act(p_key,p_actor,p_epoch,p_operation,p_holder,p_head,p_revision,p_proposal,p_nominee,NULL);
END $$;

-- Before a current successor's membership or account is lost, record the two office changes
-- in the very transaction that changes that membership/account. Failure aborts the outer act.
CREATE FUNCTION public.privacy_501_fallback() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE root public.core_livingorganism; h record; f record; person bigint; epoch bigint; why text; ref text; cut timestamptz;
BEGIN
 IF TG_TABLE_NAME='core_identity' THEN
   IF OLD.access_state<>'active' OR NEW.access_state='active' THEN RETURN NEW; END IF;
   person:=OLD.id; epoch:=OLD.access_epoch; why:='ACCOUNT_CLOSE'; ref:='identity:'||OLD.identity_id||':'||NEW.access_epoch;
 ELSE
   IF NEW.resulting_state<>'ENDED' THEN RETURN NEW; END IF;
   SELECT m.identity_id,i.access_epoch INTO person,epoch FROM public.core_organismmembership m
     JOIN public.core_identity i ON i.id=m.identity_id JOIN public.core_livingorganism lo ON lo.id=m.living_organism_id
     WHERE m.id=NEW.membership_id AND lo.platform_root;
   IF NOT FOUND THEN RETURN NEW; END IF;
   why:='MEMBERSHIP_END'; ref:='membership-event:'||NEW.event_uuid;
 END IF;
 SELECT * INTO root FROM public.core_livingorganism WHERE platform_root;
 IF NOT FOUND THEN RETURN NEW; END IF;
 -- Only the holder, or the person named and not yet answered, can matter here. Everybody else passes without the
 -- root's lock: the database refuses that lock after a greater organisation's, and it would stop their own act (direction 504).
 IF NOT EXISTS(SELECT FROM public.privacy_501_seats(root.id,'INTEVIA_PRIVACY_COORDINATOR',public.intevia_clock_instant()) s
      WHERE s.identity_id=person)
   AND NOT EXISTS(SELECT FROM public.core_privacyofficeact p JOIN public.core_organismmembership m ON m.id=p.nominee_id
      WHERE p.act_uuid=public.privacy_501_pending(root.id) AND m.identity_id=person) THEN RETURN NEW; END IF;
 PERFORM public.s015_lock_organisms(ARRAY[root.organism_id]);
 cut:=public.intevia_clock_instant();
 SELECT * INTO h FROM public.privacy_501_seats(root.id,'INTEVIA_PRIVACY_COORDINATOR',cut) WHERE identity_id=person;
 IF NOT FOUND THEN RETURN NEW; END IF;
 SELECT * INTO f FROM public.privacy_501_seats(root.id,'INTEVIA_FOUNDER_STEWARD',cut);
 IF f.identity_id=person THEN RETURN NEW; END IF; -- No new rule for loss of the Founder & Steward.
 IF why='MEMBERSHIP_END' THEN
   IF h.membership_id IS DISTINCT FROM NEW.membership_id THEN RETURN NEW; END IF;
   IF NEW.effective_at>cut THEN RAISE EXCEPTION 'PRIVACY_501_CHANGED' USING ERRCODE='23514'; END IF;
   PERFORM public.privacy_501_act(gen_random_uuid(),person,epoch,why,h.assignment_id,h.head_id,
       (SELECT act_uuid FROM public.core_privacyofficeact WHERE root_id=root.id ORDER BY ordinal DESC LIMIT 1),
       public.privacy_501_pending(root.id),NULL,ref,
       NEW.effective_at,NEW.occurred_at,NEW.received_at);
 ELSE
   PERFORM public.privacy_501_act(gen_random_uuid(),person,epoch,why,h.assignment_id,h.head_id,
       (SELECT act_uuid FROM public.core_privacyofficeact WHERE root_id=root.id ORDER BY ordinal DESC LIMIT 1),
       public.privacy_501_pending(root.id),NULL,ref);
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER privacy_501_account_fallback BEFORE UPDATE OF access_state ON public.core_identity
 FOR EACH ROW EXECUTE FUNCTION public.privacy_501_fallback();
CREATE TRIGGER privacy_501_membership_fallback BEFORE INSERT ON public.core_organismmembershiptransition
 FOR EACH ROW EXECUTE FUNCTION public.privacy_501_fallback();

REVOKE ALL ON public.core_privacyofficeact,public.core_privacyofficeevent FROM PUBLIC;
REVOKE ALL ON FUNCTION public.privacy_501_append(uuid,bigint,text,text),public.privacy_501_propose_anchor(uuid,bigint),
 public.privacy_501_act(uuid,bigint,bigint,text,bigint,bigint,uuid,uuid,bigint,text,timestamptz,timestamptz,timestamptz),public.privacy_501_fallback() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.privacy_501_command(uuid,bigint,bigint,text,bigint,bigint,uuid,uuid,bigint) FROM PUBLIC;
DO $$ BEGIN
 IF EXISTS(SELECT FROM pg_roles WHERE rolname='intevia_web') THEN
  GRANT SELECT,INSERT,UPDATE,DELETE ON public.core_privacyofficeact,public.core_privacyofficeevent TO intevia_web;
  GRANT USAGE,UPDATE ON SEQUENCE public.core_privacyofficeact_ordinal_seq TO intevia_web;
  GRANT EXECUTE ON FUNCTION public.privacy_501_command(uuid,bigint,bigint,text,bigint,bigint,uuid,uuid,bigint) TO intevia_web;
 END IF;
END $$;
"""

WRITER_ANCHOR = " ELSIF token='core_contextualroleassignment' AND action_name IN ('PROPOSE','ASSIGN') THEN"
WRITER_BRANCH = """ ELSIF token='core_contextualroleassignment' AND starts_with(command_rule,'privacy-501:') THEN
    IF NOT is_command OR command_rule IS DISTINCT FROM 'privacy-501:'||command_event
       OR evidence IS DISTINCT FROM command_rule OR command_key IS DISTINCT FROM command_rule
       OR request_key IS DISTINCT FROM command_rule OR deadline IS NOT NULL OR access_epoch IS NOT NULL
       OR NOT public.privacy_501_source(command_event,anchor,supplied_head,action_name,outcome,actor,basis,decision,at_time,occurred,received,payload)
    THEN RAISE EXCEPTION 'PRIVACY_501_SOURCE' USING ERRCODE='23514'; END IF;
"""
GUARD_ANCHOR = "    IF starts_with(v_role_code, 'INTEVIA_') THEN"
GUARD_BRANCH = """    IF starts_with(NEW.evidence_reference,'privacy-501:') THEN
      IF NEW.actor_state IS DISTINCT FROM 'NONE' OR NEW.actor_id IS NOT NULL OR NEW.actor_access_epoch IS NOT NULL
       OR NEW.actor_capacity IS DISTINCT FROM 'NA_NO_PARTY' OR NEW.entry_mode IS DISTINCT FROM 'COMPOSED'
       OR NEW.composing_rule_state IS DISTINCT FROM 'REFERENCE' OR NEW.composer_state IS DISTINCT FROM 'REFERENCE'
       OR NEW.composer_identity_id IS DISTINCT FROM NEW.enterer_identity_id OR NEW.effective_until IS NOT NULL
       OR NEW.effective_until_state IS DISTINCT FROM (CASE WHEN NEW.action='PROPOSE' THEN 'NOT_ESTABLISHED' ELSE 'NONE' END)
       OR (NEW.action='PROPOSE' AND (NEW.prior_state IS NOT NULL OR NEW.resulting_state IS DISTINCT FROM 'PROPOSED'))
       OR (NEW.action='ASSIGN' AND (NEW.prior_state IS DISTINCT FROM 'PROPOSED' OR NEW.resulting_state IS DISTINCT FROM 'ACTIVE'))
       OR (NEW.action='END' AND (NEW.prior_state IS DISTINCT FROM 'ACTIVE' OR NEW.resulting_state IS DISTINCT FROM 'ENDED'))
       OR NEW.evidence_reference IS DISTINCT FROM 'privacy-501:'||NEW.event_uuid
       OR NEW.composing_rule_reference IS DISTINCT FROM NEW.evidence_reference
       OR NEW.request_reference IS DISTINCT FROM NEW.evidence_reference OR NEW.idempotency_key IS DISTINCT FROM NEW.evidence_reference
       OR NOT public.privacy_501_source(NEW.event_uuid,NEW.assignment_id,NEW.predecessor_id,NEW.action,
          NEW.resulting_state,NEW.enterer_identity_id,NEW.authority_basis_id,NEW.authority_decision_reference,
          NEW.effective_at,NEW.occurred_at,NEW.received_at,NEW.payload_fingerprint)
      THEN RAISE EXCEPTION 'PRIVACY_501_SOURCE' USING ERRCODE='23514'; END IF;
      RETURN NEW;
    END IF;
"""


def install(apps, schema_editor):
    schema_editor.execute(SQL)
    signatures = (
        ("public.s015_append_event(text,bigint,text,text,timestamptz,timestamptz,timestamptz,bigint,bigint,text,text,text,text,jsonb,timestamptz,uuid,bigint,integer,bigint,text,text)", WRITER_ANCHOR, WRITER_BRANCH),
        ("public.s2b_guard_office_attribution()", GUARD_ANCHOR, GUARD_BRANCH),
    )
    with schema_editor.connection.cursor() as cursor:
        for signature, anchor, branch in signatures:
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
            definition = cursor.fetchone()[0]
            if definition.count(anchor) != 1:
                raise RuntimeError("Direction 501: installed office writer/guard anchor differs")
            cursor.execute(definition.replace(anchor, branch + anchor, 1))


class Migration(migrations.Migration):
    dependencies = [("core", "0341_chair_appointment_vote")]
    operations = [migrations.RunPython(install)]
