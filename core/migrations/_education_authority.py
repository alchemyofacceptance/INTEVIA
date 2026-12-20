"""Create the tables, functions and triggers that record and protect Education authority and decisions."""
# Forward storage for the Education remit. No application imports in historical DDL.
SQL = r"""
CREATE TABLE public.core_educationauthority (
    organisation_id bigint PRIMARY KEY REFERENCES public.core_livingorganism,
    reference uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    subject text NOT NULL DEFAULT 'EDUCATION' CHECK (subject='EDUCATION'),
    birth uuid REFERENCES public.core_lobirthingsnapshot(snapshot_uuid),
    basis jsonb NOT NULL,
    installed_at timestamptz NOT NULL
);

CREATE TABLE public.core_educationdecision (
    reference uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organisation_id bigint NOT NULL REFERENCES public.core_educationauthority,
    ordinal bigint NOT NULL CHECK (ordinal>0),
    request uuid NOT NULL,
    actor_id bigint NOT NULL REFERENCES public.core_identity,
    actor_epoch bigint NOT NULL,
    target uuid NOT NULL REFERENCES public.core_circle(circle_uuid) DEFERRABLE INITIALLY DEFERRED,
    chair uuid NOT NULL REFERENCES public.core_identity(identity_id),
    purpose text NOT NULL CHECK (length(purpose) BETWEEN 1 AND 240
        AND btrim(purpose)=purpose AND purpose ~ '[^[:space:]]' AND purpose !~ '[[:cntrl:]]'),
    scope text NOT NULL CHECK (scope IN ('DELIVERY','SETTINGS','BOTH','DEFAULT','RECLAIM')),
    forming boolean NOT NULL,
    prior_delivery uuid UNIQUE REFERENCES public.core_educationdecision,
    prior_settings uuid UNIQUE REFERENCES public.core_educationdecision,
    source_act uuid UNIQUE REFERENCES public.core_cqact,
    mandate uuid REFERENCES public.core_organismlawbinding,
    preview jsonb NOT NULL,
    evidence jsonb NOT NULL,
    approved_at timestamptz NOT NULL,
    effective_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL,
    UNIQUE(organisation_id,ordinal), UNIQUE(actor_id,request)
);

CREATE FUNCTION public.education_package(org bigint,t timestamptz)
RETURNS jsonb LANGUAGE sql STABLE STRICT AS $pkg$
 SELECT jsonb_build_object('tier',CASE WHEN o.platform_root THEN 'ROOT'
    WHEN e.id IS NULL THEN 'FREE'
    WHEN e.source='COMPLIMENTARY' AND e.basis='BETA_OPT_IN' THEN 'BETA'
    ELSE 'SUBSCRIBER' END,'entitlement',e.entitlement_uuid)
 FROM public.core_livingorganism o
 LEFT JOIN LATERAL (
   SELECT * FROM public.core_organismentitlement a
   WHERE a.living_organism_id=o.id AND a.effective_at<=t AND
     (a.effective_until IS NULL OR t<a.effective_until OR
       (a.source='PAID' AND t<a.effective_until+interval '7 days'))
   ORDER BY a.effective_at DESC,a.recorded_at DESC,a.id DESC LIMIT 1
 ) e ON true WHERE o.id=org
$pkg$;

-- Known time and effective time are separate even when the caller uses one live cut.
CREATE FUNCTION public.education_route(org bigint,t timestamptz,k timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE STRICT AS $route$
DECLARE board bigint; edge record; voting boolean;
BEGIN
 IF public.s015_fold_effective_state('core_livingorganism',org,t,k) IS DISTINCT FROM 'ACTIVE'
 THEN RETURN NULL; END IF;
 board:=public.cq3_board(org,t,k);
 SELECT e.event_uuid,e.effective_at,c.circle_uuid,e.resulting_state,e.circle_id INTO edge
 FROM public.core_circle c JOIN public.core_circlestateevent e ON e.circle_id=c.id
 WHERE c.parent_organism_id=org AND c.kind='GOVERNANCE'
   AND e.effective_at<=t AND e.recorded_at<=k AND e.received_at<=k
   AND (e.sequence=1 OR e.prior_state IS DISTINCT FROM e.resulting_state)
   AND (board IS NULL OR (c.id=board AND e.action='ACTIVATE'))
 ORDER BY e.effective_at DESC,e.sequence DESC,e.id DESC LIMIT 1;
 IF board IS NOT NULL THEN
   IF edge.resulting_state IS DISTINCT FROM 'ACTIVE' THEN RETURN NULL; END IF;
   RETURN jsonb_build_object('route','BOARD','board',board,'holder',edge.circle_uuid,
                             'epoch',edge.event_uuid,'since',edge.effective_at);
 END IF;
 IF edge.resulting_state='ACTIVE' THEN RETURN NULL; END IF;
 voting:=(public.cq_settings_values_at(org,t,k)->>'enabled')::boolean;
 IF voting IS NULL THEN RETURN NULL; END IF;
 RETURN jsonb_build_object('route',CASE WHEN voting THEN 'MEMBERS' ELSE 'COORDINATOR' END,
                           'epoch',edge.event_uuid,'since',edge.effective_at);
END $route$;

-- The default follows the actual Board event, even before a first write.
-- Never resurrect a pre-takeover decision after loss and reactivation.
CREATE FUNCTION public.education_current(org bigint,t timestamptz,k timestamptz)
RETURNS jsonb LANGUAGE sql STABLE STRICT AS $current$
 WITH authority AS MATERIALIZED (SELECT public.education_route(org,t,k) AS basis),
 history AS MATERIALIZED (
   SELECT d.* FROM public.core_educationdecision d, authority a
   WHERE d.organisation_id=org AND d.effective_at<=t AND d.recorded_at<=k
     AND d.preview#>'{authority,epoch}' = a.basis->'epoch'
 ), live AS (
   SELECT d.*, c.id AS circle_key,
     (public.s015_fold_effective_state('core_circle',c.id,t,k)='ACTIVE'
       AND EXISTS (SELECT FROM public.circle_holders(c.id,t,k))
       AND (d.mandate IS NULL OR (public.cmt_live(d.mandate,t,k)
        AND EXISTS (SELECT FROM public.core_contextualroleassignment r
          JOIN public.core_organismmembership m ON m.id=r.membership_id
          JOIN public.circle_holders(c.id,t,k) h ON h.person=m.identity_id
          WHERE r.id=public.cmt_chair_at(d.mandate,t,k) AND r.circle_id=c.id)))) AS seated
   FROM history d JOIN public.core_circle c ON c.circle_uuid=d.target
 ), grants AS (
   SELECT d.* FROM live d WHERE d.scope IN ('DELIVERY','BOTH')
    AND d.ordinal>=coalesce((SELECT max(n.ordinal) FROM history n
                             WHERE n.evidence->>'retained_free'='true'),0)
    AND NOT EXISTS (SELECT FROM history n WHERE n.prior_delivery=d.reference)
 ), holder AS (
   SELECT d.* FROM live d WHERE d.scope IN ('SETTINGS','BOTH')
    AND NOT EXISTS (SELECT FROM history n WHERE n.prior_settings=d.reference)
 )
 SELECT jsonb_build_object('authority',basis,
    'version',coalesce((SELECT max(ordinal) FROM public.core_educationdecision
        WHERE organisation_id=org AND effective_at<=t AND recorded_at<=k),0),
    'grants',coalesce((SELECT jsonb_object_agg(target,jsonb_build_object(
       'decision',reference,'operating',coalesce(seated,false),'mandate',mandate,
       'tier',preview#>>'{package,tier}')) FROM grants),'{}'::jsonb),
    'delivery_default',CASE WHEN NOT EXISTS(SELECT FROM grants) THEN basis->'holder' END,
    'settings',coalesce((SELECT jsonb_build_object('decision',reference,'holder',target,
       'operating',coalesce(seated,false),'mandate',mandate) FROM holder),basis),
    'package',public.education_package(org,t))
 FROM authority WHERE basis IS NOT NULL
$current$;

CREATE FUNCTION public.education_motion(org uuid,target uuid,chair uuid,power text,purpose text,
 forming boolean,delivery uuid,settings uuid)
RETURNS text LANGUAGE sql STABLE AS $motion$
 SELECT 'Education in '||org||': '||CASE WHEN forming THEN 'form' ELSE 'authorise' END||
  ' Circle '||target||', Coordinator '||chair||', scope '||power||
  ', replacing delivery '||coalesce(delivery::text,'none')||
  ' and settings '||coalesce(settings::text,'none')||
  CASE WHEN delivery IS NULL THEN '' ELSE '. Current curriculum heads: '||
   coalesce((SELECT string_agg(a.curriculum_uuid::text||' at '||v.lineage_reference,', '
                               ORDER BY a.curriculum_uuid)
    FROM public.core_curriculum a JOIN public.core_livingorganism o ON a.organisation_id=o.id
    CROSS JOIN LATERAL (SELECT * FROM public.core_curriculumversion h
        WHERE h.curriculum_id=a.id ORDER BY h.number DESC LIMIT 1) v
    JOIN public.core_circle c ON c.id=v.owner_id
    WHERE o.organism_id=org AND c.circle_uuid=target),'none') END||
  '. Purpose: '||purpose
$motion$;

-- Read the very version named by the ballot. No authority from a Topic title or reply.
CREATE FUNCTION public.education_members(org bigint,result uuid,words text,t timestamptz)
RETURNS jsonb LANGUAGE sql STABLE STRICT AS $vote$
 SELECT jsonb_build_object('proposer',init.actor_id,'electorate',a.board_uuid,
    'thread',a.thread_uuid,'ballot',ballot.act_uuid,'version',v.version_uuid,
    'result',a.act_uuid,'approved',a.effective_at,'count',a.facts->'count')
 FROM public.core_cqact a JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
 JOIN public.core_cqact init ON init.organism_id=org AND init.board_uuid=a.board_uuid
   AND init.thread_uuid=a.thread_uuid AND init.operation='INITIATE'
 JOIN public.core_cqact ballot ON ballot.act_uuid=(a.facts->>'ballot')::uuid
   AND ballot.board_uuid=a.board_uuid AND ballot.thread_uuid=a.thread_uuid
   AND ballot.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
 JOIN public.discp_posts opening ON opening.thread_uuid=a.thread_uuid AND opening.post_number=1
 JOIN public.core_discpostversion v ON v.post_uuid=opening.post_uuid
   AND v.version_uuid=(ballot.facts->>'version')::uuid
 JOIN public.core_discbody body ON body.version_uuid=v.version_uuid
 WHERE a.organism_id=org AND b.organism_id=org AND b.circle_id IS NULL
   AND a.act_uuid=result AND a.operation='SETTLE' AND coalesce(a.facts->>'event_kind','DECISION')='DECISION'
   AND a.facts#>>'{count,kind}'='QUALIFIED' AND NOT (init.request ? 'attachment')
   AND coalesce(a.facts->'restart','null') IN ('null'::jsonb,'false'::jsonb)
   AND body.markdown=words AND a.recorded_at<=t AND a.effective_at<=t
   AND public.cq3_board(org,a.effective_at,a.recorded_at) IS NULL
   AND (public.cq_settings_values_at(org,a.effective_at,a.recorded_at)->>'enabled')::boolean
   AND NOT EXISTS(SELECT FROM public.core_cqact n WHERE n.organism_id=org
     AND n.ordinal>a.ordinal AND n.recorded_at<=t AND n.effective_at<=t
     AND ((n.thread_uuid=a.thread_uuid AND n.operation IN ('SETTLE','REOPEN_VOTE'))
        OR (n.operation='SETTINGS' AND NOT
          (public.cq_settings_values_at(org,n.effective_at,n.recorded_at)->>'enabled')::boolean)))
$vote$;

CREATE FUNCTION public.education_board(org bigint,board bigint,act uuid,circle_key bigint,
 chair_office uuid,words text,t timestamptz)
RETURNS jsonb LANGUAGE sql STABLE STRICT AS $policy$
 SELECT jsonb_build_object('proposer',init.actor_id,'electorate',m.board_uuid,
   'thread',a.thread_uuid,'result',a.act_uuid,'approved',a.effective_at,
   'implementation',m.act_uuid,'mandate',m.binding,'chair',r.assignment_uuid,
   'terms',m.mandate->'terms_effect'->'binding_uuid','count',a.facts->'count')
 FROM public.cmt_mandates m JOIN public.core_cqact effect USING(act_uuid)
 JOIN public.core_discboard b ON b.board_uuid=m.board_uuid AND b.organism_id=m.organism_id
 JOIN public.core_cqact a ON a.act_uuid::text=effect.request->>'result'
   AND a.thread_uuid=effect.thread_uuid AND a.board_uuid=m.board_uuid AND a.organism_id=org
 JOIN public.core_cqact init ON init.organism_id=org AND init.board_uuid=a.board_uuid
   AND init.thread_uuid=a.thread_uuid AND init.operation='INITIATE'
 JOIN public.core_organismlawbinding law ON law.binding_uuid=m.binding AND law.organism_id=org
 JOIN public.core_libraryresourceversion v ON v.id=law.version_id
 JOIN public.core_contextualroleassignment r ON r.id=m.chair_id AND r.circle_id=m.circle_id
 WHERE m.act_uuid=act AND m.organism_id=org AND b.circle_id=board AND m.circle_id=circle_key
   AND a.operation='SETTLE' AND a.facts->>'disposition'='APPLIED'
   AND effect.facts->>'disposition'='APPLIED' AND a.facts->'domain_plan'=effect.facts->'domain_plan'
   AND a.facts#>>'{count,kind}'='QUALIFIED' AND coalesce(a.facts->>'event_kind','DECISION')='DECISION'
   AND law.law_class='POLICY' AND law.decision_route='CQ_GOVERNANCE_CIRCLE'
   AND public.elect_document(v.content)->>'education'=words
   AND m.mandate->>'level'='1' AND m.mandate->>'delegating_parent' IS NULL
   AND public.l_tor_right(m.mandate->'terms'->'areas','education','POLICY')='ADOPT'
   AND m.effective_at<=t AND m.recorded_at<=t AND public.cmt_live(m.binding,t,t)
   AND public.cmt_chair_at(m.binding,t,t)=r.id AND r.assignment_uuid=chair_office
$policy$;


CREATE FUNCTION public.education_begin() RETURNS trigger LANGUAGE plpgsql AS $start$
DECLARE owner_key uuid;
BEGIN
 SELECT organism_id INTO STRICT owner_key FROM public.core_livingorganism WHERE id=NEW.organisation_id;
 PERFORM public.s015_lock_organisms(ARRAY[owner_key]);
 NEW.installed_at:=public.intevia_clock_instant();
 NEW.basis:=public.education_route(NEW.organisation_id,NEW.installed_at,NEW.installed_at);
 SELECT snapshot_uuid INTO NEW.birth FROM public.core_lobirthingsnapshot
  WHERE living_organism_id=NEW.organisation_id AND recorded_at<=NEW.installed_at
    AND effective_at<=NEW.installed_at ORDER BY effective_at,recorded_at,id LIMIT 1;
 RETURN NEW;
END $start$;

CREATE FUNCTION public.education_install_complete() RETURNS trigger LANGUAGE plpgsql AS $installed$
BEGIN
 IF NOT EXISTS (SELECT FROM public.core_educationdecision WHERE organisation_id=NEW.organisation_id AND ordinal=1)
 THEN RAISE EXCEPTION 'Education requires a first decision.' USING ERRCODE='23514'; END IF;
 RETURN NULL;
END $installed$;

CREATE FUNCTION public.education_admit() RETURNS trigger LANGUAGE plpgsql AS $admit$
DECLARE
 org bigint:=NEW.organisation_id; owner_key uuid; who uuid; cid bigint; person bigint;
 t timestamptz; state_ jsonb; basis_ jsonb; office_ jsonb; evidence_ jsonb; words text;
 route_ text; taking boolean; assigning boolean; previous uuid; total integer; chair_key uuid;
 board bigint; prior_time timestamptz; retained boolean:=false;
BEGIN
 -- The trigger owns the evidence and all clocks. An application cannot import an effect.
 IF NEW.ordinal IS NOT NULL OR NEW.approved_at IS NOT NULL OR NEW.effective_at IS NOT NULL
   OR NEW.recorded_at IS NOT NULL OR NEW.mandate IS NOT NULL OR NEW.evidence IS NOT NULL THEN
   RAISE EXCEPTION 'Supply a proposal only.' USING ERRCODE='23514';
 END IF;
 SELECT i.identity_id INTO who FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
 WHERE i.id=NEW.actor_id AND i.access_epoch=NEW.actor_epoch AND i.access_state='active' AND u.is_active
 FOR NO KEY UPDATE OF i,u;
 SELECT organism_id INTO STRICT owner_key FROM public.core_livingorganism WHERE id=org;
 PERFORM public.s015_lock_organisms(ARRAY[owner_key]);
 PERFORM FROM public.core_educationauthority WHERE organisation_id=org FOR UPDATE;
 IF NOT FOUND OR who IS NULL THEN RAISE EXCEPTION 'Unavailable authority.' USING ERRCODE='23514'; END IF;
 SELECT id INTO cid FROM public.core_circle WHERE parent_organism_id=org AND circle_uuid=NEW.target FOR UPDATE;
 SELECT id INTO person FROM public.core_identity WHERE identity_id=NEW.chair;
 t:=public.intevia_clock_instant();
 state_:=public.education_current(org,t,t);
 basis_:=state_->'authority';
 route_:=basis_->>'route';
 board:=(basis_->>'board')::bigint;
 IF route_ IS NULL OR public.disc_member_state(org,NEW.actor_id,t) IS DISTINCT FROM 'ACTIVE'
   OR state_ IS DISTINCT FROM NEW.preview OR NEW.forming IS DISTINCT FROM (cid IS NULL)
   OR (NEW.forming AND (person IS DISTINCT FROM NEW.actor_id OR
                         EXISTS(SELECT FROM public.core_circle WHERE circle_uuid=NEW.target))) THEN
   RAISE EXCEPTION 'Check the current Education decision.' USING ERRCODE='23514';
 END IF;
 IF NOT NEW.forming THEN
   chair_key:=(public.disc_office(org,cid,person,t)->>'reference')::uuid;
   IF chair_key IS NULL THEN RAISE EXCEPTION 'The Coordinator is unavailable.' USING ERRCODE='23514'; END IF;
 END IF;
 NEW.ordinal:=(state_->>'version')::bigint+1;
 words:=public.education_motion(owner_key,NEW.target,NEW.chair,NEW.scope,NEW.purpose,
                              NEW.forming,NEW.prior_delivery,NEW.prior_settings);
 taking:=NEW.scope IN ('DELIVERY','BOTH');
 assigning:=NEW.scope IN ('SETTINGS','BOTH','RECLAIM');
 IF (route_<>'BOARD' AND NEW.scope<>'DELIVERY') OR (route_='BOARD' AND NEW.forming)
    OR (NOT taking AND NEW.prior_delivery IS NOT NULL)
    OR (NOT assigning AND NEW.prior_settings IS NOT NULL)
    OR (assigning AND NEW.prior_settings IS DISTINCT FROM (state_#>>'{settings,decision}')::uuid)
    OR (NEW.scope='RECLAIM' AND NEW.prior_settings IS NULL) THEN
   RAISE EXCEPTION 'The requested scope or predecessor is unavailable.' USING ERRCODE='23514';
 END IF;
 IF taking THEN
   SELECT count(*) INTO total FROM jsonb_object_keys(state_->'grants');
   IF NEW.prior_delivery IS NOT NULL THEN
      SELECT d.reference INTO previous FROM public.core_educationdecision d
      WHERE d.organisation_id=org AND d.reference=NEW.prior_delivery
      AND state_->'grants'->(d.target::text)->>'decision'=d.reference::text;
      IF previous IS NULL THEN RAISE EXCEPTION 'Check the prior grant.' USING ERRCODE='23514'; END IF;
      retained:=state_#>>'{package,tier}'='FREE'
       AND (state_->'grants'->(NEW.target::text)->>'decision')::uuid IS NOT DISTINCT FROM previous
       AND (total>1 OR state_->'grants'->(NEW.target::text)->>'tier'<>'FREE');
      IF retained THEN
        IF (SELECT count(*) FROM public.core_curriculum a
            CROSS JOIN LATERAL (SELECT owner_id FROM public.core_curriculumversion h
              WHERE h.curriculum_id=a.id ORDER BY h.number DESC LIMIT 1) v
            WHERE a.organisation_id=org AND v.owner_id=cid)>1 THEN
          RAISE EXCEPTION 'Choose one unambiguous curriculum.' USING ERRCODE='23514';
        END IF;
        total:=0;
      ELSE total:=total-1;
      END IF;
   END IF;
   IF ((state_->'grants') ? NEW.target::text AND
       (state_->'grants'->(NEW.target::text)->>'decision')::uuid IS DISTINCT FROM NEW.prior_delivery)
      OR (state_#>>'{package,tier}'='FREE' AND total>=1) THEN
      RAISE EXCEPTION 'Check the current delivery places.' USING ERRCODE='23514';
   END IF;
 END IF;
 IF route_='COORDINATOR' THEN
   office_:=public.disc_office(org,NULL,NEW.actor_id,t);
   IF office_ IS NOT NULL AND NEW.source_act IS NULL THEN
     evidence_:=jsonb_build_object('office',office_,'proposer',NEW.actor_id,'approved',t);
   END IF;
 ELSIF route_='MEMBERS' THEN
   evidence_:=public.education_members(org,NEW.source_act,words,t);
 ELSIF route_='BOARD' AND NEW.scope='DEFAULT' THEN
   IF cid=board AND NEW.source_act IS NULL AND NEW.actor_id=person
       AND state_->>'delivery_default'=NEW.target::text
       AND NOT EXISTS(SELECT FROM public.core_educationdecision d WHERE d.organisation_id=org
           AND d.scope='DEFAULT' AND d.preview#>>'{authority,epoch}'=basis_->>'epoch') THEN
     evidence_:=jsonb_build_object('activation',basis_->'epoch','approved',basis_->'since',
                                    'electorate',NEW.target,'office',chair_key);
   END IF;
 ELSIF route_='BOARD' AND NEW.scope='RECLAIM' AND cid=board THEN
   SELECT jsonb_build_object('proposer',init.actor_id,'result',a.act_uuid,'electorate',a.board_uuid,
          'approved',a.effective_at,'implementation',i.act_uuid,'policy',law.binding_uuid)
     INTO evidence_
     FROM public.core_cqact i JOIN public.core_discboard b ON b.board_uuid=i.board_uuid
     JOIN public.core_cqact a ON a.act_uuid::text=i.request->>'result'
       AND a.board_uuid=i.board_uuid AND a.thread_uuid=i.thread_uuid AND a.organism_id=org
     JOIN public.core_cqact init ON init.thread_uuid=a.thread_uuid AND init.board_uuid=a.board_uuid
       AND init.operation='INITIATE' AND init.organism_id=org
     JOIN public.core_organismlawbinding law ON law.binding_uuid::text=init.request#>>'{attachment,spec,proposal}'
     JOIN public.core_libraryresourceversion v ON v.id=law.version_id
     WHERE i.act_uuid=NEW.source_act AND i.organism_id=org AND b.circle_id=board
       AND a.operation='SETTLE' AND a.facts->>'disposition'='APPLIED'
       AND a.facts#>>'{count,kind}'='QUALIFIED' AND i.operation='IMPLEMENT'
       AND i.facts->>'disposition'='APPLIED' AND i.facts->'domain_plan'=a.facts->'domain_plan'
       AND init.request#>>'{attachment,spec,operation}'='ADOPT'
       AND i.effective_at<=t AND i.recorded_at<=t AND law.organism_id=org
       AND law.law_class='POLICY' AND law.decision_route='CQ_GOVERNANCE_CIRCLE'
       AND public.l_visible_window(law,t,t) AND public.elect_document(v.content)->>'education'=words;
 ELSIF route_='BOARD' AND cid<>board THEN
   evidence_:=public.education_board(org,board,NEW.source_act,cid,chair_key,words,t);
   NEW.mandate:=(evidence_->>'mandate')::uuid;
 END IF;
 NEW.approved_at:=(evidence_->>'approved')::timestamptz;
 SELECT max(d.effective_at) INTO prior_time FROM public.core_educationdecision d
 WHERE d.organisation_id=org AND d.reference IN (NEW.prior_delivery,NEW.prior_settings);
 IF NEW.ordinal=1 AND NOT EXISTS(SELECT FROM public.core_educationauthority a
      WHERE a.organisation_id=org AND a.basis=basis_) THEN
   RAISE EXCEPTION 'The installing route has changed.' USING ERRCODE='23514';
 END IF;
 IF NEW.approved_at IS NULL OR NEW.approved_at>t OR NEW.approved_at<prior_time
   OR NEW.approved_at<(basis_->>'since')::timestamptz THEN
   RAISE EXCEPTION 'The decision does not authorise this change.' USING ERRCODE='23514';
 END IF;
 NEW.effective_at:=t;
 NEW.recorded_at:=t;
 NEW.evidence:=evidence_||jsonb_build_object('wording',words,'chair_office',chair_key,
   'retained_free',retained,'circle_name',(SELECT name FROM public.core_circlebirthdescription
                                          WHERE circle_id=cid),
   'proposer_name',(SELECT display_name FROM public.core_identity
                    WHERE id=(evidence_->>'proposer')::bigint),
   'actor',who,'actor_name',(SELECT display_name FROM public.core_identity WHERE id=NEW.actor_id),
   'chair_name',(SELECT display_name FROM public.core_identity WHERE id=person),
   'basis',basis_,'request',NEW.request);
 RETURN NEW;
END $admit$;

CREATE FUNCTION public.education_seated() RETURNS trigger LANGUAGE plpgsql AS $seat$
DECLARE t timestamptz:=public.intevia_clock_instant();
BEGIN
 IF NEW.forming AND NOT EXISTS(
   SELECT FROM public.core_circle c JOIN public.core_circlestateevent e ON e.circle_id=c.id
   JOIN public.core_circleparticipation p ON p.birth_event_id=e.id AND p.circle_id=c.id
   JOIN public.core_organismmembership m ON m.id=p.membership_id AND m.identity_id=NEW.actor_id
   JOIN public.core_circlestateevent a ON a.circle_id=c.id AND a.action='ACTIVATE'
   WHERE c.circle_uuid=NEW.target AND c.parent_organism_id=NEW.organisation_id AND c.kind='GENERIC'
     AND e.event_uuid=NEW.request AND e.action='CREATE_DORMANT' AND e.enterer_identity_id=NEW.actor_id
     AND e.evidence_reference='circle-purpose:'||NEW.purpose AND e.recorded_at>=NEW.recorded_at
     AND a.enterer_identity_id=NEW.actor_id AND a.resulting_state='ACTIVE'
     AND public.disc_office(NEW.organisation_id,c.id,NEW.actor_id,t) IS NOT NULL
     AND public.education_route(NEW.organisation_id,t,t)=NEW.preview->'authority')
 THEN RAISE EXCEPTION 'The approved Circle was not seated and activated.' USING ERRCODE='23514'; END IF;
 RETURN NULL;
END $seat$;

CREATE FUNCTION public.education_keep_decision() RETURNS trigger LANGUAGE plpgsql AS $keep$
BEGIN
 RAISE EXCEPTION 'Education decisions are permanent.' USING ERRCODE='23514';
END $keep$;

CREATE TRIGGER education_begin BEFORE INSERT ON public.core_educationauthority
 FOR EACH ROW EXECUTE FUNCTION public.education_begin();
CREATE CONSTRAINT TRIGGER education_install_complete AFTER INSERT ON public.core_educationauthority
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.education_install_complete();
CREATE TRIGGER education_admit BEFORE INSERT ON public.core_educationdecision
 FOR EACH ROW EXECUTE FUNCTION public.education_admit();
CREATE CONSTRAINT TRIGGER education_seated AFTER INSERT ON public.core_educationdecision
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.education_seated();
CREATE TRIGGER education_keep_authority BEFORE UPDATE OR DELETE ON public.core_educationauthority
 FOR EACH ROW EXECUTE FUNCTION public.education_keep_decision();
CREATE TRIGGER education_keep_effect BEFORE UPDATE OR DELETE ON public.core_educationdecision
 FOR EACH ROW EXECUTE FUNCTION public.education_keep_decision();
CREATE TRIGGER education_keep_history BEFORE TRUNCATE ON public.core_educationauthority
 FOR EACH STATEMENT EXECUTE FUNCTION public.education_keep_decision();
CREATE TRIGGER education_keep_history BEFORE TRUNCATE ON public.core_educationdecision
 FOR EACH STATEMENT EXECUTE FUNCTION public.education_keep_decision();


-- An exact, admitted membership decision can stand for the source of this
-- formation only. Replaying eligibility later must use that historical result.
-- No change to circle_lo_office itself or to vacancy / later appointments.
CREATE FUNCTION public.education_formation(org bigint,target_key uuid,person bigint,
 t timestamptz,k timestamptz) RETURNS uuid LANGUAGE sql STABLE STRICT AS $formation$
 SELECT coalesce((SELECT d.source_act FROM public.core_educationdecision d
   WHERE d.organisation_id=org AND d.target=target_key AND d.actor_id=person
     AND d.forming AND d.scope='DELIVERY' AND d.preview#>>'{authority,route}'='MEMBERS'
     AND d.effective_at<=t AND d.recorded_at<=k),
   public.circle_lo_office(org,person,t,k))
$formation$;

-- The opening may still need its historic proof after activation. Only the
-- first activation itself may be authorised by that opening's vote.
CREATE FUNCTION public.education_activation(org bigint,target_key uuid,person bigint,
 t timestamptz,k timestamptz) RETURNS uuid LANGUAGE sql STABLE STRICT AS $activation$
 SELECT CASE WHEN EXISTS(SELECT FROM public.core_circle c
    JOIN public.core_circlestateevent a ON a.circle_id=c.id
    WHERE c.parent_organism_id=org AND c.circle_uuid=target_key
      AND a.action='ACTIVATE' AND a.effective_at<=t AND a.recorded_at<=k)
  THEN public.circle_lo_office(org,person,t,k)
  ELSE public.education_formation(org,target_key,person,t,k) END
$activation$;

-- An elected founder is not an earlier office holder. Verify the exact
-- birth place and electorate result both at assignment and on later reads.
CREATE FUNCTION public.education_first_seat(circle_key bigint,person bigint,source_key text,
 place_key text,t timestamptz,k timestamptz) RETURNS boolean LANGUAGE sql STABLE STRICT AS $first$
 SELECT EXISTS (
    SELECT FROM public.core_educationdecision d
    JOIN public.core_circle c ON c.circle_uuid=d.target AND c.parent_organism_id=d.organisation_id
    JOIN public.core_circlestateevent opened ON opened.circle_id=c.id AND opened.event_uuid=d.request
    JOIN public.core_circleparticipation p ON p.circle_id=c.id AND p.birth_event_id=opened.id
    JOIN public.core_organismmembership m ON m.id=p.membership_id AND m.living_organism_id=d.organisation_id
    WHERE c.id=circle_key AND c.kind='GENERIC' AND opened.action='CREATE_DORMANT'
      AND d.source_act::text=source_key AND d.forming AND d.preview#>>'{authority,route}'='MEMBERS'
      AND d.actor_id=person AND m.identity_id=person AND opened.enterer_identity_id=person
      AND place_key='place:'||p.participation_uuid AND d.effective_at<=t AND d.recorded_at<=k
      AND opened.effective_at<=t AND opened.recorded_at<=k
      AND NOT EXISTS(SELECT FROM public.core_circlestateevent a WHERE a.circle_id=c.id
         AND a.action='ACTIVATE' AND a.effective_at<=t AND a.recorded_at<=k)
 )
$first$;

DO $patch$
DECLARE change record; body text; updated text;
BEGIN
 FOR change IN SELECT * FROM (VALUES
   ('public.circle_appointment_marker(bigint,uuid,bigint,bigint,uuid,text,timestamptz,timestamptz)',
    $old$source=public.cmt_appointment(c,actor,subject,incoming,at_time,known) THEN '|CMT'$old$,
    $new$actor=subject AND public.education_first_seat(c,actor,source::text,place_ref,at_time,known)
 THEN '|EDU'
 WHEN source=public.cmt_appointment(c,actor,subject,incoming,at_time,known) THEN '|CMT'$new$,1),
   ('public.circle_coordinator_event()',
    $old$IF (marker NOT IN ('|RC1','|CMT') OR marker IS NULL)$old$,
    $new$IF marker='|EDU' AND (proposal.actor_id IS DISTINCT FROM office.identity_id
             OR NEW.enterer_identity_id IS DISTINCT FROM office.identity_id
             OR public.education_first_seat(office.circle_id,office.identity_id,
                   approving_office::text,place_ref,cut,known) IS NOT TRUE) THEN
             RAISE EXCEPTION 'Education first seat requires the carried formation.' USING ERRCODE='23514';
          END IF;
          IF (marker NOT IN ('|RC1','|CMT','|EDU') OR marker IS NULL)$new$,1),
   ('public.circle_generic_offices(bigint,timestamptz,timestamptz)',
    $old$OR (split_part(e.evidence_reference,'|',7)='RC1'$old$,
    $new$OR (split_part(e.evidence_reference,'|',7)='EDU' AND proposal.actor_id=m.identity_id
          AND e.enterer_identity_id=m.identity_id AND place.birth_event_id IS NOT NULL
          AND public.education_first_seat(c.id,m.identity_id,split_part(e.evidence_reference,'|',2),
                 proposal.evidence_reference,e.effective_at,e.recorded_at))
      OR (split_part(e.evidence_reference,'|',7)='RC1'$new$,1),
   ('public.circle_generic_offices(bigint,timestamptz,timestamptz)',
    $old$CASE WHEN split_part(e.evidence_reference,'|',7)='CMT' THEN split_part$old$,
    $new$CASE WHEN split_part(e.evidence_reference,'|',7) IN ('CMT','EDU') THEN split_part$new$,2),
   ('public.circle_generic_offices(bigint,timestamptz,timestamptz)',
    $old$WHEN 'CMT' THEN '|CMT' ELSE$old$,
    $new$WHEN 'CMT' THEN '|CMT' WHEN 'EDU' THEN '|EDU' ELSE$new$,1),
   ('public.circle_command_valid()',
    'public.circle_lo_office(lo.id,NEW.enterer_identity_id,',
    'public.education_formation(lo.id,c.circle_uuid,NEW.enterer_identity_id,',2),
   ('public.circle_eligible(bigint,bigint,timestamptz,timestamptz)',
    'public.circle_lo_office(x.parent_organism_id,formed.enterer_identity_id,',
    'public.education_formation(x.parent_organism_id,x.circle_uuid,formed.enterer_identity_id,',1),
   ('public.circle_appointing_office(bigint,bigint,bigint,uuid,timestamptz,timestamptz)',
    'public.circle_lo_office(x.parent_organism_id,actor,at_time,known),x.circle_uuid,',
    'public.education_formation(x.parent_organism_id,x.circle_uuid,actor,at_time,known),x.circle_uuid,',1),
   ('public.circle_appointing_office(bigint,bigint,bigint,uuid,timestamptz,timestamptz)',
    E'THEN public.circle_lo_office(x.parent_organism_id,actor,at_time,known)\n WHEN public.circle_vacant',
    E'THEN public.education_formation(x.parent_organism_id,x.circle_uuid,actor,at_time,known)\n WHEN public.circle_vacant',1),
   ('public.circle_activation_problem(bigint,bigint,uuid,text,text,timestamptz,timestamptz,timestamptz)',
    'public.circle_lo_office(c.parent_organism_id,opening.enterer_identity_id,',
    'public.education_formation(c.parent_organism_id,c.circle_uuid,opening.enterer_identity_id,',1),
   ('public.circle_activation_problem(bigint,bigint,uuid,text,text,timestamptz,timestamptz,timestamptz)',
    'found_source:=public.circle_lo_office(c.parent_organism_id,enterer,cut,as_known);',
    'found_source:=public.education_activation(c.parent_organism_id,c.circle_uuid,enterer,cut,as_known);',1)
 ) AS patches(signature,old_source,new_source,expected) LOOP
   body:=pg_get_functiondef(change.signature::regprocedure);
   IF (length(body)-length(replace(body,change.old_source,'')))/length(change.old_source)
      IS DISTINCT FROM change.expected THEN
     RAISE EXCEPTION 'Unexpected Circle formation source.' USING ERRCODE='23514';
   END IF;
   updated:=replace(body,change.old_source,change.new_source);
   EXECUTE updated;
 END LOOP;
END $patch$;
"""
