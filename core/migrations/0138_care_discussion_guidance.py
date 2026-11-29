"""Give one evidence-backed CARE contribution its native reply and composed history event."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

# The next migration extends only this action projection with the accepted offer edit.
ACTIONS = """SELECT receipt,kind,cause,thread_uuid,recorded_at,execution_xid,author,access_epoch,body,payload
 FROM public.c500_guidance_reply"""

SCHEMA = r"""
CREATE TABLE public.core_c500guidance (
    receipt uuid PRIMARY KEY REFERENCES public.core_discpostact(act_uuid) DEFERRABLE INITIALLY DEFERRED,
    kind text NOT NULL CHECK (kind IN ('POLICY_SUGGESTED','POLICY_IN_FORCE','PAYMENT_GAP')),
    cause uuid NOT NULL,
    thread_uuid uuid NOT NULL REFERENCES public.core_discthread,
    cause_at timestamptz NOT NULL, recorded_at timestamptz NOT NULL, execution_xid xid8 NOT NULL,
    office_observation uuid REFERENCES public.core_careofficeobservation(event_uuid),
    CHECK ((kind='PAYMENT_GAP') = (office_observation IS NOT NULL)),
    UNIQUE (kind,cause,thread_uuid)
);

CREATE UNIQUE INDEX c500_one_payment_gap ON public.core_c500guidance(thread_uuid)
 WHERE kind='PAYMENT_GAP';

-- EK: Unicode currency symbols followed by digits, and the word approve.
-- TODO(CARE): governed special-word vocabulary (e.g. pounds, dollars) in the later CARE unit.
CREATE FUNCTION public.c500_payment_signal(words text) RETURNS boolean LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT words ~* '\mapprove\M' AND words COLLATE "C" ~ '[$¢£¤¥֏؋߾߿৲৳৻૱௹฿៛₠₡₢₣₤₥₦₧₨₩₪₫€₭₮₯₰₱₲₳₴₵₶₷₸₹₺₻₼₽₾₿⃀꠸﷼﹩＄￠￡￥￦𑿝𑿞𑿟𑿠𞋿𞲰][0-9]'
$$;

-- Return evidence only for one live human opening and one current office provision.
-- Count qualifying provisions before joining receipts: missing history cannot disambiguate two sources.
CREATE FUNCTION public.c500_payment_gap(topic uuid, edition uuid)
RETURNS TABLE(observation uuid, changed_at timestamptz) LANGUAGE sql STABLE AS $$
 WITH opening AS (
  SELECT t.thread_uuid,t.board_uuid,b.organism_id,lo.organism_id AS owner_uuid,
         a.actor_id,a.actor_epoch,a.recorded_at,d.markdown,public.intevia_clock_statement() AS cut
  FROM public.discp_threads t JOIN public.core_discboard b USING(board_uuid)
  JOIN public.core_livingorganism lo ON lo.id=b.organism_id
  JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
  JOIN public.core_discpostversion v ON v.version_uuid=p.version_uuid
  JOIN public.core_discpostact a ON a.act_uuid=v.act_uuid AND a.actor_id=p.author_id
  JOIN public.core_discbody d ON d.version_uuid=v.version_uuid
  WHERE t.thread_uuid=topic AND v.version_uuid=edition AND a.operation IN ('START','EDIT')
    AND public.c500_payment_signal(d.markdown)
    AND public.c500_origin_ok(b.organism_id,b.board_uuid,ROW('LIVE_PAYMENT',topic,NULL)::public.c500_origin)
    AND NOT public.c500_governed_topic(topic) AND public.c500_recovery_state(b.organism_id)='OPEN'
 ), evidence AS (
  SELECT q.*,p.recorded_at AS changed_at, count(*) OVER () AS matches
  FROM opening p
  JOIN public.core_organismroledefinition office ON office.living_organism_id=p.organism_id
    AND office.scope='LIVING_ORGANISM' AND office.kind='BOARD_OFFICE' AND office.code='TREASURER' AND office.active
  CROSS JOIN LATERAL public.care_alpha_treasurer_qualify(p.owner_uuid,office.role_uuid,
          p.actor_id,p.actor_epoch,p.cut,true) q
  WHERE q.may_create
    AND public.c500_revision_current(p.organism_id,
         ROW('REVISION',q.binding_uuid,q.library_version_id,q.library_version_id)::public.c500_basis,p.cut)
    AND NOT EXISTS (
      SELECT FROM public.core_organismroledefinition other
      WHERE other.living_organism_id=p.organism_id AND other.scope='LIVING_ORGANISM'
        AND other.kind='BOARD_OFFICE' AND other.active AND other.code<>office.code
        AND strpos(' '||regexp_replace(lower(p.markdown),'[^[:alnum:]]+',' ','g')||' ',
                   ' '||replace(lower(other.code),'_',' ')||' ')>0)
 )
 SELECT o.event_uuid,q.changed_at FROM evidence q
 JOIN public.core_careofficeobservation o
   ON (o.organism_id,o.definition_uuid,o.provision_uuid,o.binding_uuid,o.library_version_id,
       o.adoption_uuid,o.locator,o.clause_text,o.observation_kind)=
      (q.organism_id,q.definition_uuid,q.provision_uuid,q.binding_uuid,q.library_version_id,
       q.adoption_uuid,q.locator,q.clause_text,q.observation_kind)
 JOIN public.core_livingorganismevent e ON e.event_uuid=o.event_uuid AND e.living_organism_id=o.organism_id
   AND e.action='RECORD_CARE_OFFICE_OBSERVATION'
 WHERE q.matches=1
$$;

-- The owner lock is held by the native post command. Requiring its very own
-- event at the head also prevents retrospective delivery after restore, re-enable
-- or an unrelated command in the same outer transaction.
CREATE FUNCTION public.c500_fresh_payment_gap(topic uuid, edition uuid)
RETURNS TABLE(observation uuid, changed_at timestamptz) LANGUAGE sql STABLE AS $$
 SELECT g.observation,g.changed_at FROM public.core_discpostversion v
 JOIN public.core_discpostact a ON a.act_uuid=v.act_uuid AND a.execution_xid=pg_current_xact_id()
 JOIN public.core_discboard b USING(board_uuid)
 JOIN public.core_livingorganism lo ON lo.id=b.organism_id
 JOIN public.core_livingorganismevent e ON e.id=lo.head_event_id AND e.event_uuid=a.act_uuid
 JOIN public.core_discbody d ON d.version_uuid=v.version_uuid
 LEFT JOIN public.core_discbody prior ON prior.version_uuid=v.predecessor
 CROSS JOIN LATERAL public.c500_payment_gap(topic,v.version_uuid) g
 WHERE v.version_uuid=edition AND (prior.version_uuid IS NULL OR
   lower(btrim(regexp_replace(d.markdown,'[[:space:]]+',' ','g'))) <>
   lower(btrim(regexp_replace(prior.markdown,'[[:space:]]+',' ','g'))))
$$;

-- Both branches resolve a typed fact from existing immutable records. A mere
-- signature cannot announce a proposal; only the adopted binding can announce force.
CREATE VIEW public.c500_guidance_causes AS
 WITH delivery AS MATERIALIZED (SELECT public.intevia_clock_instant() AS cut)
 SELECT 'POLICY_SUGGESTED'::text AS kind,p.proposal_id AS cause,p.proposal_id,
        start_act.recorded_at AS cause_at, NULL::uuid AS applied_binding
 FROM public.core_policyproposalstart p JOIN public.core_discthread t USING(thread_uuid)
 JOIN public.core_discpostact start_act ON start_act.act_uuid=t.creation_act
 UNION ALL
 SELECT 'POLICY_IN_FORCE',a.act_uuid,p.proposal_id,adoption.effective_at,b.binding_uuid
 FROM public.core_policyproposalstart p JOIN public.core_cqact a USING(thread_uuid)
 JOIN public.core_organismlawbinding b ON b.binding_uuid=a.act_uuid AND b.organism_id=a.organism_id
 JOIN public.core_livingorganismevent adoption ON adoption.id=b.adoption_event_id
 JOIN public.core_cqact impl ON impl.act_uuid=adoption.event_uuid AND impl.thread_uuid=p.thread_uuid
 CROSS JOIN delivery
 WHERE a.operation='SETTLE' AND a.facts->>'disposition'='APPLIED'
   AND a.facts#>>'{domain_plan,instrument,kind}'='PUBLISH_AND_ADOPT_POLICY'
   AND a.facts#>>'{domain_plan,instrument,policy}'=p.proposal_id::text
   AND a.facts#>>'{domain_plan,version}'=b.version_id::text
   AND impl.operation='IMPLEMENT' AND impl.request->>'result'=a.act_uuid::text
   AND impl.execution_xid=a.execution_xid
   AND a.execution_xid<>pg_current_xact_id()
   AND public.l_visible_window(b,delivery.cut,delivery.cut);

-- The retry selector and the locked writer consult the same delivery facts.
CREATE VIEW public.c500_followup_candidates AS
SELECT evidence.kind,evidence.cause,evidence.cause_at,evidence.proposal_id,h.organism_id,h.origin_thread AS destination
 FROM public.c500_guidance_causes evidence
 JOIN public.core_policyproposalstart start_row USING(proposal_id)
 JOIN public.core_heldpolicyproposal h ON h.request_uuid=start_row.proposal_id
 JOIN public.discp_threads proposal ON proposal.thread_uuid=start_row.thread_uuid
 JOIN public.discp_threads target ON target.thread_uuid=h.origin_thread
 JOIN public.discp_posts target_open ON target_open.thread_uuid=target.thread_uuid AND target_open.post_number=1
 JOIN public.discp_posts source_open ON source_open.thread_uuid=proposal.thread_uuid AND source_open.post_number=1
 JOIN public.core_cqact result ON result.act_uuid=h.origin_result AND result.operation='SETTLE'
   AND result.thread_uuid=h.origin_thread AND result.board_uuid=h.board_uuid
 JOIN public.disc_categories src ON src.category_uuid=proposal.category_uuid
 JOIN public.disc_categories dst ON dst.category_uuid=target.category_uuid
 JOIN public.core_livingorganismevent born ON born.living_organism_id=h.organism_id
   AND born.event_uuid=CASE WHEN evidence.kind='POLICY_SUGGESTED' THEN proposal.creation_act
                            ELSE evidence.cause END
 WHERE h.origin_kind='RESULT' AND NOT src.retired AND NOT dst.retired
   AND (src.access_level=dst.access_level OR dst.access_level='COORDINATORS'
        OR src.access_level='PROBATIONARY')
   AND h.origin_thread=target.thread_uuid AND proposal.thread_uuid<>target.thread_uuid
   AND target.board_uuid=h.board_uuid AND proposal.board_uuid=h.board_uuid
   AND NOT EXISTS(SELECT FROM public.cq_phases phase
                  WHERE phase.thread_uuid IN (target.thread_uuid,proposal.thread_uuid)
                    AND phase.phase IN ('CLARITY','VOTING'))
   AND NOT EXISTS (
     SELECT FROM public.core_discpostact m
     JOIN public.core_livingorganismevent e ON e.event_uuid=m.act_uuid
     WHERE e.living_organism_id=h.organism_id AND e.sequence>born.sequence
       AND m.payload->>'thread' IN (proposal.thread_uuid::text,target.thread_uuid::text)
       AND (m.operation='REOPEN' OR
           (m.operation='RESTORE' AND m.payload->>'post'
            IN (target_open.post_uuid::text,source_open.post_uuid::text))))
   AND (evidence.kind<>'POLICY_SUGGESTED' OR public.c500_revision_current(
     h.organism_id,ROW(h.basis_kind,h.binding_id,h.head_id,h.text_basis_id)::public.c500_basis,
     public.intevia_clock_instant()))
   AND (evidence.kind<>'POLICY_SUGGESTED' OR NOT EXISTS (
     SELECT FROM public.core_cqact settled WHERE settled.thread_uuid=proposal.thread_uuid
     AND (settled.operation IN ('NO_BALLOT','CLOSE') OR
          (settled.operation='SETTLE' AND settled.facts->'count'->>'kind'<>'QUALIFIED'
           AND NOT coalesce((settled.facts->>'restart')::boolean,false)))))
   -- Turning assistance back on starts a new delivery period. Old causes never replay.
   AND NOT EXISTS (
     SELECT FROM public.core_careassistancesettingact on_act
     JOIN public.core_careassistancesettingact off_act ON off_act.act_uuid=on_act.predecessor AND NOT off_act.enabled
     JOIN public.core_livingorganismevent e ON e.event_uuid=on_act.act_uuid
     WHERE on_act.organism_id=h.organism_id AND on_act.enabled AND e.sequence>born.sequence);

-- The caller supplies no identity, words, source link, timestamp or post number.
-- Cross-Topic updates resolve a started or adopted revision; the in-Topic offer
-- resolves the exact human opening and a separately recorded vacancy observation.
CREATE FUNCTION public.c500_guidance_input() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE owner_uuid uuid; owner_id bigint; stamp timestamptz:=public.intevia_clock_statement();
BEGIN
    SELECT b.organism_id,lo.organism_id INTO owner_id,owner_uuid FROM public.discp_threads t
    JOIN public.core_discboard b USING(board_uuid) JOIN public.core_livingorganism lo ON lo.id=b.organism_id
    WHERE t.thread_uuid=NEW.thread_uuid;
    IF owner_uuid IS NULL THEN RAISE EXCEPTION 'C500_GUIDANCE_SOURCE' USING ERRCODE='23514'; END IF;
    PERFORM public.s015_lock_organisms(ARRAY[owner_uuid]);
    PERFORM public.c500_require_open(owner_id);
    IF (NEW.kind IS NULL OR NEW.kind NOT IN ('POLICY_SUGGESTED','POLICY_IN_FORCE','PAYMENT_GAP'))
       OR NEW.office_observation IS NOT NULL OR NEW.receipt IS NOT NULL OR NEW.cause_at IS NOT NULL OR NEW.recorded_at IS NOT NULL
       OR NEW.execution_xid IS NOT NULL THEN
        RAISE EXCEPTION 'C500_GUIDANCE_INPUT' USING ERRCODE='23514';
    END IF;
    IF NEW.kind='PAYMENT_GAP' THEN
        SELECT g.observation,g.changed_at INTO NEW.office_observation,NEW.cause_at
        FROM public.c500_fresh_payment_gap(NEW.thread_uuid,NEW.cause) g;
    ELSE
        SELECT admitted.cause_at INTO NEW.cause_at FROM public.c500_followup_candidates admitted
        JOIN public.core_policyproposalstart started ON started.proposal_id=admitted.proposal_id
        JOIN public.discp_threads proposal ON proposal.thread_uuid=started.thread_uuid
        JOIN public.discp_threads target ON target.thread_uuid=admitted.destination
        JOIN public.discp_posts target_open ON target_open.thread_uuid=target.thread_uuid AND target_open.post_number=1
        JOIN public.discp_posts source_open ON source_open.thread_uuid=proposal.thread_uuid AND source_open.post_number=1
        WHERE (admitted.organism_id,admitted.destination,admitted.kind,admitted.cause)=
              (owner_id,NEW.thread_uuid,NEW.kind,NEW.cause)
          AND NOT target.closed AND NOT target_open.author_hidden AND NOT target_open.coordinator_hidden
          AND NOT proposal.closed AND NOT source_open.author_hidden AND NOT source_open.coordinator_hidden
          AND NOT EXISTS(SELECT FROM public.core_policyproposalend ended WHERE ended.thread_uuid=proposal.thread_uuid)
          -- The choice takes effect immediately. Read the latest committed version after the owner lock:
          -- the statement can have started before a competing Off command obtained its execution stamp.
          AND coalesce((SELECT enabled FROM public.core_careassistancesettingact setting
                        WHERE setting.organism_id=owner_id ORDER BY version DESC LIMIT 1),true);
    END IF;
    IF NEW.cause_at IS NULL THEN RAISE EXCEPTION 'C500_GUIDANCE_SOURCE' USING ERRCODE='23514'; END IF;
    NEW.receipt:=gen_random_uuid(); NEW.recorded_at:=stamp; NEW.execution_xid:=pg_current_xact_id();
    RETURN NEW;
END $$;
CREATE TRIGGER c500_guidance_input BEFORE INSERT ON public.core_c500guidance
    FOR EACH ROW EXECUTE FUNCTION public.c500_guidance_input();
CREATE TRIGGER c500_keep BEFORE UPDATE OR DELETE ON public.core_c500guidance
    FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER c500_keep_all BEFORE TRUNCATE ON public.core_c500guidance
    FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE VIEW public.c500_guidance_reply AS
SELECT g.*, i.id AS author, i.access_epoch, b.organism_id, words.body,
       jsonb_build_object('operation','REPLY','request',g.receipt,'post',g.receipt,
         'thread',g.thread_uuid,'category',t.category_uuid,'board',b.board_uuid,
         'circle',c.circle_uuid,'organism',lo.organism_id,'care_guidance',g.receipt,
         'body_fingerprint',public.discp_body_fingerprint(words.body)) AS payload
FROM public.core_c500guidance g JOIN public.discp_threads t USING(thread_uuid)
JOIN public.core_discboard b USING(board_uuid) JOIN public.core_circle c ON c.id=b.circle_id
JOIN public.core_livingorganism lo ON lo.id=b.organism_id
JOIN public.core_identity i ON i.identity_id='b79c7d99-67b3-4dd0-8ab7-ee1328d1e183'
JOIN public.core_identityresolution r ON r.identity_id=i.id AND r.credential_link=i.credential_id
CROSS JOIN LATERAL (SELECT CASE g.kind WHEN 'POLICY_SUGGESTED'
  THEN 'A Policy revision was suggested following this decision.'
  WHEN 'PAYMENT_GAP' THEN 'CARE recorded an observation about the office that approves this payment.'
  WHEN 'POLICY_IN_FORCE' THEN 'The Policy revision suggested following this decision has been adopted.' END AS body) words;

CREATE VIEW public.c500_guidance_actions AS """ + ACTIONS + r""";

CREATE FUNCTION public.c500_guidance_source(args jsonb, person bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT jsonb_build_object('kind','CARE_GUIDANCE','event',g.kind,'cause',g.cause,'receipt',g.receipt)
 FROM public.c500_guidance_actions g WHERE g.receipt=(args->>'care_guidance')::uuid
 AND g.author=person AND g.execution_xid=pg_current_xact_id() AND g.payload=args
$$;
CREATE FUNCTION public.c500_guidance_principal(event_key uuid, person bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS (SELECT FROM public.c500_guidance_actions g JOIN public.core_discpostact a ON a.act_uuid=g.receipt
  WHERE g.receipt=event_key AND g.author=person AND a.actor_id=g.author AND a.actor_epoch=g.access_epoch
    AND g.execution_xid=pg_current_xact_id() AND a.execution_xid=g.execution_xid AND a.payload=g.payload
    AND a.authority_source=public.c500_guidance_source(a.payload,person))
$$;
-- The history matcher verifies committed facts. The writer above still requires this transaction.
CREATE FUNCTION public.c500_guidance_recorded(event_key uuid, person bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.c500_guidance_actions g JOIN public.core_discpostact a ON a.act_uuid=g.receipt
  WHERE g.receipt=event_key AND g.author=person AND a.actor_id=g.author AND a.execution_xid=g.execution_xid
    AND a.payload=g.payload AND a.authority_source=jsonb_build_object(
      'kind','CARE_GUIDANCE','event',g.kind,'cause',g.cause,'receipt',g.receipt))
$$;
CREATE FUNCTION public.c500_guidance_post() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE g public.c500_guidance_reply;
BEGIN
 SELECT * INTO STRICT g FROM public.c500_guidance_reply WHERE receipt=NEW.receipt;
 PERFORM public.discp_execute(g.payload,g.body,g.author,g.access_epoch,g.recorded_at);
 RETURN NULL;
END $$;
CREATE TRIGGER c500_guidance_post AFTER INSERT ON public.core_c500guidance
 FOR EACH ROW EXECUTE FUNCTION public.c500_guidance_post();

CREATE FUNCTION public.c500_guidance_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM public.c500_guidance_reply g JOIN public.core_discpost p ON p.creation_act=g.receipt
   JOIN public.core_discpostversion v ON v.act_uuid=g.receipt AND v.post_uuid=p.post_uuid
   JOIN public.core_discbody d ON d.version_uuid=v.version_uuid
   JOIN public.core_livingorganismevent e ON e.event_uuid=g.receipt AND e.living_organism_id=g.organism_id
   WHERE g.receipt=NEW.receipt AND p.thread_uuid=g.thread_uuid AND p.author_id=g.author
   AND v.version_number=1 AND d.markdown=g.body AND public.discp_event_matches(e)
   AND public.c500_guidance_principal(g.receipt,p.author_id)) THEN
    RAISE EXCEPTION 'C500_GUIDANCE_PAIR' USING ERRCODE='23514';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER c500_guidance_complete AFTER INSERT ON public.core_c500guidance
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.c500_guidance_complete();

CREATE FUNCTION public.c500_record_guidance(p_kind text,p_cause uuid,p_thread uuid)
RETURNS uuid LANGUAGE plpgsql VOLATILE AS $$
DECLARE saved uuid;
BEGIN
 PERFORM public.s015_lock_organisms(ARRAY[lo.organism_id]) FROM public.discp_threads t
 JOIN public.core_discboard b USING(board_uuid) JOIN public.core_livingorganism lo ON lo.id=b.organism_id
 WHERE t.thread_uuid=p_thread;
 SELECT receipt INTO saved FROM public.core_c500guidance WHERE (kind,cause,thread_uuid)=(p_kind,p_cause,p_thread);
 IF FOUND THEN RETURN saved; END IF;
 INSERT INTO public.core_c500guidance(kind,cause,thread_uuid) VALUES(p_kind,p_cause,p_thread) RETURNING receipt INTO saved;
 RETURN saved;
END $$;
-- Only the fresh native START/EDIT exit calls this. A replay, read or moderation act cannot backfill.
CREATE FUNCTION public.c500_offer_payment(topic uuid, edition uuid) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM public.core_c500guidance WHERE thread_uuid=topic AND kind='PAYMENT_GAP') THEN RETURN; END IF;
 IF EXISTS(SELECT FROM public.c500_fresh_payment_gap(topic,edition)) THEN
   PERFORM public.c500_record_guidance('PAYMENT_GAP',edition,topic);
 END IF;
END $$;

"""

UNDO = """
DROP FUNCTION public.c500_offer_payment(uuid,uuid),public.c500_record_guidance(text,uuid,uuid);
DROP FUNCTION public.c500_fresh_payment_gap(uuid,uuid);
DROP FUNCTION public.c500_payment_gap(uuid,uuid),public.c500_payment_signal(text);
DROP TRIGGER c500_guidance_complete ON public.core_c500guidance;
DROP TRIGGER c500_guidance_post ON public.core_c500guidance;
DROP FUNCTION public.c500_guidance_complete(),public.c500_guidance_post(),
 public.c500_guidance_principal(uuid,bigint),public.c500_guidance_source(jsonb,bigint);
DROP FUNCTION public.c500_guidance_recorded(uuid,bigint);
DROP VIEW public.c500_guidance_actions;
DROP VIEW public.c500_followup_candidates;
DROP VIEW public.c500_guidance_reply,public.c500_guidance_causes;
DROP TABLE public.core_c500guidance;
DROP FUNCTION public.c500_guidance_input();
"""

# Each exception below has the same immutable receipt as its authority. The
# ordinary audience, active human identity and transport event remain on their
# existing paths. CARE never holds the Actor place on the history event.
NATIVE = "public.discp_execute(jsonb,text,bigint,bigint,timestamptz)"
SOURCE = "public.discp_source(jsonb,bigint,timestamptz)"
MATCHES = "public.discp_event_matches(public.core_livingorganismevent)"
WRITER = (
    "public.s015_append_event(text,bigint,text,text,timestamptz,timestamptz,timestamptz,"
    "bigint,bigint,text,text,text,text,jsonb,timestamptz,uuid,bigint,integer,bigint,text,text)"
)
HUMAN = "i.access_state='active' AND u.is_active"
AUDIENCE = "AND public.disc_audience(v_board.organism_id,v_board.circle_id,p_actor,c.access_level,v_stamp)"
ROLE = " ELSIF actor=care_pk THEN"
POST_ENVELOPE = (
    """ IF is_command AND token='core_livingorganism' AND action_name='RECORD_DISCUSSION_POST' THEN"""
)
MODE = """p_event.actor_state='LIVING_ORGANISM'
 AND p_event.actor_capacity='STANDING' AND p_event.actor_id IS NULL AND p_event.actor_access_epoch IS NULL
 AND p_event.entry_mode='TRANSPORT'"""
CARE_MODE = """p_event.actor_state='NONE' AND p_event.actor_capacity='NA_NO_PARTY'
 AND p_event.actor_id IS NULL AND p_event.actor_access_epoch IS NULL AND p_event.entry_mode='COMPOSED'
 AND p_event.composing_rule_state='REFERENCE' AND p_event.composing_rule_reference='C1-500:CARE:GUIDANCE'
 AND p_event.composer_state='REFERENCE' AND p_event.composer_identity_id=a.actor_id"""
RULES = (
    (
        SOURCE,
        "790d5808924fefda997ce7c0df0ce96718e9c59756662f81dca18db171716966",
        " PERFORM public.discp_scope(p_payload);",
        """ PERFORM public.discp_scope(p_payload);
 IF p_payload ? 'care_guidance' THEN RETURN public.c500_guidance_source(p_payload,p_person); END IF;""",
    ),
    (
        NATIVE,
        "e38ca1bcb5fd9e998b2990a6d9a7f5754ee668551a32420b36fed5d7c87c7b46",
        AUDIENCE,
        "AND (" + AUDIENCE[4:] + " OR public.c500_guidance_source(p_payload,p_actor) IS NOT NULL)",
        (
            "\n RETURN jsonb_build_object('act',v_key,'thread',v_thread,'post',v_post,'version'",
            "\n IF v_op IN ('START','EDIT') AND public.c500_payment_signal(p_body) THEN"
            " PERFORM public.c500_offer_payment(v_thread,v_key); END IF;"
            "\n RETURN jsonb_build_object('act',v_key,'thread',v_thread,'post',v_post,'version'",
        ),
    ),
    (
        "public.discp_complete()",
        "f498077c62d02979f376941bd1e019baad0d5d5b400c2f3d7d5358d6e8a776d0",
        HUMAN,
        "(" + HUMAN + " OR public.c500_guidance_principal(v_act.act_uuid,i.id))",
    ),
    (
        WRITER,
        "178f390dac44dcb0970f7bff895f7e766d6554214358145dce554320b913d7e0",
        ROLE,
        """ ELSIF actor=care_pk AND NOT (is_command AND token='core_livingorganism'
       AND action_name='RECORD_DISCUSSION_POST' AND public.c500_guidance_principal(command_event,actor)) THEN""",
        (
            POST_ENVELOPE,
            """ IF is_command AND token='core_livingorganism' AND action_name='RECORD_DISCUSSION_POST'
    AND public.c500_guidance_principal(command_event,actor) THEN
   IF command_rule IS NOT NULL OR deadline IS NOT NULL OR access_epoch IS NOT NULL
      OR at_time IS DISTINCT FROM public.intevia_clock_statement() OR prior IS DISTINCT FROM outcome THEN
       RAISE EXCEPTION 'C500_GUIDANCE_EVENT' USING ERRCODE='23514'; END IF;
   values_:=values_||jsonb_build_object('actor_state','NONE','actor_id',NULL,'actor_access_epoch',NULL,
       'actor_capacity','NA_NO_PARTY','entry_mode','COMPOSED','composer_state','REFERENCE',
       'composer_identity_id',actor,'composing_rule_state','REFERENCE','composing_rule_reference','C1-500:CARE:GUIDANCE');
 ELSIF is_command AND token='core_livingorganism' AND action_name='RECORD_DISCUSSION_POST' THEN""",
        ),
    ),
    (
        "public.s3fu_guard_gateway_effect()",
        "fabd17c8077316ff678aa4e97f2150b1412f46772ab6f0874883b6d760e79a77",
        "    ELSIF NEW.composer_identity_id=care_pk OR NEW.enterer_identity_id=care_pk THEN",
        """    ELSIF NEW.action='RECORD_DISCUSSION_POST' AND TG_RELID='public.core_livingorganismevent'::regclass
       AND NEW.composer_identity_id=care_pk AND NEW.enterer_identity_id=care_pk
       AND public.c500_guidance_principal(NEW.event_uuid,care_pk) THEN
       NULL; -- Continue to the ordinary event matcher below.
    ELSIF NEW.composer_identity_id=care_pk OR NEW.enterer_identity_id=care_pk THEN""",
    ),
    (
        MATCHES,
        "8639a77f7bd40e7661a04d818061bfa752a552e5353510923acd10608cdd7d51",
        MODE,
        "CASE WHEN public.c500_guidance_recorded(a.act_uuid,a.actor_id) THEN ("
        + CARE_MODE
        + ") ELSE ("
        + MODE
        + " AND p_event.composer_state='NA_TRANSPORT' AND p_event.composing_rule_state='NA_TRANSPORT') END",
        (
            "a.execution_xid=pg_current_xact_id() AND p_event.action",
            "(a.execution_xid=pg_current_xact_id() OR public.c500_guidance_recorded(a.act_uuid,a.actor_id)) AND p_event.action",
        ),
        (
            " AND p_event.composing_rule_state='NA_TRANSPORT' AND p_event.composer_state='NA_TRANSPORT'\n AND p_event.effective_until_state",
            " AND p_event.effective_until_state",
        ),
    ),
)


def install(apps, schema_editor):
    schema_editor.execute(SCHEMA)
    edit_rules(schema_editor, RULES, forward=True)


def uninstall(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS(SELECT FROM public.core_c500guidance)")
        if cursor.fetchone()[0]:
            raise RuntimeError("Recorded CARE replies still need their cause and history proof.")
    edit_rules(schema_editor, RULES, forward=False)
    schema_editor.execute(UNDO)


class Migration(migrations.Migration):
    dependencies = (("core", "0137_joint_settlement_commit_proof"),)
    operations = (migrations.RunPython(install, uninstall),)
