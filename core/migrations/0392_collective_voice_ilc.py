from django.db import migrations


SQL = r"""
LOCK TABLE public.core_decisionreasons, public.core_decisionreasonsline, public.core_decisionlookagain
 IN SHARE ROW EXCLUSIVE MODE;

-- Reproduce collective_voice.record in its exact field order. Keep the surviving
-- mark only for a complete, recorded erasure. An incomplete set has no valid mark.
CREATE FUNCTION public.cv_mark(r public.core_decisionreasons, later boolean)
RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE fields text[] := ARRAY['DECIDED','WHY']; marks text; erased boolean; review date;
BEGIN
 IF r.tier='CRITICAL' THEN fields:=fields||ARRAY['SET_ASIDE','AGAIN_IF'];
 ELSIF r.tier<>'NORMAL' THEN RETURN NULL; END IF;
 SELECT EXISTS(SELECT FROM public.core_removedtext g WHERE g.kind='VOICE' AND g.version_uuid=r.id) INTO erased;
 SELECT string_agg(encode(sha256(convert_to(l.fingerprint_key||E'\n'||l.kind||E'\n'||l.words,'UTF8')),'hex'),
                   E'\n' ORDER BY array_position(fields,l.kind))
 INTO marks FROM public.core_decisionreasonsline l WHERE l.reasons_id=r.id
 HAVING count(*)=cardinality(fields) AND bool_and(l.kind=ANY(fields) AND
   CASE WHEN erased THEN l.words='' AND l.fingerprint_key IS NULL
        ELSE l.fingerprint_key IS NOT NULL AND l.fingerprint_key ~ '^[a-f0-9]{64}$' AND btrim(l.words)<>'' END);
 IF NOT FOUND OR r.fingerprint !~ '^[a-f0-9]{64}$' OR (NOT erased AND r.fingerprint IS DISTINCT FROM
    encode(sha256(convert_to(r.result_uuid::text||E'\n'||r.version::text||E'\n'||marks,'UTF8')),'hex'))
 THEN RETURN NULL; END IF;
 SELECT a.again_on INTO review FROM public.core_decisionlookagain a WHERE a.reasons_id=r.id AND a.result_uuid=r.result_uuid;
 RETURN encode(sha256(convert_to(jsonb_build_array('INTEVIA:VOICE:1',r.organism_id,r.circle_id,r.thread_uuid,
   r.result_uuid,r.id,r.request_uuid,r.version,r.previous_id,r.writer_id,r.standing,r.tier,
   to_char(r.recorded_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'),to_char(review,'YYYY-MM-DD'),
   r.fingerprint,later)::text,'UTF8')),'hex');
END $$;

CREATE FUNCTION public.cv_matches(r public.core_decisionreasons,e public.core_livingorganismevent)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT e.action='RECORD_VOICE' AND e.event_uuid=r.id AND e.living_organism_id=r.organism_id
 AND e.actor_state='LIVING_ORGANISM' AND e.actor_capacity='STANDING' AND e.actor_id IS NULL
 AND e.actor_access_epoch IS NULL AND e.entry_mode='TRANSPORT' AND e.prior_state=e.resulting_state AND e.sequence>1
 AND e.enterer_identity_id=r.writer_id AND e.authority_basis_id=(SELECT founding_authority_basis_id
     FROM public.core_livingorganism WHERE id=r.organism_id)
 AND e.authority_decision_reference=public.disc_decision(jsonb_build_object('standing',r.standing),e.payload_fingerprint)
 AND e.evidence_reference IN ('voice:'||r.id,'voice-later:'||r.id)
 AND e.request_reference='voice:'||r.id AND e.idempotency_key='voice:'||r.id
 AND e.occurred_at=e.received_at AND e.received_at=e.effective_at AND e.recorded_at=e.effective_at
 AND e.composing_rule_state='NA_TRANSPORT' AND e.composer_state='NA_TRANSPORT' AND e.effective_until_state='NONE'
 AND e.payload_fingerprint=public.cv_mark(r,e.evidence_reference='voice-later:'||r.id)
$$;

-- Extend the same institutional command branch as a vote, with its own gateway.
DO $$
DECLARE body text; needle text;
BEGIN
 body:=pg_get_functiondef('public.s015_append_event(text,bigint,text,text,timestamptz,timestamptz,timestamptz,bigint,bigint,text,text,text,text,jsonb,timestamptz,uuid,bigint,integer,bigint,text,text)'::regprocedure);
 needle:='action_name=''RECORD_CQ''';
 IF cardinality(string_to_array(body,needle))<>2 THEN RAISE EXCEPTION 'VOICE_WRITER'; END IF;
 EXECUTE replace(body,needle,'action_name IN (''RECORD_CQ'',''RECORD_VOICE'')');
 body:=pg_get_functiondef('public.s3fu_guard_gateway_effect()'::regprocedure);
 needle:='IF NEW.action=''RECORD_CQ'' THEN';
 IF cardinality(string_to_array(body,needle))<>2 THEN RAISE EXCEPTION 'VOICE_GATEWAY'; END IF;
 EXECUTE replace(body,needle,$branch$IF NEW.action='RECORD_VOICE' THEN
    IF NEW.effective_at IS DISTINCT FROM public.intevia_clock_statement() OR NOT EXISTS(
       SELECT FROM public.core_decisionreasons r WHERE r.id=NEW.event_uuid AND public.cv_matches(r,NEW)
         AND (r.execution_xid<>pg_current_xact_id())=(NEW.evidence_reference='voice-later:'||r.id))
    THEN RAISE EXCEPTION 'VOICE_PAIR' USING ERRCODE='23514'; END IF;
    RETURN NEW;
 END IF;
 $branch$||needle);
END $$;

CREATE FUNCTION public.cv_link(version_id uuid) RETURNS void LANGUAGE plpgsql AS $$
DECLARE r public.core_decisionreasons; lo public.core_livingorganism; h public.core_livingorganismevent;
 cut timestamptz:=public.intevia_clock_statement(); mark text; later boolean;
BEGIN
 SELECT * INTO STRICT r FROM public.core_decisionreasons WHERE id=version_id;
 later:=r.execution_xid<>pg_current_xact_id();
 mark:=public.cv_mark(r,later);
 IF mark IS NULL THEN RAISE EXCEPTION 'VOICE_LINES' USING ERRCODE='23514'; END IF;
 SELECT * INTO STRICT lo FROM public.core_livingorganism WHERE id=r.organism_id FOR UPDATE;
 SELECT * INTO STRICT h FROM public.core_livingorganismevent WHERE id=lo.head_event_id;
 PERFORM public.s015_append_event('core_livingorganism',lo.id,'RECORD_VOICE',
  public.s015_fold_effective_state('core_livingorganism',lo.id,cut,cut),cut,cut,cut,r.writer_id,
  lo.founding_authority_basis_id,public.disc_decision(jsonb_build_object('standing',r.standing),mark),
  (CASE WHEN later THEN 'voice-later:' ELSE 'voice:' END)||r.id,'voice:'||r.id,mark,'{}'::jsonb,
  NULL,r.id,h.id,h.sequence::integer,NULL::bigint,NULL::text,'voice:'||r.id);
END $$;

CREATE FUNCTION public.cv_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM public.core_livingorganismevent e WHERE e.event_uuid=NEW.id
               AND public.cv_matches(NEW,e) AND e.evidence_reference='voice:'||NEW.id)
 THEN RAISE EXCEPTION 'VOICE_INCOMPLETE' USING ERRCODE='23514'; END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER cv_complete AFTER INSERT ON public.core_decisionreasons
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.cv_complete();

-- The call belongs to the version. Its later answer is a separate fact.
CREATE FUNCTION public.cv_date_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' AND EXISTS(SELECT FROM public.core_decisionreasons r WHERE r.id=NEW.reasons_id
   AND r.result_uuid=NEW.result_uuid AND r.tier='CRITICAL' AND r.execution_xid=pg_current_xact_id()
   AND NOT EXISTS(SELECT FROM public.core_livingorganismevent e WHERE e.event_uuid=r.id)) THEN RETURN NEW;
 ELSIF TG_OP='UPDATE' AND (NEW.reasons_id,NEW.result_uuid,NEW.again_on)=(OLD.reasons_id,OLD.result_uuid,OLD.again_on)
 THEN RETURN NEW; END IF;
 RAISE EXCEPTION 'VOICE_DATE' USING ERRCODE='23514';
END $$;
CREATE TRIGGER cv_date_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_decisionlookagain
 FOR EACH ROW EXECUTE FUNCTION public.cv_date_guard();

-- Expose only the organisations with a mismatch, never any line or key.
CREATE FUNCTION public.cv_stamp_faults() RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER
 SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT DISTINCT lo.organism_id
 FROM public.core_decisionreasons r FULL JOIN
   (SELECT * FROM public.core_livingorganismevent WHERE action='RECORD_VOICE') e ON e.event_uuid=r.id
 JOIN public.core_livingorganism lo ON lo.id=coalesce(e.living_organism_id,r.organism_id)
 WHERE r.id IS NULL OR e.id IS NULL OR public.cv_matches(r,e) IS NOT TRUE
 OR e.l1_commitment IS DISTINCT FROM public.s015_0022_digest('s015r1',
     public.s015_0022_l1_preimage('public.core_livingorganismevent'::regclass,to_jsonb(e)))
$$;
REVOKE ALL ON FUNCTION public.cv_stamp_faults() FROM PUBLIC;
"""

BACKFILL = """
DO $$
DECLARE item uuid;
BEGIN
 -- Take organisations in S015 UUID lock order. Use writing order within the organisation. Even a clock moving back
 -- cannot put a correction before the version it corrects.
 FOR item IN SELECT r.id FROM public.core_decisionreasons r
    JOIN public.core_livingorganism lo ON lo.id=r.organism_id
    ORDER BY lo.organism_id,max(r.recorded_at) OVER (PARTITION BY r.result_uuid ORDER BY r.version),
             r.result_uuid,r.version
 LOOP
    PERFORM public.cv_link(item);
 END LOOP;
 IF EXISTS(SELECT FROM public.cv_stamp_faults()) THEN RAISE EXCEPTION 'VOICE_BACKFILL'; END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0391_agenda_request_source")]
    operations = [migrations.RunSQL(SQL), migrations.RunSQL(BACKFILL)]
