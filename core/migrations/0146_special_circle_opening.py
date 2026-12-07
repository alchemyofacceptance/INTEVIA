"""Bind special Circle openings and certify the ordered mixed root inventory (C1-756)."""

from importlib import import_module

from django.db import migrations, models


consents = import_module("core.migrations.0097_clock_storage_0021_0049")
operating = import_module("core.migrations.0059_operating_circles")
election = import_module("core.migrations.0083_elect_board_continuity")
clock = import_module("core.migrations._clock_conversion")
commands = import_module("core.migrations.0099_clock_storage_0059_0072")
decisions = import_module("core.migrations.0101_clock_storage_0081_0087")
restoration = import_module("core.migrations.0089_members_restore_board")
labels = import_module("core.migrations.0144_circle_short_labels")
messages = import_module("core.migrations.0145_circle_join_message")
reseat = import_module("core.migrations.0108_circle_reseat")

# No event columns. One UUID identifies the opening event, request,
# decision, place and office in five separate key spaces. Activation has
# its own derived event key in the opening event table.
RESERVE_SIG = "public.u4i_reserved(text,text,text,text)"
RESERVE_BODY = """
 SELECT supplied COLLATE public.u4_label_ci IN (full_value,substr(full_value,9),short_value) AS by_name,
        coalesce(label_value,normalize(supplied,NFC)) COLLATE public.u4_label_ci
          IN (full_value,substr(full_value,9),short_value) AS by_label
"""
RESERVE_SQL = """CREATE FUNCTION public.u4i_reserved(
 supplied text,label_value text,full_value text,short_value text)
 RETURNS TABLE(by_name boolean,by_label boolean)
 LANGUAGE sql STABLE SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $reserved$""" + RESERVE_BODY + "$reserved$;"

UNREADABLE_SIG = "public.u4a_unreadable(bigint,timestamptz,timestamptz)"
UNREADABLE_BODY = """
 SELECT EXISTS (SELECT FROM public.core_circle gov
         WHERE gov.parent_organism_id=p_owner AND gov.kind='GOVERNANCE'
           AND public.s015_fold_effective_state('core_circle',gov.id,p_cut,p_known) IS NULL
           AND EXISTS (SELECT FROM public.core_circlestateevent ge
                       WHERE ge.circle_id=gov.id AND ge.effective_at<=p_cut
                         AND ge.received_at<=p_known AND ge.recorded_at<=p_known))
"""
UNREADABLE_SQL = """CREATE FUNCTION public.u4a_unreadable(p_owner bigint,p_cut timestamptz,p_known timestamptz)
 RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $unknown$""" + UNREADABLE_BODY + "$unknown$;"

OFF_SIG = "public.u4i_unvoted(bigint,timestamptz,timestamptz)"
OFF_BODY = """
 SELECT public.cq3_board(p_owner,p_cut,p_known) IS NULL
    AND public.cq_settings_values_at(p_owner,p_cut,p_known)->'enabled'='false'::jsonb
    AND NOT public.u4a_unreadable(p_owner,p_cut,p_known)
"""
OFF_SQL = """CREATE FUNCTION public.u4i_unvoted(p_owner bigint,p_cut timestamptz,p_known timestamptz)
 RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $off$""" + OFF_BODY + "$off$;"


SOURCE_SIG = "public.u4d_source(bigint,uuid,text,bigint,uuid,text,timestamptz,timestamptz)"
SOURCE_BODY = r"""
 WITH subject AS (
   SELECT org.organism_id, basis.basis_uuid, mem.id AS mid, mem.membership_uuid,
          public.c1b_period_at(mem.id,p_cut,p_known) AS period_key,
          public.circle_lo_office(org.id,p_person,p_cut,p_known) AS office_key,
          coalesce((SELECT a.act_uuid::text FROM public.core_cqact a
             WHERE a.organism_id=org.id AND a.operation='SETTINGS'
               AND a.effective_at<=p_cut AND a.recorded_at<=p_known AND a.received_at<=p_known
             ORDER BY a.ordinal DESC LIMIT 1),'default-v1') AS setting_key
   FROM public.core_livingorganism org
   JOIN public.core_authoritybasis basis ON basis.id=org.founding_authority_basis_id
   JOIN public.core_organismmembership mem ON mem.living_organism_id=org.id AND mem.identity_id=p_person
   WHERE org.id=p_owner AND p_kind IN ('APPLICATION','FINANCE','OPERATIONS')
     AND (NOT org.platform_root OR (org.founder_identity_id=p_person AND p_kind IN ('FINANCE','OPERATIONS')
          AND public.r_circle_root_qualified(org.id,p_cut,p_known)))
     AND public.s015_fold_effective_state('core_organismmembership',mem.id,p_cut,p_known)='ACTIVE'
     AND public.u4i_unvoted(org.id,p_cut,p_known) IS TRUE
 ), proof AS (
   SELECT s.*, 'u4d1:'||p_open||':'||s.office_key||':'||s.period_key||':'||s.setting_key||':'||held.event_uuid AS basis_text,
          'FORM:'||p_kind||':'||encode(sha256(convert_to(p_purpose,'UTF8')),'hex') AS form_act
   FROM subject s
   JOIN public.core_contextualroleassignment own
     ON own.assignment_uuid=s.office_key AND own.membership_id=s.mid AND own.circle_id IS NULL
   JOIN public.core_contextualroleassignmentstateevent held
     ON held.assignment_id=own.id AND held.action='ASSIGN' AND held.effective_at<=p_cut
       AND held.received_at<=p_known AND held.recorded_at<=p_known
   WHERE s.office_key IS NOT NULL AND s.period_key IS NOT NULL
 ), bound AS (
   SELECT p.*,p.basis_text||':'||p.organism_id||':'||p.basis_uuid||':'||p.membership_uuid||
       ':ORG_COORD_NO_VOTE:'||p.form_act AS commitment
   FROM proof p
   WHERE NOT EXISTS (
       SELECT FROM (VALUES (p.form_act),('ADMIT:'||p_open),
            ('NOMINATE:'||p_open||':place:'||p_open),('APPOINT:'||p_open||':NONE'),
            ('ACTIVATE:'||p_open||':'||substr(public.c2_target('u4f1:activate:'||p_open),1,32)::uuid)
       ) scope(act)
       CROSS JOIN LATERAL (
         SELECT g.id,g.result FROM public.core_governeddetermination g
          WHERE g.determination_type='EXECUTION_ELIGIBILITY_QUALIFICATION'
            AND g.tested_actor_id=p_person AND g.safeguard_beneficiary_id=p_person
            AND g.effective_at<=p_cut AND g.received_at<=p_known AND g.recorded_at<=p_known
            AND g.scope_fingerprint=public.c2_target(format(
              '{"act":%s,"basis":"%s","beneficiary":%s,"kind":"EXECUTION_ELIGIBILITY_QUALIFICATION","organism":"%s","schema":"S:scope:1","target":"%s","tested":%s}',
              to_json(scope.act),p.basis_uuid,p_person,p.organism_id,p_circle,p_person))
          ORDER BY g.effective_at DESC,g.occurred_at DESC,g.received_at DESC,g.recorded_at DESC,g.id DESC LIMIT 1
       ) last_fact WHERE last_fact.result IS DISTINCT FROM 'QUALIFIED'
          OR public.c2_contested(last_fact.id,p_cut,p_known) IS NOT FALSE
   )
 )
 SELECT b.mid,b.membership_uuid,b.basis_uuid,b.basis_text,
        public.circle_office_decision(b.office_key,p_circle,'OPEN:'||b.commitment,p_person,p_person),
        public.circle_office_decision(b.office_key,p_circle,'ADMIT:'||b.commitment,p_person,p_person)
 FROM bound b
"""
SOURCE_SQL = """CREATE FUNCTION public.u4d_source(
 p_owner bigint,p_circle uuid,p_kind text,p_person bigint,p_open uuid,p_purpose text,
 p_cut timestamptz,p_known timestamptz)
 RETURNS TABLE(member_key bigint,member_uuid uuid,rule_key uuid,basis_text text,opening_ref text,admission_ref text)
 LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $source$""" + SOURCE_BODY + "$source$;"

FIRST_SIG = "public.u4e_first(bigint,uuid,timestamptz,timestamptz)"
FIRST_BODY = r"""
 WITH entitled AS (
   SELECT x.circle_uuid, x.kind, lo.organism_id, proof.rule_key, proof.member_key,
          e.enterer_identity_id AS holder, e.event_uuid AS office_key,
          e.authority_decision_reference AS opening, d.authority_decision_reference AS admission,
          split_part(proof.basis_text,':',3)::uuid AS issuer,
          split_part(proof.basis_text,':',4)::uuid AS period_key,
          'place:'||p.participation_uuid AS place_text,
          substr(public.c2_target('u4e1:propose:'||e.event_uuid),1,32)::uuid AS proposal_key,
          substr(public.c2_target('u4e1:assign:'||e.event_uuid),1,32)::uuid AS seating_key
   FROM public.core_circle x
   JOIN public.core_livingorganism lo ON lo.id=x.parent_organism_id
   JOIN public.core_circlestateevent e ON e.circle_id=x.id AND e.sequence=1 AND e.event_uuid=p_open
   JOIN public.core_circlejoinrequest q ON q.circle_id=x.id AND q.request_uuid=e.event_uuid
   JOIN public.core_circleadmissiondecision d ON d.request_id=q.id AND d.decision_uuid=e.event_uuid
   JOIN public.core_circleparticipation p ON p.decision_id=d.id AND p.participation_uuid=e.event_uuid
   CROSS JOIN LATERAL public.u4d_source(lo.id,x.circle_uuid,x.kind,e.enterer_identity_id,
          e.event_uuid,substr(e.evidence_reference,16),e.effective_at,e.recorded_at) proof
   WHERE x.id=p_circle AND x.kind IN ('APPLICATION','FINANCE','OPERATIONS')
     AND e.action='CREATE_DORMANT' AND e.authority_decision_reference=proof.opening_ref
     AND x.founding_reference=proof.opening_ref AND e.recorded_at<=p_known AND e.effective_at<=p_cut
     AND q.initiated_by='APPLICANT' AND q.consent_reference='u4d1:'||e.event_uuid
     AND d.route='SPECIAL_TAKE_UP' AND d.constitutional_route='ORG_COORD_NO_VOTE'
     AND d.authority_decision_reference=proof.admission_ref AND d.settings_basis=proof.basis_text
     AND d.outcome='ACCEPT' AND d.self_decision AND d.deciding_identity_id=e.enterer_identity_id
     AND p.circle_id=x.id AND p.membership_id=proof.member_key AND q.membership_id=proof.member_key
     AND public.circle_office_place(x.id,p.membership_id,'place:'||p.participation_uuid,p_cut,p_known)
     AND public.c1b_period_at(p.membership_id,p_cut,p_known)=split_part(proof.basis_text,':',4)::uuid
 ), target AS (
   SELECT u.*, jsonb_build_array('u4e1',u.organism_id,u.rule_key,u.circle_uuid,u.kind,
     u.opening,u.admission,u.place_text,u.period_key,u.holder,'CIRCLE','COORDINATOR',1,
     u.office_key,'NONE',u.proposal_key,u.seating_key)::text AS terms
   FROM entitled u
 )
 SELECT t.member_key,t.holder,t.proposal_key,t.seating_key,t.place_text,
    public.circle_office_decision(t.issuer,t.circle_uuid,'NOMINATE:'||t.terms,t.holder,t.holder),
    public.circle_office_decision(t.issuer,t.circle_uuid,'APPOINT:'||t.terms,t.holder,t.holder),
    'u4e1|'||t.issuer||'|'||t.place_text||'|'||t.proposal_key||'|'||t.period_key||'|'||t.seating_key
 FROM target t
"""
FIRST_SQL = """CREATE FUNCTION public.u4e_first(
 p_circle bigint,p_open uuid,p_cut timestamptz,p_known timestamptz)
 RETURNS TABLE(member_key bigint,holder bigint,proposal_key uuid,seating_key uuid,place_text text,
               nomination text,appointment text,standing_text text)
 LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $first$""" + FIRST_BODY + "$first$;"

# A positive decision and the named holder's own proposal are indispensable.
# Reconstruct them at the caller's cuts without requiring the parent office
# still to belong to the same person after this initial appointment.
SEATED_SIG = "public.u4e_seated(bigint,bigint,timestamptz,timestamptz)"
SEATED_BODY = r"""
 SELECT EXISTS (
   SELECT FROM public.core_contextualroleassignment a
   JOIN public.core_circle x ON x.id=a.circle_id
   JOIN public.core_livingorganism lo ON lo.id=x.parent_organism_id
   JOIN public.core_authoritybasis b ON b.id=lo.founding_authority_basis_id
   JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id AND r.living_organism_id=lo.id
   JOIN public.core_contextualroleassignmentstateevent n ON n.assignment_id=a.id AND n.sequence=1
   JOIN public.core_contextualroleassignmentstateevent s ON s.assignment_id=a.id AND s.predecessor_id=n.id
   CROSS JOIN LATERAL public.u4e_first(x.id,a.assignment_uuid,p_cut,p_known) src
   WHERE a.id=p_assignment AND a.circle_id=p_circle AND a.membership_id=src.member_key
     AND r.scope='CIRCLE' AND r.code='COORDINATOR' AND r.active AND r.definition_version=1
     AND n.effective_until_state='NOT_ESTABLISHED' AND n.effective_until IS NULL
     AND n.event_uuid=src.proposal_key AND n.action='PROPOSE' AND n.actor_id=src.holder
     AND n.enterer_identity_id=src.holder AND n.evidence_reference=src.place_text
     AND n.authority_decision_reference=src.nomination AND n.authority_basis_id=b.id
     AND s.event_uuid=src.seating_key AND s.action='ASSIGN' AND s.sequence=2
     AND s.enterer_identity_id=src.holder AND s.evidence_reference=src.standing_text
     AND s.actor_state='LIVING_ORGANISM' AND s.actor_id IS NULL AND s.actor_access_epoch IS NULL
     AND s.authority_decision_reference=src.appointment AND s.authority_basis_id=b.id
     AND s.effective_until_state='NONE' AND s.effective_until IS NULL
     AND s.effective_at<=p_cut AND s.received_at<=p_known AND s.recorded_at<=p_known
     AND public.circle_office_consent(a.id,p_cut,p_known)=src.proposal_key
     AND public.s015_fold_effective_state('core_contextualroleassignment',a.id,p_cut,p_known)='ACTIVE'
     AND public.c2_office_standing(lo.organism_id,a.assignment_uuid,src.holder,b.basis_uuid,p_cut,p_known)='QUALIFIED'
 )
"""
SEATED_SQL = """CREATE FUNCTION public.u4e_seated(
 p_circle bigint,p_assignment bigint,p_cut timestamptz,p_known timestamptz)
 RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $seated$""" + SEATED_BODY + "$seated$;"

# Rebuild the whole decision at the supplied cuts. The place, admission
# and office share an opening key in distinct namespaces. Bind the actual
# assignment event as well. This reader works before INSERT and on replay.
ACTIVATION_SIG = "public.u4f_activation(bigint,bigint,timestamptz,timestamptz)"
ACTIVATION_BODY = r"""
 WITH linked AS (
   SELECT x.circle_uuid, e.enterer_identity_id AS person, e.event_uuid AS opened,
          e.authority_decision_reference AS formation, src.admission_ref,
          split_part(src.basis_text,':',3)::uuid AS issuer,
          n.event_uuid AS nomination, seated.event_uuid AS seating,
          seated.authority_decision_reference AS appointment,
          substr(public.c2_target('u4f1:activate:'||e.event_uuid),1,32)::uuid AS activation_key
     FROM public.core_circle x
     JOIN public.core_circlestateevent e ON e.circle_id=x.id AND e.sequence=1 AND e.action='CREATE_DORMANT'
     JOIN public.core_contextualroleassignment a ON a.circle_id=x.id AND a.assignment_uuid=e.event_uuid
     JOIN public.core_contextualroleassignmentstateevent n ON n.assignment_id=a.id AND n.sequence=1
     JOIN public.core_contextualroleassignmentstateevent seated
       ON seated.assignment_id=a.id AND seated.predecessor_id=n.id AND seated.action='ASSIGN'
     CROSS JOIN LATERAL public.u4d_source(x.parent_organism_id,x.circle_uuid,x.kind,p_person,
             e.event_uuid,substr(e.evidence_reference,16),p_cut,p_known) src
    WHERE x.id=p_circle AND e.enterer_identity_id=p_person AND src.opening_ref=e.authority_decision_reference
      AND public.u4e_seated(x.id,a.id,p_cut,p_known)
 ), receipt AS (
   SELECT l.*, 'u4f1|'||l.opened||'|'||l.issuer||'|'||l.nomination||'|'||l.seating AS reference_text
   FROM linked l
 )
 SELECT r.activation_key,
        public.circle_office_decision(r.issuer,r.circle_uuid,'ACTIVATE:'||
            jsonb_build_array('u4f1',r.formation,r.admission_ref,r.appointment,
                              r.reference_text,r.activation_key)::text,r.person,r.person),
        r.reference_text
 FROM receipt r
"""
ACTIVATION_SQL = """CREATE FUNCTION public.u4f_activation(
 p_circle bigint,p_person bigint,p_cut timestamptz,p_known timestamptz)
 RETURNS TABLE(activation_key uuid,decision_text text,reference_text text)
 LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $activate$""" + ACTIVATION_BODY + "$activate$;"

# The installed active-edge trigger supplies the institutional envelope,
# owner's authority basis, active Enterer and fresh execution clock.
SPECIAL_ACTIVATION = """
 IF c.kind IN ('APPLICATION','FINANCE','OPERATIONS') THEN
    IF EXISTS (SELECT FROM public.core_circlestateevent other
               WHERE other.circle_id=c.id AND other.id<>opening.id)
    THEN RETURN 'U4F_ALREADY_SPENT'; END IF;
    FOR cut,as_known IN SELECT * FROM (VALUES (effective,recorded),(executed,executed)) AS cuts(t,k) LOOP
       IF public.s015_fold_effective_state('core_circle',c.id,cut,as_known) IS DISTINCT FROM 'DORMANT'
       THEN RETURN 'U4F_OPENING_STATE'; END IF;
       IF NOT EXISTS (SELECT FROM public.u4f_activation(c.id,enterer,cut,as_known) bound
                      WHERE bound.activation_key=request_id AND bound.decision_text=decision
                        AND bound.reference_text=evidence)
       THEN
          -- Only a previously matching signed request can lose authority.
          IF EXISTS (SELECT FROM public.u4f_activation(c.id,enterer,effective,effective) initial_proof
                     WHERE initial_proof.activation_key=request_id AND initial_proof.decision_text=decision
                       AND initial_proof.reference_text=evidence)
          THEN RETURN 'U4F_ACTIVATION_AUTHORITY'; END IF;
          RETURN 'U4F_ACTIVATION_SOURCE';
       END IF;
    END LOOP;
    RETURN NULL;
 END IF;
"""

# There must be just one matching institutional successor, even if the
# caller omitted the activation or bypassed the ordinary service entirely.
COMPLETE = """
   IF NOT EXISTS (
       SELECT FROM public.core_circlestateevent live
       CROSS JOIN LATERAL public.u4f_activation(c.id,NEW.enterer_identity_id,
                                                live.effective_at,live.recorded_at) bound
       WHERE live.circle_id=c.id AND live.predecessor_id=NEW.id AND live.sequence=2
         AND live.action='ACTIVATE' AND live.prior_state='DORMANT' AND live.resulting_state='ACTIVE'
         AND live.event_uuid=bound.activation_key AND live.enterer_identity_id=NEW.enterer_identity_id
         AND live.authority_decision_reference=bound.decision_text AND live.evidence_reference=bound.reference_text
         AND live.request_reference='circle:'||live.event_uuid AND live.idempotency_key=live.request_reference
         AND live.effective_at>=NEW.effective_at AND live.recorded_at>=NEW.recorded_at
         AND live.actor_state='LIVING_ORGANISM' AND live.actor_id IS NULL AND live.actor_access_epoch IS NULL
         AND live.composing_rule_state='NA_TRANSPORT' AND live.composing_rule_reference IS NULL
         AND live.composer_state='NA_TRANSPORT' AND live.composer_identity_id IS NULL
         AND live.effective_until IS NULL
   ) THEN RAISE EXCEPTION 'U4F_ACTIVATION_REQUIRED' USING ERRCODE='23514'; END IF;
"""


ACTIVATION_EDGE = """
 IF NEW.action='ACTIVATE' AND EXISTS (SELECT FROM public.core_circle x
      WHERE x.id=NEW.circle_id AND x.kind IN ('APPLICATION','FINANCE','OPERATIONS')) THEN
    PERFORM public.s015_lock_organisms(ARRAY(SELECT org.organism_id FROM public.core_circle x
       JOIN public.core_livingorganism org ON org.id=x.parent_organism_id WHERE x.id=NEW.circle_id));
    IF NEW.sequence IS DISTINCT FROM 2 OR NEW.predecessor_sequence IS DISTINCT FROM 1
       OR NEW.prior_state IS DISTINCT FROM 'DORMANT'
       OR NEW.request_reference IS DISTINCT FROM 'circle:'||NEW.event_uuid
       OR NEW.idempotency_key IS DISTINCT FROM NEW.request_reference
       OR NEW.composing_rule_state IS DISTINCT FROM 'NA_TRANSPORT' OR NEW.composing_rule_reference IS NOT NULL
       OR NEW.composer_state IS DISTINCT FROM 'NA_TRANSPORT' OR NEW.composer_identity_id IS NOT NULL
       OR NEW.effective_until IS NOT NULL
       OR NOT EXISTS (SELECT FROM public.core_circlestateevent e
           WHERE e.id=NEW.predecessor_id AND e.circle_id=NEW.circle_id AND e.sequence=1
             AND e.action='CREATE_DORMANT' AND e.enterer_identity_id=NEW.enterer_identity_id)
    THEN RAISE EXCEPTION 'U4F_ACTIVATION_EDGE' USING ERRCODE='23514'; END IF;
 END IF;
"""


# C1-756. Reproduce Python uuid5 for the inventory's short, fixed names.
# PostgreSQL 17 supplies neither UUIDv5 nor SHA-1 in core. Do not require
# extension privileges. Bound input to 119 bytes including namespace.
# SHA-1 here identifies legacy keys, never authority.
V5_SIG = "public.u4h_key(uuid,text)"
V5_BODY = """
DECLARE
    raw_key bytea := uuid_send(p_namespace) || convert_to(p_name,'UTF8');
    n_bytes integer := octet_length(raw_key);
    pos integer;
    i integer;
    j integer;
    w bigint[] := array_fill(0::bigint,ARRAY[80],ARRAY[0]);
    h bigint[] := ARRAY[1732584193,4023233417,2562383102,271733878,3285377520]::bigint[];
    a bigint; b bigint; c bigint; d bigint; e bigint; f bigint; k bigint; v bigint;
    mask CONSTANT bigint := 4294967295;
BEGIN
    IF n_bytes > 119 THEN RAISE EXCEPTION 'U4H_KEY_LENGTH' USING ERRCODE='22023'; END IF;
    raw_key := raw_key || decode('80'||repeat('00',(119-n_bytes)%64),'hex')
                       || int8send(n_bytes::bigint*8);
    FOR pos IN 0..(octet_length(raw_key)-1) BY 64 LOOP
        FOR i IN 0..15 LOOP
            j := pos+4*i;
            w[i] := (get_byte(raw_key,j)::bigint<<24) + (get_byte(raw_key,j+1)<<16)
                     + (get_byte(raw_key,j+2)<<8) + get_byte(raw_key,j+3);
        END LOOP;
        FOR i IN 16..79 LOOP
            v := w[i-3] # w[i-8] # w[i-14] # w[i-16];
            w[i] := ((v<<1) | (v>>31)) & mask;
        END LOOP;
        a:=h[1]; b:=h[2]; c:=h[3]; d:=h[4]; e:=h[5];
        FOR i IN 0..79 LOOP
            IF i<20 THEN f:=(b & c) | ((b # mask) & d); k:=1518500249;
            ELSIF i<40 THEN f:=b # c # d; k:=1859775393;
            ELSIF i<60 THEN f:=(b & c) | (b & d) | (c & d); k:=2400959708;
            ELSE f:=b # c # d; k:=3395469782; END IF;
            v:=(((a<<5) | (a>>27)) + f + e + k + w[i]) & mask;
            e:=d; d:=c; c:=((b<<30) | (b>>2)) & mask; b:=a; a:=v;
        END LOOP;
        h[1]:=(h[1]+a)&mask; h[2]:=(h[2]+b)&mask; h[3]:=(h[3]+c)&mask;
        h[4]:=(h[4]+d)&mask; h[5]:=(h[5]+e)&mask;
    END LOOP;
    raw_key:=decode(lpad(to_hex(h[1]),8,'0')||lpad(to_hex(h[2]),8,'0')||
                    lpad(to_hex(h[3]),8,'0')||lpad(to_hex(h[4]),8,'0'),'hex');
    raw_key:=set_byte(raw_key,6,(get_byte(raw_key,6)&15)|80);
    raw_key:=set_byte(raw_key,8,(get_byte(raw_key,8)&63)|128);
    RETURN encode(raw_key,'hex')::uuid;
END
"""
V5_SQL = """CREATE FUNCTION public.u4h_key(p_namespace uuid,p_name text)
 RETURNS uuid LANGUAGE plpgsql IMMUTABLE STRICT SECURITY INVOKER SET search_path=pg_catalog
 AS $key$""" + V5_BODY + "$key$;"

SLOTS_SIG = "public.u4h_slots()"
SLOTS_BODY = """
 VALUES
    (1,'INTEVIA Education','Education','GENERIC','Accept other organisations’ courses for public availability, release by release, without implying accreditation.'),
    (2,'INTEVIA Library','Library','GENERIC','Accept library resources for public availability; translation activities sit here.'),
    (3,'INTEVIA Support','Support','GENERIC','Handle support requests, escalated moderation, help requests, and questions and suggestions about INTEVIA, particularly during testing.'),
    (4,'INTEVIA Relationships','Relationships','GENERIC','Handle subscription questions, trial extensions and external sales enquiries; share fundraising with Finance and community work with Marketing and Communications.'),
    (5,'INTEVIA Operations','Operations','OPERATIONS','Carry out operational work, including procurement and facilities.'),
    (6,'INTEVIA People','People','GENERIC','Human resources for INTEVIA.'),
    (7,'INTEVIA Finance','Finance','FINANCE','Accounts, budgets, payments, subscription income, grants and funding records; share fundraising with Relationships.'),
    (8,'INTEVIA Legal and Compliance','Legal','GENERIC','Contracts, terms, privacy and data protection, trademarks, regulatory filings and risk; the Privacy Coordinator works here.'),
    (9,'INTEVIA Technology','Technology','GENERIC','Build and run the platform: product, releases, IT and security.'),
    (10,'INTEVIA Marketing and Communications','Marketing','GENERIC','Brand, public communication, newsletters and launches; share community work with Relationships.')
"""
SLOTS_SQL = """CREATE FUNCTION public.u4h_slots()
 RETURNS TABLE(slot integer,full_name text,short_label text,kind text,purpose text)
 LANGUAGE sql IMMUTABLE SECURITY INVOKER SET search_path=pg_catalog
 AS $slots$""" + SLOTS_BODY + "$slots$;"


# Both BEFORE triggers use this same ten-slot proof, with no update of
# historical receipts. Only the first trigger assigns the recording time.
BATCH_SIG = "public.u4h_batch_problem(bigint,bigint,uuid,jsonb,timestamptz,timestamptz)"
BATCH_BODY = """
DECLARE
    spec record;
    owner_uuid uuid;
    expected_circle uuid;
    opening_uuid uuid;
    target_id bigint;
    birth_id bigint;
    live public.core_circlestateevent;
    v_cut timestamptz;
    v_known timestamptz;
    v_now timestamptz;
BEGIN
    -- BR hold. Only the disposable test family may insert a new receipt.
    IF current_database() !~ '^test_intevia_living_organism_[a-z0-9_]+$'
       OR to_regclass('public.intevia_test_clock_offset_us') IS NULL
    THEN RETURN 'U4I_REHEARSAL_ONLY'; END IF;
    SELECT org.organism_id INTO owner_uuid
      FROM public.core_livingorganism org
      JOIN public.core_rootgenesis genesis ON genesis.organism_uuid=org.organism_id
     WHERE org.id=p_owner AND genesis.founder_id=p_actor AND org.platform_root;
    IF owner_uuid IS NULL OR p_recorded IS NULL OR p_effective IS NULL OR p_batch IS NULL
       OR p_effective>p_recorded OR jsonb_typeof(p_entries) IS DISTINCT FROM 'array'
    THEN RETURN 'R_ROOT_CIRCLE_BATCH_SOURCE'; END IF;
    PERFORM public.s015_lock_organisms(ARRAY[owner_uuid]);
    v_now:=public.intevia_clock_instant();
    IF jsonb_array_length(p_entries)<>10 THEN RETURN 'R_ROOT_CIRCLE_BATCH_INVENTORY'; END IF;
    IF NOT EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
                   WHERE i.id=p_actor AND i.access_state='active' AND u.is_active)
       OR NOT EXISTS (SELECT FROM public.core_livingorganismevent e WHERE e.living_organism_id=p_owner
                      AND e.action='BIRTHING' AND e.effective_at<=p_effective AND e.recorded_at<=p_recorded)
    THEN RETURN 'R_ROOT_CIRCLE_BATCH_SOURCE'; END IF;
    FOR v_cut,v_known IN SELECT * FROM (VALUES (p_effective,p_recorded),(v_now,v_now)) AS cuts(t,k) LOOP
        IF public.r_circle_root_qualified(p_owner,v_cut,v_known) IS NOT TRUE
           OR public.circle_lo_office(p_owner,p_actor,v_cut,v_known) IS NULL
           OR public.u4i_unvoted(p_owner,v_cut,v_known) IS NOT TRUE
        THEN RETURN 'R_ROOT_CIRCLE_BATCH_SOURCE'; END IF;
    END LOOP;
    FOR spec IN SELECT * FROM public.u4h_slots() ORDER BY slot LOOP
        expected_circle:=public.u4h_key(owner_uuid,'R:initial:'||spec.full_name);
        opening_uuid:=public.u4h_key(p_batch,spec.full_name);
        IF p_entries->(spec.slot-1) IS DISTINCT FROM
            jsonb_build_object('name',spec.full_name,'circle_uuid',expected_circle::text)
        THEN RETURN 'R_ROOT_CIRCLE_BATCH_INVENTORY'; END IF;
        SELECT x.id,e.id INTO target_id,birth_id
          FROM public.core_circle x JOIN public.core_circlestateevent e ON e.circle_id=x.id AND e.sequence=1
         WHERE x.circle_uuid=expected_circle AND x.parent_organism_id=p_owner
           AND x.kind=spec.kind AND x.label_birth_xid=pg_current_xact_id()
           AND e.action='CREATE_DORMANT' AND e.resulting_state='DORMANT' AND e.event_uuid=opening_uuid
           AND e.enterer_identity_id=p_actor AND e.authority_decision_reference=x.founding_reference
           AND e.evidence_reference='circle-purpose:'||spec.purpose
           AND e.effective_at<=p_effective AND e.recorded_at<=p_recorded;
        IF NOT FOUND THEN RETURN 'R_ROOT_CIRCLE_BATCH_INCOMPLETE'; END IF;
        SELECT * INTO live FROM public.core_circlestateevent ev
         WHERE ev.circle_id=target_id AND ev.sequence=2 AND ev.predecessor_id=birth_id
           AND ev.action='ACTIVATE' AND ev.resulting_state='ACTIVE'
           AND ev.actor_state='LIVING_ORGANISM' AND ev.enterer_identity_id=p_actor
           AND ev.effective_at<=p_effective AND ev.received_at<=p_recorded AND ev.recorded_at<=p_recorded;
        IF NOT FOUND THEN RETURN 'R_ROOT_CIRCLE_BATCH_INCOMPLETE'; END IF;
        IF spec.kind='GENERIC' THEN
            IF NOT EXISTS (SELECT FROM public.core_circlebirthdescription d
                WHERE d.circle_id=target_id AND d.birth_event_id=birth_id AND d.label_organisation_id=p_owner
                  AND d.name=spec.full_name AND d.purpose=spec.purpose AND d.enterer_id=p_actor
                  AND d.effective_at<=p_effective AND d.recorded_at<=p_recorded)
            THEN RETURN 'R_ROOT_CIRCLE_BATCH_INCOMPLETE'; END IF;
        ELSIF EXISTS (SELECT FROM public.core_circlebirthdescription d WHERE d.circle_id=target_id)
           OR NOT EXISTS (SELECT FROM public.u4f_activation(target_id,p_actor,live.effective_at,live.recorded_at) receipt
                         WHERE receipt.activation_key=live.event_uuid
                           AND receipt.reference_text=live.evidence_reference
                           AND receipt.decision_text=live.authority_decision_reference)
        THEN RETURN 'R_ROOT_CIRCLE_BATCH_INCOMPLETE'; END IF;
        IF NOT EXISTS (SELECT FROM public.u4_label_holders(p_owner) lab
                        WHERE lab.anchor_id=target_id AND lab.held_label COLLATE "C"=spec.short_label)
        THEN RETURN 'U4_LABEL_INVENTORY'; END IF;
        FOR v_cut,v_known IN SELECT * FROM (VALUES (p_effective,p_recorded),(v_now,v_now)) AS cuts(t,k) LOOP
            IF public.s015_fold_effective_state('core_circle',target_id,v_cut,v_known) IS DISTINCT FROM 'ACTIVE'
               OR NOT EXISTS (SELECT FROM public.circle_holders(target_id,v_cut,v_known) h WHERE h.person=p_actor)
            THEN RETURN 'U4I_BATCH_LAPSE'; END IF;
            IF spec.kind='GENERIC' THEN
                IF NOT EXISTS (
                    SELECT FROM public.core_circleparticipation p
                    JOIN public.core_organismmembership m ON m.id=p.membership_id AND m.living_organism_id=p_owner
                    JOIN public.core_contextualroleassignment a ON a.circle_id=p.circle_id AND a.membership_id=m.id
                    JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
                    JOIN public.core_contextualroleassignmentstateevent n ON n.assignment_id=a.id AND n.sequence=1
                    JOIN public.core_contextualroleassignmentstateevent s ON s.assignment_id=a.id AND s.predecessor_id=n.id
                    WHERE p.circle_id=target_id AND p.birth_event_id=birth_id AND m.identity_id=p_actor
                      AND public.circle_place_at(target_id,m.id,v_cut,v_known)
                      AND a.assignment_uuid=public.u4h_key(opening_uuid,'first-circle-coordinator')
                      AND r.living_organism_id=p_owner AND r.scope='CIRCLE' AND r.code='COORDINATOR' AND r.active
                      AND n.action='PROPOSE' AND n.actor_id=p_actor AND n.evidence_reference='place:'||p.participation_uuid
                      AND s.action='ASSIGN' AND s.enterer_identity_id=p_actor AND s.recorded_at<=live.recorded_at
                      AND public.s015_fold_effective_state('core_contextualroleassignment',a.id,v_cut,v_known)='ACTIVE')
                THEN RETURN 'U4I_BATCH_LAPSE'; END IF;
            ELSIF NOT EXISTS (SELECT FROM public.u4f_activation(target_id,p_actor,v_cut,v_known) receipt
                               WHERE receipt.activation_key=live.event_uuid
                                 AND receipt.reference_text=live.evidence_reference
                                 AND receipt.decision_text=live.authority_decision_reference)
            THEN RETURN 'U4I_BATCH_LAPSE'; END IF;
        END LOOP;
    END LOOP;
    RETURN NULL;
END
"""
BATCH_SQL = """CREATE FUNCTION public.u4h_batch_problem(
 p_owner bigint,p_actor bigint,p_batch uuid,p_entries jsonb,p_effective timestamptz,p_recorded timestamptz)
 RETURNS text LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $batch$""" + BATCH_BODY + "$batch$;"

CERTIFY = """
    DECLARE cause_ text;
    BEGIN
        cause_:=public.u4h_batch_problem(NEW.living_organism_id,NEW.enterer_id,NEW.batch_uuid,
                                        NEW.circles,NEW.effective_at,NEW.recorded_at);
        IF cause_='U4_LABEL_INVENTORY' THEN
            RAISE EXCEPTION 'U4_LABEL_INVENTORY' USING ERRCODE='23514', CONSTRAINT='u4_label_inventory';
        ELSIF cause_ IS NOT NULL THEN
            RAISE EXCEPTION '%',cause_ USING ERRCODE='23514';
        END IF;
    END;
    RETURN NEW;
"""

# A reserved ordinary birth can commit only as the matching entry of
# this transaction's proved inventory. Unrelated BL names stay available.
RESERVED = """
 IF NEW.action='CREATE_DORMANT' AND c.kind='GENERIC' AND lo.platform_root
    AND EXISTS (
      SELECT FROM public.u4h_slots() spec
      LEFT JOIN public.core_circlebirthdescription d ON d.circle_id=c.id
      CROSS JOIN LATERAL public.u4i_reserved(d.name,d.short_label,spec.full_name,spec.short_label) hit
       WHERE c.circle_uuid=public.u4h_key(lo.organism_id,'R:initial:'||spec.full_name)
          OR hit.by_name OR hit.by_label)
    AND NOT EXISTS (
      SELECT FROM public.core_rootcirclebatch b
      CROSS JOIN LATERAL jsonb_array_elements(b.circles) AS entry(item)
       WHERE b.living_organism_id=lo.id AND entry.item->>'circle_uuid'=c.circle_uuid::text
         AND NEW.event_uuid=public.u4h_key(b.batch_uuid,entry.item->>'name'))
 THEN RAISE EXCEPTION 'U4H_ROOT_RESERVATION' USING ERRCODE='23514'; END IF;
"""


# DC. The acting office must be the specific qualified assignment. Never
# widen circle_current_office, which serves unrelated generic commands.
CLEAR_SIG = "public.u4j_clear(bigint,text,bigint,bigint,timestamptz,timestamptz)"
CLEAR_BODY = r"""
 SELECT EXISTS (SELECT FROM public.core_circle WHERE id=p_circle) AND NOT EXISTS (
    SELECT FROM (
      SELECT g.id,g.result
      FROM public.core_circle c
      JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
      JOIN public.core_authoritybasis b ON b.id=lo.founding_authority_basis_id
      JOIN public.core_governeddetermination g
        ON g.scope_fingerprint=public.c2_target(format(
          '{"act":%s,"basis":"%s","beneficiary":%s,"kind":"EXECUTION_ELIGIBILITY_QUALIFICATION","organism":"%s","schema":"S:scope:1","target":"%s","tested":%s}',
          to_json(p_act),b.basis_uuid,p_subject,lo.organism_id,c.circle_uuid,p_person))
      WHERE c.id=p_circle AND g.determination_type='EXECUTION_ELIGIBILITY_QUALIFICATION'
        AND g.tested_actor_id=p_person AND g.safeguard_beneficiary_id=p_subject
        AND g.effective_at<=p_cut AND g.received_at<=p_known AND g.recorded_at<=p_known
      ORDER BY g.effective_at DESC,g.occurred_at DESC,g.received_at DESC,g.recorded_at DESC,g.id DESC LIMIT 1
    ) fact WHERE fact.result IS DISTINCT FROM 'QUALIFIED'
       OR public.c2_contested(fact.id,p_cut,p_known) IS NOT FALSE)
"""
CLEAR_SQL = """CREATE FUNCTION public.u4j_clear(
 p_circle bigint,p_act text,p_person bigint,p_subject bigint,p_cut timestamptz,p_known timestamptz)
 RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $dc$""" + CLEAR_BODY + "$dc$;"

MEMBER_SIG = "public.u4j_member(bigint,bigint,uuid,uuid,timestamptz,timestamptz)"
MEMBER_BODY = """
 SELECT EXISTS (
    SELECT FROM public.core_circle c
    JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
    JOIN public.core_organismmembership m ON m.living_organism_id=lo.id
    JOIN public.core_identity i ON i.id=m.identity_id
    JOIN public.auth_user u ON u.id=i.credential_id
    WHERE c.id=p_circle AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND m.id=p_member
      AND i.access_state='active' AND u.is_active
      AND public.s015_fold_effective_state('core_livingorganism',lo.id,p_cut,p_known)='ACTIVE'
      AND (NOT lo.platform_root OR (c.kind IN ('FINANCE','OPERATIONS')
           AND public.r_circle_root_qualified(lo.id,p_cut,p_known)))
      AND public.circle_effective_state(c.id,p_cut,p_known)='ACTIVE'
      AND public.circle_eligible(c.id,m.id,p_cut,p_known)
      AND public.c1b_period_at(m.id,p_cut,p_known)=p_period
      AND public.circle_place_at(c.id,m.id,p_cut,p_known) IS FALSE
      AND NOT EXISTS (SELECT FROM public.core_circlejoinrequest pending
            WHERE pending.circle_id=c.id AND pending.membership_id=m.id
              AND pending.initiated_by='CIRCLE_MEMBER' AND pending.join_message IS NOT NULL
              AND pending.effective_at<=p_cut AND pending.received_at<=p_known AND pending.recorded_at<=p_known
              AND pending.request_uuid<>p_request
              AND public.c1b_period_at(m.id,pending.effective_at,pending.recorded_at)=p_period
              AND NOT EXISTS (SELECT FROM public.core_circleadmissiondecision done WHERE done.request_id=pending.id
                    AND done.effective_at<=p_cut AND done.received_at<=p_known AND done.recorded_at<=p_known))
      AND public.u4j_clear(c.id,'REQUEST:'||p_request,i.id,i.id,p_cut,p_known))
"""
MEMBER_SQL = """CREATE FUNCTION public.u4j_member(
 p_circle bigint,p_member bigint,p_request uuid,p_period uuid,p_cut timestamptz,p_known timestamptz)
 RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $dc$""" + MEMBER_BODY + "$dc$;"

WINDOW_SIG = "public.u4a_in_time(timestamptz,timestamptz)"
WINDOW_BODY = """
 SELECT p_answer>=p_start AND p_answer<p_start+interval '168 hours'
"""
WINDOW_SQL = """CREATE FUNCTION public.u4a_in_time(p_start timestamptz,p_answer timestamptz)
 RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $window$""" + WINDOW_BODY + "$window$;"

# Both readers already require a live seat, standing and participation.
PROOF_SIG = "public.u4a_proved(bigint,bigint,uuid,timestamptz,timestamptz)"
PROOF_BODY = """
 SELECT CASE
 WHEN c.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND EXISTS (
       SELECT FROM public.core_circlestateevent e
       JOIN public.core_circlejoinrequest q ON q.circle_id=e.circle_id AND q.request_uuid=e.event_uuid
       JOIN public.core_circleadmissiondecision d ON d.request_id=q.id AND d.route='SPECIAL_TAKE_UP'
       WHERE e.circle_id=c.id AND e.sequence=1 AND e.event_uuid=a.assignment_uuid
         AND d.constitutional_route='ORG_COORD_NO_VOTE')
 THEN public.u4e_seated(c.id,a.id,p_cut,p_known)
 WHEN c.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND EXISTS (
       SELECT FROM public.core_contextualroleassignmentstateevent e
       JOIN public.core_contextualroleassignmentstateevent p ON p.id=e.predecessor_id
       JOIN public.core_officeappointmentconsent k ON k.assignment_id=a.id AND k.proposal_event_id=p.id
       WHERE e.assignment_id=a.id AND e.action='ASSIGN' AND e.sequence=2
         AND e.effective_at<=p_cut AND e.received_at<=p_known AND e.recorded_at<=p_known
         AND e.evidence_reference='cw1:'||k.consent_uuid||':'||p.event_uuid
         AND k.action='CONSENT' AND k.nominee_membership_id=m.id
         AND public.u4a_in_time(p.recorded_at,k.recorded_at)
         AND public.circle_office_place(c.id,m.id,p.evidence_reference,p_cut,p_known))
 THEN true
 ELSE EXISTS(SELECT FROM public.core_governeddetermination d
       WHERE d.scope_fingerprint=public.c2_office_scope(lo.organism_id,a.assignment_uuid,m.identity_id,p_basis)
         AND d.determination_type='EXECUTION_ELIGIBILITY_QUALIFICATION' AND d.tested_actor_id=m.identity_id
         AND d.safeguard_beneficiary_id=m.identity_id AND d.effective_at<=p_cut
         AND d.received_at<=p_known AND d.recorded_at<=p_known) END
 FROM public.core_contextualroleassignment a
 JOIN public.core_circle c ON c.id=a.circle_id
 JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
 JOIN public.core_organismmembership m ON m.id=a.membership_id
 WHERE a.id=p_office AND c.id=p_circle
"""
PROOF_SQL = """CREATE FUNCTION public.u4a_proved(
 p_circle bigint,p_office bigint,p_basis uuid,p_cut timestamptz,p_known timestamptz)
 RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $proof$""" + PROOF_BODY + "$proof$;"


OFFICE_SIG = "public.u4j_office(bigint,bigint,timestamptz,timestamptz)"
OFFICE_BODY = """
 SELECT a.assignment_uuid
 FROM public.core_circle c
 JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
 CROSS JOIN LATERAL public.c2_seat_facts(lo.id,p_cut,p_known) f
 JOIN public.core_contextualroleassignment a ON a.id=f.assignment_id AND a.circle_id=c.id
 JOIN public.core_organismmembership m ON m.id=f.membership_id AND m.living_organism_id=lo.id
 JOIN public.core_identity i ON i.id=m.identity_id
 JOIN public.auth_user u ON u.id=i.credential_id
 JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id AND r.living_organism_id=lo.id
 LEFT JOIN LATERAL public.cmt_current(c.id,p_cut,p_known) mandate_now ON true
 CROSS JOIN LATERAL (SELECT b.basis_uuid FROM public.core_contextualroleassignmentstateevent e
     JOIN public.core_authoritybasis b ON b.id=e.authority_basis_id
     WHERE e.assignment_id=a.id AND e.action='ASSIGN' AND e.effective_at<=p_cut
       AND e.recorded_at<=p_known AND e.received_at<=p_known
     ORDER BY e.effective_at DESC,e.occurred_at DESC,e.received_at DESC,e.recorded_at DESC,e.sequence DESC LIMIT 1) term
 WHERE c.id=p_circle AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS')
   AND public.s015_fold_effective_state('core_livingorganism',lo.id,p_cut,p_known)='ACTIVE'
   AND (NOT lo.platform_root OR (c.kind IN ('FINANCE','OPERATIONS')
        AND public.r_circle_root_qualified(lo.id,p_cut,p_known)))
   AND m.identity_id=p_person AND i.access_state='active' AND u.is_active
   AND r.scope='CIRCLE' AND r.code='COORDINATOR' AND r.active
   AND f.role_scope='CIRCLE' AND f.role_code='COORDINATOR' AND f.standing='QUALIFIED'
   AND public.s015_fold_effective_state('core_organismmembership',m.id,p_cut,p_known)='ACTIVE'
   AND public.circle_place_at(c.id,m.id,p_cut,p_known)
   AND (mandate_now.binding IS NULL OR NOT public.cmt_live(mandate_now.binding,p_cut,p_known)
        OR public.cmt_chair_at(mandate_now.binding,p_cut,p_known)=a.id)
   AND public.u4a_proved(c.id,a.id,term.basis_uuid,p_cut,p_known)
 ORDER BY a.assignment_uuid LIMIT 1
"""
OFFICE_SQL = """CREATE FUNCTION public.u4j_office(
 p_circle bigint,p_person bigint,p_cut timestamptz,p_known timestamptz)
 RETURNS uuid LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $dc$""" + OFFICE_BODY + "$dc$;"

ANSWER_SIG = "public.u4j_answer(bigint,bigint,text,timestamptz,timestamptz)"
ANSWER_BODY = """
 SELECT CASE WHEN p_action='WITHDRAWN'
     THEN public.circle_office_decision(q.request_uuid,c.circle_uuid,'WITHDRAW',p_person,p_person)
     ELSE public.circle_office_decision(public.u4j_office(c.id,p_person,p_cut,p_known),
                                        q.request_uuid,p_action,p_person,m.identity_id) END
 FROM public.core_circlejoinrequest q
 JOIN public.core_circle c ON c.id=q.circle_id
 JOIN public.core_organismmembership m ON m.id=q.membership_id AND m.living_organism_id=c.parent_organism_id
 WHERE q.id=p_request AND q.initiated_by='CIRCLE_MEMBER' AND q.join_message IS NOT NULL
   AND q.consent_reference='circle-application:'||q.request_uuid
   AND q.enterer_identity_id=m.identity_id AND q.effective_at<=p_cut
   AND q.recorded_at<=p_known AND q.received_at<=p_known
   AND public.u4j_member(c.id,m.id,q.request_uuid,
       public.c1b_period_at(m.id,q.effective_at,q.recorded_at),p_cut,p_known)
   AND ((p_action='WITHDRAWN' AND p_person=m.identity_id)
        OR (p_action IN ('ACCEPT','DECLINE') AND p_person<>m.identity_id
      AND public.u4j_clear(c.id,CASE WHEN p_action='ACCEPT' THEN 'ADMIT:' ELSE 'DECLINE:' END
                                 ||q.request_uuid,p_person,m.identity_id,p_cut,p_known)))
"""
ANSWER_SQL = """CREATE FUNCTION public.u4j_answer(
 p_request bigint,p_person bigint,p_action text,p_cut timestamptz,p_known timestamptz)
 RETURNS text LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $dc$""" + ANSWER_BODY + "$dc$;"


# The nomination binds the issuer's office UUID in its decision digest.
ISSUER_SIG = "public.u4a_issuer(bigint,bigint,bigint,uuid,text,timestamptz,timestamptz)"
ISSUER_BODY = """
 SELECT issuer.assignment_uuid
 FROM public.core_circle c
 JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
 JOIN public.core_authoritybasis basis ON basis.id=lo.founding_authority_basis_id
 JOIN public.core_identity nominee ON nominee.id=p_subject AND nominee.access_state='active'
 JOIN public.auth_user u ON u.id=nominee.credential_id AND u.is_active
 JOIN public.core_contextualroleassignment issuer
   ON issuer.assignment_uuid=public.u4j_office(c.id,p_actor,p_cut,p_known)
 LEFT JOIN public.core_contextualroleassignment a ON a.assignment_uuid=p_key AND a.circle_id=c.id
 LEFT JOIN public.core_contextualroleassignmentstateevent p ON p.assignment_id=a.id AND p.sequence=1
 WHERE c.id=p_circle AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS')
   AND p_actor<>p_subject AND public.circle_effective_state(c.id,p_cut,p_known)='ACTIVE'
   AND EXISTS (SELECT FROM public.core_contextualroleassignmentstateevent seated
        WHERE seated.assignment_id=issuer.id AND seated.action='ASSIGN' AND seated.recorded_at<p_known)
   AND (NOT lo.platform_root OR (c.kind IN ('FINANCE','OPERATIONS')
        AND public.r_circle_root_qualified(lo.id,p_cut,p_known)
        AND EXISTS (SELECT FROM public.core_rootcirclebatch batch
          JOIN public.core_circlestateevent birth ON birth.circle_id=c.id AND birth.sequence=1
          WHERE batch.living_organism_id=lo.id AND batch.effective_at<=p_cut AND batch.recorded_at<=p_known
            AND batch.circles->(CASE c.kind WHEN 'FINANCE' THEN 6 ELSE 4 END)->>'circle_uuid'=c.circle_uuid::text
            AND birth.event_uuid=public.u4h_key(batch.batch_uuid,
                CASE c.kind WHEN 'FINANCE' THEN 'INTEVIA Finance' ELSE 'INTEVIA Operations' END))))
   AND public.u4j_clear(c.id,p_act,p_actor,p_subject,p_cut,p_known)
   AND public.c2_office_standing(lo.organism_id,p_key,p_subject,basis.basis_uuid,p_cut,p_known)='QUALIFIED'
   AND NOT EXISTS (
       SELECT FROM public.c2_seat_facts(lo.id,p_cut,p_known) held
       JOIN public.core_contextualroleassignment other ON other.id=held.assignment_id
       JOIN public.core_organismmembership person ON person.id=held.membership_id
       WHERE other.circle_id=c.id AND person.identity_id=p_subject
         AND held.role_scope='CIRCLE' AND held.role_code='COORDINATOR'
         AND (starts_with(p_act,'NOMINATE:') OR other.assignment_uuid<>p_key))
   AND CASE WHEN starts_with(p_act,'NOMINATE:') THEN
        public.cq3_board(lo.id,p_cut,p_known) IS NULL
        AND NOT public.u4a_unreadable(lo.id,p_cut,p_known)
   WHEN starts_with(p_act,'APPOINT:') THEN
        p.action='PROPOSE' AND p.actor_id=p_actor AND p.enterer_identity_id=p_actor
        AND p.effective_at<=p_cut AND p.recorded_at<=p_known AND p.received_at<=p_known
        AND p.authority_decision_reference=public.circle_office_decision(issuer.assignment_uuid,
            c.circle_uuid,'NOMINATE:'||p_key||':'||p.evidence_reference,p_actor,p_subject)
        AND public.u4j_clear(c.id,'NOMINATE:'||p_key||':'||p.evidence_reference,p_actor,p_subject,p_cut,p_known)
        AND EXISTS (SELECT FROM public.core_organismmembership m
           JOIN public.core_officeappointmentconsent k ON k.nominee_membership_id=m.id
           WHERE m.id=a.membership_id AND m.identity_id=p_subject AND m.living_organism_id=lo.id
             AND public.c1b_period_at(m.id,p.effective_at,p.recorded_at)=public.c1b_period_at(m.id,p_cut,p_known)
             AND public.circle_office_place(c.id,m.id,p.evidence_reference,p_cut,p_known)
             AND k.assignment_id=a.id AND k.proposal_event_id=p.id AND k.actor_id=p_subject AND k.action='CONSENT'
             AND k.ordinal=(SELECT max(latest.ordinal) FROM public.core_officeappointmentconsent latest
                   WHERE latest.assignment_id=a.id AND latest.recorded_at<=p_known)
             AND k.consent_uuid=public.circle_office_consent(a.id,p_cut,p_known)
             AND public.u4a_in_time(p.recorded_at,k.recorded_at))
        AND (public.u4a_in_time(p.recorded_at,p_known) OR (
          public.cq3_board(lo.id,p_cut,p_known) IS NULL
          AND NOT public.u4a_unreadable(lo.id,p_cut,p_known) AND NOT EXISTS (
            SELECT FROM public.core_circle gov JOIN public.core_circlestateevent ev ON ev.circle_id=gov.id
            WHERE gov.parent_organism_id=lo.id AND gov.kind='GOVERNANCE'
              AND ev.effective_at<=p_cut AND ev.received_at<=p_known AND ev.recorded_at<=p_known
              AND ev.resulting_state='ACTIVE'
              AND (ev.recorded_at>=p.recorded_at OR ev.effective_at>=p.effective_at))))
   ELSE false END
"""
ISSUER_SQL = """CREATE FUNCTION public.u4a_issuer(
 p_circle bigint,p_actor bigint,p_subject bigint,p_key uuid,p_act text,p_cut timestamptz,p_known timestamptz)
 RETURNS uuid LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $issuer$""" + ISSUER_BODY + "$issuer$;"

LATER_GUARD = """
    IF office.kind IN ('APPLICATION','FINANCE','OPERATIONS') THEN
       IF NEW.action='ASSIGN' AND (NEW.effective_until_state IS DISTINCT FROM 'NONE'
                                    OR NEW.effective_until IS NOT NULL)
       THEN RAISE EXCEPTION 'U4A_TERM' USING ERRCODE='23514'; END IF;
       approving_office:=public.u4a_issuer(office.circle_id,NEW.enterer_identity_id,
            office.identity_id,office.assignment_uuid,act,cut,known);
       IF approving_office IS NULL OR NEW.authority_decision_reference IS DISTINCT FROM
          public.circle_office_decision(approving_office,office.circle_uuid,act,NEW.enterer_identity_id,office.identity_id)
          OR NEW.request_reference IS DISTINCT FROM 'circle:'||NEW.event_uuid
          OR NEW.idempotency_key IS DISTINCT FROM NEW.request_reference
          OR NOT EXISTS (SELECT FROM public.core_organismmembership m
              WHERE m.id=office.membership_id AND m.living_organism_id=office.lo_id
              AND public.s015_fold_effective_state('core_organismmembership',m.id,cut,known)='ACTIVE')
       THEN RAISE EXCEPTION 'U4A_OFFICE' USING ERRCODE='23514'; END IF;
       IF NEW.action='ASSIGN' THEN
          consent:=public.circle_office_consent(office.id,cut,known);
          IF consent IS NULL OR NEW.evidence_reference IS DISTINCT FROM 'cw1:'||consent||':'||proposal.event_uuid
             OR NEW.actor_id IS NOT NULL OR NEW.actor_access_epoch IS NOT NULL
          THEN RAISE EXCEPTION 'U4A_AGREEMENT' USING ERRCODE='23514'; END IF;
       END IF;
       CONTINUE;
    END IF;
"""

AGREEMENT = """
    PERFORM public.s015_lock_organisms(ARRAY[org.organism_id])
      FROM public.core_contextualroleassignment a
      JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
      JOIN public.core_circle c ON c.id=a.circle_id
      JOIN public.core_livingorganism org ON org.id=c.parent_organism_id
     WHERE a.id=NEW.assignment_id AND r.scope='CIRCLE' AND r.code='COORDINATOR'
       AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS');
    IF EXISTS (SELECT FROM public.core_contextualroleassignment a
        JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
        JOIN public.core_circle c ON c.id=a.circle_id
        JOIN public.core_contextualroleassignmentstateevent p ON p.id=NEW.proposal_event_id
        WHERE a.id=NEW.assignment_id AND r.scope='CIRCLE' AND r.code='COORDINATOR'
          AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS')
          AND NEW.action IN ('CONSENT','DECLINE')
          AND public.u4a_in_time(p.recorded_at,NEW.recorded_at) IS NOT TRUE)
    THEN RAISE EXCEPTION 'U4A_EXPIRED' USING ERRCODE='23514'; END IF;
"""


READERS = ((UNREADABLE_SIG, UNREADABLE_BODY, UNREADABLE_SQL),
           (RESERVE_SIG, RESERVE_BODY, RESERVE_SQL), (OFF_SIG, OFF_BODY, OFF_SQL),
           (SOURCE_SIG, SOURCE_BODY, SOURCE_SQL), (FIRST_SIG, FIRST_BODY, FIRST_SQL),
           (SEATED_SIG, SEATED_BODY, SEATED_SQL), (ACTIVATION_SIG, ACTIVATION_BODY, ACTIVATION_SQL),
           (V5_SIG, V5_BODY, V5_SQL), (SLOTS_SIG, SLOTS_BODY, SLOTS_SQL),
           (BATCH_SIG, BATCH_BODY, BATCH_SQL),
           (CLEAR_SIG, CLEAR_BODY, CLEAR_SQL), (MEMBER_SIG, MEMBER_BODY, MEMBER_SQL),
           (WINDOW_SIG, WINDOW_BODY, WINDOW_SQL), (PROOF_SIG, PROOF_BODY, PROOF_SQL),
           (OFFICE_SIG, OFFICE_BODY, OFFICE_SQL), (ANSWER_SIG, ANSWER_BODY, ANSWER_SQL),
           (ISSUER_SIG, ISSUER_BODY, ISSUER_SQL))


FIRST_CONTEXT = """
 IF office.kind IN ('APPLICATION','FINANCE','OPERATIONS') THEN
    PERFORM public.s015_lock_organisms(ARRAY[(SELECT organism_id FROM public.core_livingorganism WHERE id=office.lo_id)]);
    SELECT EXISTS (
       SELECT FROM public.core_circlestateevent e
       JOIN public.core_circlejoinrequest q ON q.circle_id=e.circle_id AND q.request_uuid=e.event_uuid
       JOIN public.core_circleadmissiondecision d ON d.request_id=q.id AND d.route='SPECIAL_TAKE_UP'
       WHERE e.circle_id=office.circle_id AND e.sequence=1 AND e.event_uuid=office.assignment_uuid AND d.constitutional_route='ORG_COORD_NO_VOTE'
    ) INTO ci_first;
    -- PROPOSE has no established term. Only ASSIGN may state NONE.
    -- Diagnose a substituted proposer or term before the general edge check.
    IF ci_first AND NEW.action='PROPOSE' AND
       (NEW.actor_id IS DISTINCT FROM office.identity_id
        OR NEW.effective_until_state IS DISTINCT FROM 'NOT_ESTABLISHED')
    THEN RAISE EXCEPTION 'U4E_FIRST_NOMINATION' USING ERRCODE='23514'; END IF;
 END IF;
"""

FIRST_LOOKUP = """
    IF ci_first THEN
       SELECT * INTO ci_proof FROM public.u4e_first(office.circle_id,office.assignment_uuid,cut,known);
       IF NOT FOUND THEN RAISE EXCEPTION 'U4E_FIRST_SOURCE' USING ERRCODE='23514'; END IF;
    END IF;
"""

FIRST_GUARD = """
    IF ci_first THEN
       IF ci_proof.holder IS DISTINCT FROM NEW.enterer_identity_id
          OR ci_proof.holder IS DISTINCT FROM office.identity_id OR ci_proof.member_key<>office.membership_id
          OR ci_proof.place_text IS DISTINCT FROM place_ref
          OR NEW.request_reference IS DISTINCT FROM 'circle:'||NEW.event_uuid
          OR NEW.idempotency_key IS DISTINCT FROM NEW.request_reference
          OR NOT EXISTS (SELECT FROM public.core_contextualroleassignment a
             JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
             WHERE a.id=office.id AND r.living_organism_id=office.lo_id AND r.definition_version=1
               AND r.scope='CIRCLE' AND r.code='COORDINATOR' AND r.active)
       THEN RAISE EXCEPTION 'U4E_FIRST_SOURCE' USING ERRCODE='23514'; END IF;
       IF NEW.action='PROPOSE' THEN
          IF NEW.event_uuid IS DISTINCT FROM ci_proof.proposal_key
             OR NEW.authority_decision_reference IS DISTINCT FROM ci_proof.nomination
             OR NEW.effective_until IS NOT NULL
          THEN RAISE EXCEPTION 'U4E_FIRST_NOMINATION' USING ERRCODE='23514'; END IF;
       ELSE
          IF NEW.effective_until_state IS DISTINCT FROM 'NONE' OR NEW.effective_until IS NOT NULL
             OR NEW.actor_id IS NOT NULL OR NEW.actor_access_epoch IS NOT NULL
             OR NEW.event_uuid IS DISTINCT FROM ci_proof.seating_key
             OR NEW.authority_decision_reference IS DISTINCT FROM ci_proof.appointment
             OR NEW.evidence_reference IS DISTINCT FROM ci_proof.standing_text
             OR proposal.event_uuid IS DISTINCT FROM ci_proof.proposal_key
             OR proposal.actor_id IS DISTINCT FROM office.identity_id
             OR proposal.authority_decision_reference IS DISTINCT FROM ci_proof.nomination
             OR proposal.effective_at>NEW.effective_at OR proposal.recorded_at>NEW.recorded_at
             OR public.circle_office_consent(office.id,cut,known) IS DISTINCT FROM ci_proof.proposal_key
          THEN RAISE EXCEPTION 'U4E_FIRST_AGREEMENT' USING ERRCODE='23514'; END IF;
          IF NOT EXISTS (SELECT FROM public.core_livingorganism org
              JOIN public.core_authoritybasis b ON b.id=office.basis
              WHERE org.id=office.lo_id AND public.c2_office_standing(org.organism_id,office.assignment_uuid,
                  office.identity_id,b.basis_uuid,cut,known)='QUALIFIED')
          THEN RAISE EXCEPTION 'U4E_FIRST_STANDING' USING ERRCODE='23514'; END IF;
       END IF;
       CONTINUE;
    END IF;
"""

REQUIRE_OFFICE = """
   IF NOT EXISTS (
       SELECT FROM public.core_contextualroleassignment a
       CROSS JOIN LATERAL public.intevia_clock_instant() AS tick(t_now)
       WHERE a.circle_id=c.id AND a.assignment_uuid=NEW.event_uuid
         AND public.u4e_seated(c.id,a.id,tick.t_now,tick.t_now)
   ) THEN
       IF EXISTS (SELECT FROM public.core_contextualroleassignment a
           JOIN public.core_contextualroleassignmentstateevent s ON s.assignment_id=a.id AND s.action='ASSIGN'
           WHERE a.circle_id=c.id AND a.assignment_uuid=NEW.event_uuid
             AND public.u4e_seated(c.id,a.id,s.effective_at,s.recorded_at))
       THEN RAISE EXCEPTION 'U4F_OFFICE_LAPSED' USING ERRCODE='23514'; END IF;
       RAISE EXCEPTION 'U4E_FIRST_OFFICE_REQUIRED' USING ERRCODE='23514';
   END IF;
"""

HOLDER_OLD = """   AND EXISTS(SELECT FROM public.core_governeddetermination d
      WHERE d.scope_fingerprint=public.c2_office_scope(lo.organism_id,a.assignment_uuid,m.identity_id,term.basis_uuid)
        AND d.determination_type='EXECUTION_ELIGIBILITY_QUALIFICATION' AND d.tested_actor_id=m.identity_id
        AND d.safeguard_beneficiary_id=m.identity_id AND d.effective_at<=at_time AND d.received_at<=known AND d.recorded_at<=known)"""
HOLDER_CASE = """   AND public.u4a_proved(c.id,a.id,term.basis_uuid,at_time,known)"""


# Validate the complete new chain again at the deferred opening check. The
# request and decision triggers already checked their own inputs at insertion.
OPENING = r"""
 IF NEW.sequence=1 AND lo.platform_root AND c.kind IN ('FINANCE','OPERATIONS') THEN
   PERFORM public.s015_lock_organisms(ARRAY[lo.organism_id]);
   IF NEW.action IS DISTINCT FROM 'CREATE_DORMANT'
      OR NOT EXISTS (
         SELECT FROM public.core_rootcirclebatch receipt
         JOIN public.u4h_slots() slot_ ON slot_.kind=c.kind
         WHERE receipt.living_organism_id=lo.id AND receipt.enterer_id=NEW.enterer_identity_id
           AND receipt.circles->(slot_.slot-1)=jsonb_build_object(
                'name',slot_.full_name,'circle_uuid',c.circle_uuid::text)
           AND c.circle_uuid=public.u4h_key(lo.organism_id,'R:initial:'||slot_.full_name)
           AND NEW.event_uuid=public.u4h_key(receipt.batch_uuid,slot_.full_name))
   THEN RAISE EXCEPTION 'U4I_ROOT_BATCH_REQUIRED' USING ERRCODE='23514'; END IF;
 END IF;
 IF NEW.action='CREATE_DORMANT' AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS') THEN
   PERFORM public.s015_lock_organisms(ARRAY[lo.organism_id]);
   IF NEW.sequence<>1 OR NEW.resulting_state<>'DORMANT' OR NEW.prior_state IS NOT NULL
      OR NEW.actor_state<>'LIVING_ORGANISM' OR NEW.actor_id IS NOT NULL OR NEW.actor_access_epoch IS NOT NULL
      OR NEW.actor_capacity<>'STANDING' OR NEW.entry_mode<>'TRANSPORT'
      OR NEW.composing_rule_state<>'NA_TRANSPORT' OR NEW.composer_state<>'NA_TRANSPORT'
      OR NEW.authority_basis_id IS DISTINCT FROM lo.founding_authority_basis_id
      OR NEW.request_reference IS DISTINCT FROM 'circle:'||NEW.event_uuid
      OR NEW.idempotency_key IS DISTINCT FROM NEW.request_reference
      OR NEW.authority_decision_reference IS DISTINCT FROM c.founding_reference
      OR NEW.occurred_at<>NEW.effective_at OR NEW.effective_at<>NEW.received_at
      OR NEW.received_at>NEW.recorded_at OR NEW.recorded_at>public.intevia_clock_instant()
      OR NEW.evidence_reference IS NULL OR NOT starts_with(NEW.evidence_reference,'circle-purpose:')
      OR length(substr(NEW.evidence_reference,16)) NOT BETWEEN 1 AND 240
      OR substr(NEW.evidence_reference,16) IS NOT NFC NORMALIZED
      OR substr(NEW.evidence_reference,16) IS DISTINCT FROM btrim(substr(NEW.evidence_reference,16),
           U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680' ||
           U&'\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000')
   THEN RAISE EXCEPTION 'U4D_OPENING_SHAPE' USING ERRCODE='23514'; END IF;
   IF NOT EXISTS (SELECT FROM public.core_identity who JOIN public.auth_user usr ON usr.id=who.credential_id
       WHERE who.id=NEW.enterer_identity_id AND who.access_state='active' AND usr.is_active)
      OR EXISTS (
        SELECT FROM (SELECT NEW.effective_at, NEW.recorded_at
                     UNION ALL SELECT t_now,t_now FROM public.intevia_clock_instant() AS tick(t_now)) cuts(t,k)
        WHERE NOT EXISTS (SELECT FROM public.u4d_source(lo.id,c.circle_uuid,c.kind,NEW.enterer_identity_id,
           NEW.event_uuid,substr(NEW.evidence_reference,16),cuts.t,cuts.k) auth
           WHERE auth.opening_ref=NEW.authority_decision_reference))
   THEN
       IF NOT EXISTS (SELECT FROM public.u4d_source(lo.id,c.circle_uuid,c.kind,NEW.enterer_identity_id,
          NEW.event_uuid,substr(NEW.evidence_reference,16),NEW.effective_at,NEW.effective_at) orig
          WHERE orig.opening_ref=NEW.authority_decision_reference)
       THEN RAISE EXCEPTION 'U4D_OPENING_SOURCE' USING ERRCODE='23514'; END IF;
       RAISE EXCEPTION 'U4D_OPENING_AUTHORITY' USING ERRCODE='23514';
   END IF;
   IF NOT EXISTS (
      SELECT FROM public.core_circlejoinrequest req
      JOIN public.core_circleadmissiondecision adm ON adm.request_id=req.id
      JOIN public.core_circleparticipation seat ON seat.decision_id=adm.id
      WHERE req.request_uuid=NEW.event_uuid AND req.circle_id=c.id
        AND req.consent_reference='u4d1:'||NEW.event_uuid AND req.enterer_identity_id=NEW.enterer_identity_id
        AND adm.route='SPECIAL_TAKE_UP' AND adm.constitutional_route='ORG_COORD_NO_VOTE'
        AND adm.decision_uuid=NEW.event_uuid
        AND seat.participation_uuid=NEW.event_uuid AND seat.circle_id=c.id
        AND seat.membership_id=req.membership_id
        AND NOT EXISTS(SELECT FROM public.core_circleparticipationend ended WHERE ended.participation_id=seat.id))
   THEN RAISE EXCEPTION 'U4D_FIRST_PLACE_REQUIRED' USING ERRCODE='23514'; END IF;
""" + REQUIRE_OFFICE + COMPLETE + r"""   -- The inserted anchor already counts. Measure all other anchors and add
   -- exactly one at each cut. A missing projection is not a spare slot.
   IF EXISTS (
      SELECT FROM public.intevia_clock_instant() AS tick(t_now)
      CROSS JOIN LATERAL (VALUES (NEW.effective_at),(tick.t_now)) cuts(t)
      CROSS JOIN LATERAL public.s015_entitlement_limit(lo.organism_id,'circles',cuts.t) cap
      CROSS JOIN LATERAL (
        SELECT count(*) FILTER(WHERE at_cut.projected IS NULL) AS unknown_count,
               count(*) FILTER(WHERE at_cut.projected<>'CLOSED') AS used_count
        FROM public.core_circle sibling
        CROSS JOIN LATERAL (SELECT public.s015_fold_effective_state(
           'core_circle',sibling.id,cuts.t,tick.t_now) AS projected) at_cut
        WHERE sibling.parent_organism_id=lo.id AND sibling.id<>c.id
          -- A later opening in the same batch is not an unknown earlier Circle.
          -- An anchor without a first event still fails closed.
          AND NOT EXISTS (SELECT FROM public.core_circlestateevent later
             WHERE later.circle_id=sibling.id AND later.sequence=1
               AND later.action='CREATE_DORMANT' AND later.effective_at>cuts.t)
      ) usage_now
      WHERE cap.kind='LIMIT' AND (cap.value IS NULL OR usage_now.unknown_count>0
          OR usage_now.used_count+1>cap.value)
   ) THEN RAISE EXCEPTION 'U4D_CIRCLE_CAPACITY' USING ERRCODE='23514'; END IF;
   RETURN NULL;
 END IF;
"""

# The first request uses APPLICANT, so a later CIRCLE_MEMBER application
# (including one carrying a reason) cannot be mistaken for take-up.
# These are terminal, disjoint routes. The old request tail requires a
# constitutional seat. The old decision tail requires its rule or instrument.
# Revisit shared invariants here when either of those guards changes.
REQUEST = """
    IF NEW.initiated_by='APPLICANT' AND starts_with(NEW.consent_reference,'u4d1:')
       AND EXISTS (SELECT FROM public.core_circle x WHERE x.id=NEW.circle_id
                   AND x.kind IN ('APPLICATION','FINANCE','OPERATIONS')) THEN
        PERFORM public.s015_lock_organisms(ARRAY(
            SELECT l.organism_id FROM public.core_circle x
            JOIN public.core_livingorganism l ON l.id=x.parent_organism_id WHERE x.id=NEW.circle_id));
        IF NOT EXISTS (
          SELECT FROM public.core_circle x
          JOIN public.core_circlestateevent e ON e.circle_id=x.id AND e.sequence=1
          CROSS JOIN LATERAL public.u4d_source(x.parent_organism_id,x.circle_uuid,x.kind,
            e.enterer_identity_id,e.event_uuid,substr(e.evidence_reference,16),e.effective_at,e.recorded_at) proof
          WHERE x.id=NEW.circle_id AND e.event_uuid=NEW.request_uuid AND e.action='CREATE_DORMANT'
            AND e.authority_decision_reference=proof.opening_ref AND x.founding_reference=proof.opening_ref
            AND NEW.join_message IS NULL
            AND NEW.consent_reference='u4d1:'||e.event_uuid
            AND NEW.membership_id=proof.member_key AND NEW.seat_rule_uuid=proof.rule_key
            AND NEW.seat_id=proof.member_uuid::text AND NEW.enterer_identity_id=e.enterer_identity_id
            AND NEW.occurred_at=e.effective_at AND NEW.received_at=e.effective_at
            AND NEW.effective_at=e.effective_at AND e.recorded_at<=NEW.recorded_at)
        THEN RAISE EXCEPTION 'U4D_REQUEST' USING ERRCODE='23514'; END IF;
        RETURN NEW;
    END IF;
    IF NEW.initiated_by='CIRCLE_MEMBER' AND EXISTS (
       SELECT FROM public.core_circle x WHERE x.id=NEW.circle_id
         AND x.kind IN ('APPLICATION','FINANCE','OPERATIONS')) THEN
        PERFORM public.s015_lock_organisms(ARRAY(
            SELECT l.organism_id FROM public.core_circle x
            JOIN public.core_livingorganism l ON l.id=x.parent_organism_id WHERE x.id=NEW.circle_id));
        IF NEW.consent_reference IS DISTINCT FROM 'circle-application:'||NEW.request_uuid
           OR EXISTS (SELECT FROM (SELECT NEW.effective_at,NEW.recorded_at
                        UNION ALL SELECT t,t FROM public.intevia_clock_instant() t) cuts(t,k)
              WHERE public.u4j_member(NEW.circle_id,NEW.membership_id,NEW.request_uuid,
                    public.c1b_period_at(NEW.membership_id,NEW.effective_at,NEW.recorded_at),t,k) IS NOT TRUE)
        THEN RAISE EXCEPTION 'U4J_REQUEST' USING ERRCODE='23514'; END IF;
        -- Continue through the installed owner, Enterer, seat and time checks.
    END IF;
"""

DECISION = """
    IF NEW.route='ORDINARY' AND EXISTS (
       SELECT FROM public.core_circlejoinrequest q JOIN public.core_circle c ON c.id=q.circle_id
       WHERE q.id=NEW.request_id AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS'))
    THEN RAISE EXCEPTION 'U4J_INSTRUMENT' USING ERRCODE='23514'; END IF;
    IF NEW.route='SPECIAL_TAKE_UP' THEN
        SELECT * INTO STRICT v_request FROM public.core_circlejoinrequest WHERE id=NEW.request_id;
        PERFORM public.s015_lock_organisms(ARRAY(
            SELECT l.organism_id FROM public.core_circle x
            JOIN public.core_livingorganism l ON l.id=x.parent_organism_id WHERE x.id=v_request.circle_id));
        IF NOT EXISTS (
          SELECT FROM public.core_circle x
          JOIN public.core_circlestateevent e ON e.circle_id=x.id AND e.sequence=1
          CROSS JOIN LATERAL public.u4d_source(x.parent_organism_id,x.circle_uuid,x.kind,
             e.enterer_identity_id,e.event_uuid,substr(e.evidence_reference,16),e.effective_at,e.recorded_at) proof
          WHERE x.id=v_request.circle_id AND e.action='CREATE_DORMANT'
            AND v_request.initiated_by='APPLICANT' AND v_request.join_message IS NULL
            AND v_request.request_uuid=e.event_uuid AND v_request.consent_reference='u4d1:'||e.event_uuid
            AND v_request.membership_id=proof.member_key AND v_request.enterer_identity_id=e.enterer_identity_id
            AND v_request.recorded_at<=NEW.recorded_at AND NEW.decision_uuid=e.event_uuid
            AND e.authority_decision_reference=proof.opening_ref
            AND v_request.seat_rule_uuid=proof.rule_key AND v_request.seat_id=proof.member_uuid::text
            AND NEW.authority_decision_reference=proof.admission_ref AND NEW.settings_basis=proof.basis_text
            AND NEW.seat_rule_uuid=proof.rule_key AND NEW.seat_id=proof.member_uuid::text
            AND NEW.enterer_identity_id=e.enterer_identity_id AND NEW.deciding_identity_id=e.enterer_identity_id
            AND NEW.constitutional_route='ORG_COORD_NO_VOTE' AND NEW.deciding_party='office:LO_COORDINATOR'
            AND NEW.self_decision AND NEW.outcome='ACCEPT' AND NEW.actor_state='LIVING_ORGANISM'
            AND NEW.occurred_at=e.effective_at AND NEW.effective_at=e.effective_at AND NEW.received_at=e.effective_at)
        THEN RAISE EXCEPTION 'U4D_DECISION' USING ERRCODE='23514'; END IF;
        RETURN NEW;
    END IF;
    IF EXISTS (SELECT FROM public.core_circlejoinrequest q JOIN public.core_circle x ON x.id=q.circle_id
               WHERE q.id=NEW.request_id AND x.kind IN ('APPLICATION','FINANCE','OPERATIONS')
               AND starts_with(q.consent_reference,'u4d1:') AND q.initiated_by='APPLICANT')
    THEN RAISE EXCEPTION 'U4D_DECISION_ROUTE' USING ERRCODE='23514'; END IF;
"""

# Fall through to all the installed decision, seat, owner and transport tests.
PLACE = """
    IF EXISTS (SELECT FROM public.core_circleadmissiondecision d
               WHERE d.id=NEW.decision_id AND d.route='SPECIAL_TAKE_UP') THEN
        IF NEW.birth_event_id IS NOT NULL OR NEW.recovery_office_id IS NOT NULL OR NOT EXISTS (
          SELECT FROM public.core_circleadmissiondecision d
          JOIN public.core_circlejoinrequest q ON q.id=d.request_id
          WHERE d.id=NEW.decision_id AND d.decision_uuid=NEW.participation_uuid
            AND d.recorded_at<=NEW.recorded_at AND NEW.occurred_at=d.effective_at
            AND NEW.received_at=d.effective_at AND q.request_uuid=NEW.participation_uuid
            AND q.circle_id=NEW.circle_id AND q.membership_id=NEW.membership_id)
        THEN RAISE EXCEPTION 'U4D_PLACE' USING ERRCODE='23514'; END IF;
    END IF;
"""

# Only count a new formation at its original cut. Do not require the original
# Coordinator still to be a member, or the owner still to have voting off.
ELIGIBLE = """
       WHEN x.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND EXISTS (
           SELECT FROM public.core_circlejoinrequest q
           JOIN public.core_circleadmissiondecision d ON d.request_id=q.id
           WHERE q.circle_id=x.id AND q.request_uuid=formed.event_uuid
             AND q.recorded_at<=known AND d.recorded_at<=known
             AND q.consent_reference='u4d1:'||formed.event_uuid AND q.initiated_by='APPLICANT'
             AND d.route='SPECIAL_TAKE_UP' AND d.constitutional_route='ORG_COORD_NO_VOTE'
             AND d.decision_uuid=formed.event_uuid)
       THEN (SELECT min(auth.opening_ref)
             FROM public.u4d_source(x.parent_organism_id,x.circle_uuid,x.kind,formed.enterer_identity_id,
                formed.event_uuid,substr(formed.evidence_reference,16),formed.effective_at,formed.recorded_at) auth
             WHERE auth.opening_ref=formed.authority_decision_reference HAVING count(*)=1)
"""


def _one(text, needle, value):
    if text.count(needle) != 1:
        raise RuntimeError("0146 requires exactly one copy of the installed Circle clause.")
    return text.replace(needle, value, 1)


DC_CHECK = """
        IF v_circle.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND (
           NEW.constitutional_route IS DISTINCT FROM 'APPLICATION'
           OR NEW.deciding_party IS DISTINCT FROM
                CASE WHEN NEW.outcome='WITHDRAWN' THEN 'APPLICANT' ELSE 'office:CIRCLE_COORDINATOR' END
           OR NEW.authority_decision_reference IS NULL
           OR EXISTS (SELECT FROM (SELECT NEW.effective_at,NEW.recorded_at
                       UNION ALL SELECT t,t FROM public.intevia_clock_instant() t) cuts(t,k)
                WHERE public.u4j_answer(v_request.id,NEW.enterer_identity_id,NEW.outcome,t,k)
                      IS DISTINCT FROM NEW.authority_decision_reference)) THEN
            RAISE EXCEPTION 'U4J_ANSWER' USING ERRCODE='23514';
        END IF;
"""


def _dc_decision(body):
    body = _one(body, "v_circle.kind<>'GENERIC' OR v_request.initiated_by",
                "v_circle.kind NOT IN ('GENERIC','APPLICATION','FINANCE','OPERATIONS') OR v_request.initiated_by")
    mark = "        IF NEW.outcome='WITHDRAWN' THEN"
    body = _one(body, mark, DC_CHECK + mark)
    check = "WHERE public.circle_office_decision(public.circle_current_office(v_circle.id,"
    return _one(body, check, "WHERE v_circle.kind='GENERIC' AND " + check.removeprefix("WHERE "))


def _pairs():
    request, = (election.hard.body(new) for old, new in election.edits()
                if election.p1.name(old) == "sbg_guard_circlejoinrequest")
    place = reseat.PLACE_NEW.split("AS $function$", 1)[1].rsplit("$function$", 1)[0]
    eligible = operating.SQL.split("CREATE FUNCTION public.circle_eligible(", 1)[1].split(" AS $$", 1)[1].split("$$;", 1)[0]
    mark = "       ELSE public.circle_decision(x.parent_organism_id,"
    yield ("public.circle_eligible(bigint,bigint,timestamptz,timestamptz)",
           eligible, _one(eligible, mark, ELIGIBLE + mark))
    opening = commands.CIRCLE_COMMAND_VALID_CLOCK
    mark = " IF NEW.action='CREATE_DORMANT' AND c.kind='GENERIC' AND ("
    yield "public.circle_command_valid()", opening, _one(opening, mark, OPENING + RESERVED + mark)
    for name, body, branch in (
        ("circlejoinrequest", request, REQUEST),
        ("circleadmissiondecision", decisions.SBG_GUARD_CIRCLEADMISSIONDECISION_CLOCK, DECISION),
        ("circleparticipation", place, PLACE),
    ):
        changed = _one(body, "\nBEGIN\n", "\nBEGIN\n" + branch)
        if name == "circleadmissiondecision":
            changed = _dc_decision(changed)
        yield "public.sbg_guard_" + name + "()", body, changed
    occupancy = decisions.SBG_GUARD_CIRCLEPARTICIPATION_OCCUPANCY_CLOCK
    yield ("public.sbg_guard_circleparticipation_occupancy()", occupancy,
           _one(occupancy, "route IN ('ORDINARY','APPLICATION_MODE')",
                "route IN ('ORDINARY','APPLICATION_MODE','SPECIAL_TAKE_UP')"))

    guard = reseat.COORDINATOR_NEW.split("AS $function$", 1)[1].rsplit("$function$", 1)[0]
    new = _one(guard, "DECLARE office record;", "DECLARE office record; ci_first boolean:=false; ci_proof record;")
    edge = " IF NEW.action='PROPOSE' AND NEW.sequence=1"
    new = _one(new, edge, FIRST_CONTEXT + edge)
    new = _one(new, "office.platform_root AND (office.kind<>'GENERIC' OR public.r_circle_root_qualified",
               "office.platform_root AND ((office.kind<>'GENERIC' AND NOT ("
               "office.kind IN ('FINANCE','OPERATIONS'))) OR public.r_circle_root_qualified")
    new = _one(new, "CASE WHEN office.kind='GENERIC' THEN public.intevia_clock_instant()",
               "CASE WHEN office.kind='GENERIC' OR office.kind IN ('APPLICATION','FINANCE','OPERATIONS') THEN public.intevia_clock_instant()")
    live_place = "    IF public.circle_office_place(office.circle_id,office.membership_id,place_ref,cut,known)"
    new = _one(new, live_place, FIRST_LOOKUP + live_place)
    check = "    IF office.kind='GENERIC' THEN\n       IF NEW.action='ASSIGN' AND"
    new = _one(new, check, FIRST_GUARD + LATER_GUARD + check)
    yield "public.circle_coordinator_event()", guard, new
    holders = operating.SQL.split("CREATE FUNCTION public.circle_holders(", 1)[1].split(" AS $$", 1)[1].split("$$;", 1)[0]
    new = _one(holders, HOLDER_OLD, HOLDER_CASE)
    yield "public.circle_holders(bigint,timestamptz,timestamptz)", holders, new

    # Use the installed restoration definition, including the earlier Board,
    # committee and makeup changes. Replace only the special designation stop.
    _, _, final = next(restoration.activation_edits())
    gate = election.hard.body(final)
    old_stop = " IF c.kind IN ('APPLICATION','FINANCE','OPERATIONS') THEN RETURN 'CIRCLE_G4_DESIGNATION_AUTHORITY'; END IF;"
    yield ("public.circle_activation_problem(bigint,bigint,uuid,text,text,timestamptz,timestamptz,timestamptz)",
           gate, _one(gate, old_stop, SPECIAL_ACTIVATION))
    edge_guard = reseat.GUARD_NEW.split("AS $function$", 1)[1].rsplit("$function$", 1)[0]
    marker = " IF NEW.action='ACTIVATE' THEN"
    yield "public.circle_guard_active_event()", edge_guard, _one(edge_guard, marker, ACTIVATION_EDGE + marker)

    consent = consents.S2B_GUARD_OFFICE_CONSENT_CLOCK
    point = "    IF EXISTS (\n        SELECT 1 FROM public.core_contextualroleassignmentstateevent assigned"
    yield "public.s2b_guard_office_consent()", consent, _one(consent, point, AGREEMENT + point)
    batch = commands.R_ROOT_CIRCLE_BATCH_INPUT_CLOCK
    old_inventory = batch[batch.index(" FOR item IN SELECT"):batch.index(" RETURN NEW;")+len(" RETURN NEW;")]
    yield "public.r_root_circle_batch_input()", batch, _one(batch, old_inventory, CERTIFY)

    label = labels.INSTALL.split("AS $guard$", 1)[1].split("$guard$;", 1)[0]
    old_labels = label[label.index("        IF (SELECT count(*)"):label.index("        RETURN NEW;")+len("        RETURN NEW;")]
    checked = _one(label, old_labels, CERTIFY)
    checked = _one(checked,
                   "    -- r_root_circle_batch_input first proves the exact inventory, founder and origins.\n"
                   "    -- Bind its ten entries to their designated labels without changing old receipts.",
                   "    -- Both receipt checks prove the full inventory. Only the first stamps its time.")
    # Reuse the existing immutable anchor transaction stamp. Never take the
    # GENERIC early return here. The fixed-label collision check still runs.
    stamp = "        v_owner := NEW.parent_organism_id;"
    checked = _one(checked, stamp, stamp + """
        IF NEW.kind IN ('FINANCE','OPERATIONS')
           AND EXISTS (SELECT FROM public.core_livingorganism o WHERE o.id=v_owner AND o.platform_root)
        THEN NEW.label_birth_xid := pg_current_xact_id(); END IF;""")
    # A caller can flush deferred opening checks before inserting a
    # description. A reserved description still has to use its slot key.
    description = "        SELECT * INTO STRICT v_rules FROM public.u4_label_rules("
    checked = _one(checked, description, """
        IF EXISTS (
            SELECT FROM public.core_circle anchor
            JOIN public.core_livingorganism org ON org.id=anchor.parent_organism_id
            CROSS JOIN public.u4h_slots() slot_spec
            CROSS JOIN LATERAL public.u4i_reserved(
                NEW.name,NEW.short_label,slot_spec.full_name,slot_spec.short_label) hit
            WHERE anchor.id=NEW.circle_id AND org.platform_root
              AND (hit.by_name OR hit.by_label)
              AND anchor.circle_uuid<>public.u4h_key(org.organism_id,'R:initial:'||slot_spec.full_name))
        THEN RAISE EXCEPTION 'U4H_ROOT_DESCRIPTION' USING ERRCODE='23514'; END IF;
""" + description)
    yield "public.u4_circle_label_input()", label, checked

    message = messages.INSTALL.split("AS $guard$", 1)[1].split("$guard$;", 1)[0]
    ordinary = """c.kind = 'GENERIC'
           AND NOT EXISTS (SELECT FROM public.cmt_mandates m WHERE m.circle_id = c.id)"""
    widened = "(c.kind IN ('APPLICATION','FINANCE','OPERATIONS') OR (" + ordinary + "))"
    yield "public.u4_join_message_input()", message, _one(message, ordinary, widened)


PAIRS = tuple(_pairs())
TRIGGERS = (
    ("core_officeappointmentconsent", "s2b_office_consent_insert", "s2b_guard_office_consent", False),
    ("core_rootcirclebatch", "r_root_circle_batch_input", "r_root_circle_batch_input", False),
    ("core_rootcirclebatch", "u4_circle_label_inventory", "u4_circle_label_input", False),
    ("core_circlebirthdescription", "u4_circle_label_description", "u4_circle_label_input", False),
    ("core_circlestateevent", "zz_circle_qualified_activation", "circle_guard_active_event", False),
    ("core_contextualroleassignmentstateevent", "circle_coordinator_event", "circle_coordinator_event", False),
    ("core_organismroledefinition", "circle_definition_nomination", "circle_definition_nomination", True),
    ("core_circlestateevent", "circle_command_valid", "circle_command_valid", True),
    ("core_circlejoinrequest", "sbg_circlejoinrequest_validate", "sbg_guard_circlejoinrequest", False),
    ("core_circleadmissiondecision", "sbg_circleadmissiondecision_validate", "sbg_guard_circleadmissiondecision", False),
    ("core_circleparticipation", "sbg_circleparticipation_validate", "sbg_guard_circleparticipation", False),
    ("core_circleparticipation", "sbg_circleparticipation_occupancy", "sbg_guard_circleparticipation_occupancy", True),
    ("core_circlejoinrequest", "sbg_circlejoinrequest_record_time", "s3_assign_record_time", False),
    ("core_circleadmissiondecision", "sbg_circleadmissiondecision_record_time", "s3_assign_record_time", False),
    ("core_circleparticipation", "sbg_circleparticipation_record_time", "s3_assign_record_time", False),
    ("core_circle", "u4_circle_label_anchor", "u4_circle_label_input", False),
    ("core_circlejoinrequest", "u4_join_message_input", "u4_join_message_input", False),
)


def _preflight(editor, reverse):
    with editor.connection.cursor() as cur:
        cur.execute("""LOCK TABLE public.core_circle, public.core_circlestateevent,
            public.core_circlejoinrequest, public.core_circleadmissiondecision,
            public.core_circleparticipation, public.core_organismroledefinition,
            public.core_contextualroleassignment, public.core_contextualroleassignmentstateevent,
            public.core_officeappointmentconsent, public.core_circlebirthdescription, public.core_rootcirclebatch
            IN ACCESS EXCLUSIVE MODE""")
        cur.execute("""SELECT has_schema_privilege('public','CREATE') AND NOT EXISTS (
            SELECT FROM pg_catalog.pg_class t WHERE t.oid='public.core_circleadmissiondecision'::regclass
              AND NOT pg_has_role(t.relowner,'USAGE'))""")
        if cur.fetchone() != (True,):
            raise RuntimeError("0146 needs the migration owner's schema and decision table privileges.")
        for signature, old, new in PAIRS:
            cur.execute("""SELECT pg_has_role(p.proowner,'USAGE') AND NOT p.prosecdef
                        AND p.prokind='f' AND has_function_privilege(p.oid,'EXECUTE')
                        FROM pg_catalog.pg_proc p WHERE p.oid=to_regprocedure(%s)""", [signature])
            if cur.fetchone() != (True,):
                raise RuntimeError(f"0146 requires the installed invoker function and owner rights for {signature}.")
            if election.hard.installed(cur, signature) != (new if reverse else old):
                raise RuntimeError(f"0146 stopped before DDL. Unexpected installed text for {signature}.")
        for signature, body, _ in READERS:
            if election.hard.installed(cur, signature) != (body if reverse else None):
                raise RuntimeError(f"0146 stopped before DDL. Unexpected reader {signature}.")
            if reverse:
                cur.execute("""SELECT pg_has_role(p.proowner,'USAGE') AND NOT p.prosecdef
                            FROM pg_catalog.pg_proc p WHERE p.oid=to_regprocedure(%s)""", [signature])
                if cur.fetchone() != (True,):
                    raise RuntimeError("0146 requires the invoker reader and its owner's rights before reversal.")
        if reseat.records.trigger(cur, "zz_circle_qualified_activation") != reseat.records.GUARD_TRIGGER_NEW:
            raise RuntimeError("0146 stopped before DDL. Check the active-edge trigger and its WHEN condition.")
        for table, trigger, function, deferred in TRIGGERS:
            cur.execute("""SELECT t.tgenabled IN ('O','A') AND t.tgfoid=to_regprocedure(%s)
                     AND t.tgdeferrable=%s AND t.tginitdeferred=%s AND (t.tgtype & 5)=5
                     AND ((t.tgtype & 2)=0)=%s
                     FROM pg_catalog.pg_trigger t WHERE t.tgrelid=to_regclass(%s) AND t.tgname=%s""",
                        ["public." + function + "()", deferred, deferred,
                         deferred or trigger == "circle_coordinator_event", "public." + table, trigger])
            if cur.fetchone() != (True,):
                raise RuntimeError(f"0146 stopped before DDL. Check {trigger}.")
        cur.execute("""SELECT count(*) FROM pg_catalog.pg_constraint
            WHERE conrelid='public.core_circleadmissiondecision'::regclass AND contype='c' AND convalidated
            AND conname IN ('sbg_circledecision_route_ck','sbg_circledecision_route_shape_ck',
                            'sbg_circledecision_transport_ck','sbg_circledecision_outcome_ck')""")
        if cur.fetchone() != (4,):
            raise RuntimeError("0146 requires all four validated decision checks.")
        if reverse:
            cur.execute("""SELECT EXISTS (SELECT FROM public.core_contextualroleassignmentstateevent e
                JOIN public.core_contextualroleassignment a ON a.id=e.assignment_id
                JOIN public.core_circle c ON c.id=a.circle_id
                JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
                WHERE c.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND r.code='COORDINATOR'
                  AND r.scope='CIRCLE' AND e.action='PROPOSE'
                  AND EXISTS (SELECT FROM public.core_contextualroleassignment issuer
                      WHERE issuer.circle_id=c.id AND e.authority_decision_reference=
                        public.circle_office_decision(issuer.assignment_uuid,c.circle_uuid,
                        'NOMINATE:'||a.assignment_uuid||':'||e.evidence_reference,e.actor_id,
                        (SELECT m.identity_id FROM public.core_organismmembership m WHERE m.id=a.membership_id))))""")
            if cur.fetchone()[0]:
                raise RuntimeError("Keep 0146 installed. A later special nomination is recorded.")
            cur.execute("""SELECT EXISTS (SELECT FROM public.core_circlejoinrequest q
                    JOIN public.core_circle c ON c.id=q.circle_id
                    WHERE q.join_message IS NOT NULL AND c.kind IN ('APPLICATION','FINANCE','OPERATIONS'))""")
            if cur.fetchone()[0]:
                raise RuntimeError("Keep 0146 installed. A special Circle request carries a reason.")
            cur.execute("""SELECT EXISTS (SELECT FROM public.core_circleadmissiondecision
                                          WHERE route='SPECIAL_TAKE_UP')""")
            if cur.fetchone()[0]:
                raise RuntimeError("Keep 0146 installed. A special take-up is recorded.")


def prepare(apps, editor):
    _preflight(editor, False)


def prepare_reverse(apps, editor):
    _preflight(editor, True)


def install(apps, editor):
    for _, _, sql in READERS:
        editor.execute(sql, params=None)
    clock.convert(editor, PAIRS)


def uninstall(apps, editor):
    clock.convert(editor, [(sig, new, old) for sig, old, new in reversed(PAIRS)])
    for signature, _, _ in reversed(READERS):
        editor.execute("DROP FUNCTION " + signature, params=None)


def _condition(module, name):
    check, = (op.constraint for op in module.Migration.operations
              if isinstance(op, migrations.AddConstraint) and op.constraint.name == name)
    return check.condition


ROUTE = "sbg_circledecision_route_ck"
SHAPE = "sbg_circledecision_route_shape_ck"
SPECIAL = models.Q(route="SPECIAL_TAKE_UP", constitutional_route="ORG_COORD_NO_VOTE",
                   deciding_party="office:LO_COORDINATOR", deciding_identity__isnull=False,
                   self_decision=True, outcome="ACCEPT")


class Migration(migrations.Migration):
    atomic = True
    dependencies = (("core", "0145_circle_join_message"),)
    operations = (
        migrations.RunPython(prepare, migrations.RunPython.noop),
        migrations.RemoveConstraint("circleadmissiondecision", ROUTE),
        migrations.AddConstraint("circleadmissiondecision", models.CheckConstraint(
            name=ROUTE, condition=models.Q(route__in=(
                "CIRCLE_FOUNDING", "GOVERNANCE_CONSTITUTIONAL", "ORDINARY", "APPLICATION_MODE", "SPECIAL_TAKE_UP")))),
        migrations.RemoveConstraint("circleadmissiondecision", SHAPE),
        migrations.AddConstraint("circleadmissiondecision", models.CheckConstraint(
            name=SHAPE, condition=_condition(election, SHAPE) | SPECIAL)),
        migrations.RunPython(install, uninstall),
        migrations.RunPython(migrations.RunPython.noop, prepare_reverse),
    )
