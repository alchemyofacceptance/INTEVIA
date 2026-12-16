"""Bind vote and Coordinator decisions to one Circle Course visibility chain."""

from django.db import migrations


SQL = """
CREATE UNIQUE INDEX edu_visibility_successor ON public.core_cqact
 (organism_id,(facts#>>'{domain_plan,circle}'),(coalesce(facts#>>'{domain_plan,predecessor}','FIRST')))
 WHERE operation IN ('IMPLEMENT','COURSE_VISIBILITY') AND facts->'domain_plan'->>'domain'='CIRCLE_COURSE_VISIBILITY';

CREATE FUNCTION public.edu_visibility_version(p_lo bigint,p_circle bigint,p_cut timestamptz)
RETURNS public.core_cqact LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
 SELECT i.* FROM public.core_cqact i JOIN public.core_circle c ON c.parent_organism_id=i.organism_id
 WHERE i.organism_id=p_lo AND c.id=p_circle AND i.facts#>>'{domain_plan,circle}'=c.circle_uuid::text
   AND i.operation IN ('IMPLEMENT','COURSE_VISIBILITY') AND i.facts->'domain_plan'->>'domain'='CIRCLE_COURSE_VISIBILITY'
   AND i.effective_at<=p_cut AND i.recorded_at<=p_cut
 ORDER BY i.ordinal DESC LIMIT 1
$$;

-- Only completed counts can advance BO2. A closed topic, a failed effect and
-- a vote against the motion cannot confer substitute authority.
CREATE FUNCTION public.edu_visibility_outcome(motion public.core_cqact,outcome public.core_cqact,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE first_id text; prior_ballot public.core_cqact;
BEGIN
 IF outcome.operation IN ('WITHDRAW','CLOSE') THEN
   IF motion.facts ? 'repeat_of' THEN
     RETURN jsonb_build_object('repeat_of',motion.facts->>'repeat_of');
   END IF;
   -- No command sequence reaches this restart branch. It guards inserted state.
   SELECT * INTO prior_ballot FROM public.core_cqact b
   WHERE b.organism_id=motion.organism_id AND b.board_uuid=motion.board_uuid
     AND b.thread_uuid=motion.thread_uuid AND b.ordinal>motion.ordinal AND b.ordinal<outcome.ordinal
     AND b.operation IN ('REOPEN_VOTE','SETTLE','NO_BALLOT')
     AND b.recorded_at<=p_cut AND b.effective_at<=p_cut
   ORDER BY b.ordinal DESC LIMIT 1;
   IF prior_ballot.operation='REOPEN_VOTE' AND EXISTS(
     SELECT FROM public.core_cqact r WHERE r.organism_id=motion.organism_id
       AND r.thread_uuid=motion.thread_uuid AND r.board_uuid=motion.board_uuid
       AND r.operation='SETTLE' AND r.act_uuid::text=prior_ballot.facts->>'previous_result'
       AND r.ordinal>motion.ordinal AND r.ordinal<prior_ballot.ordinal
       AND r.recorded_at<=p_cut AND r.effective_at<=p_cut
       AND r.facts#>>'{count,kind}' IN
         ('NO_DECISION_FEWER_THAN_THREE','NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION'))
   THEN RETURN jsonb_build_object('repeat_of',prior_ballot.facts->>'previous_result'); END IF;
   RETURN '{}'::jsonb;
 END IF;
 IF outcome.facts->>'restart'='true' THEN RETURN '{}'::jsonb; END IF;
 IF outcome.operation NOT IN ('SETTLE','NO_BALLOT') OR
    coalesce(outcome.facts#>>'{count,kind}','') NOT IN
       ('NO_DECISION_FEWER_THAN_THREE','NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION')
 THEN RETURN '{}'::jsonb; END IF;

 first_id:=motion.facts->>'repeat_of';
 -- CQ can itself open attempt two in the same thread. Its immutable ballot
 -- names the first result. Never turn a still-running restart into authority.
 IF first_id IS NULL THEN
   SELECT r.act_uuid::text INTO first_id FROM public.core_cqact b
   JOIN public.core_cqact r ON r.act_uuid::text=b.facts->>'previous_result'
   WHERE b.act_uuid::text=outcome.facts->>'ballot' AND b.operation='REOPEN_VOTE'
     AND b.organism_id=motion.organism_id AND r.organism_id=motion.organism_id
     AND b.recorded_at<=p_cut AND b.effective_at<=p_cut
     AND r.recorded_at<=p_cut AND r.effective_at<=p_cut
     AND r.operation='SETTLE' AND r.thread_uuid=motion.thread_uuid AND b.thread_uuid=motion.thread_uuid
     AND r.facts#>>'{count,kind}' IN
        ('NO_DECISION_FEWER_THAN_THREE','NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION')
     AND r.ordinal<b.ordinal AND (outcome.ordinal IS NULL OR b.ordinal<outcome.ordinal);
 END IF;
 IF first_id IS NULL THEN RETURN jsonb_build_object('repeat_of',outcome.act_uuid); END IF;
 RETURN jsonb_build_object('first_result',first_id,'repeat_result',outcome.act_uuid);
END $$;

CREATE FUNCTION public.edu_visibility_round(p_lo bigint,p_circle text,p_previous text,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE motion public.core_cqact; outcome public.core_cqact;
BEGIN
 SELECT * INTO motion FROM public.core_cqact i
 WHERE i.organism_id=p_lo AND i.operation='INITIATE'
   AND i.request#>>'{attachment,kind}'='CIRCLE_COURSE_VISIBILITY'
   AND i.request#>>'{attachment,spec,circle}'=p_circle
   AND i.request#>>'{attachment,spec,predecessor}' IS NOT DISTINCT FROM p_previous
   AND i.recorded_at<=p_cut AND i.effective_at<=p_cut
 ORDER BY i.ordinal DESC LIMIT 1;
 IF NOT FOUND THEN RETURN '{}'::jsonb; END IF;

 SELECT * INTO outcome FROM public.core_cqact r
 WHERE r.organism_id=p_lo AND r.thread_uuid=motion.thread_uuid AND r.board_uuid=motion.board_uuid
   AND r.operation IN ('SETTLE','NO_BALLOT','CLOSE','WITHDRAW','REOPEN_VOTE')
   AND r.recorded_at<=p_cut AND r.effective_at<=p_cut
 ORDER BY r.ordinal DESC LIMIT 1;
 IF NOT FOUND OR outcome.operation='REOPEN_VOTE' OR outcome.facts->>'restart'='true' THEN
   RETURN '{"open":true}'::jsonb;
 END IF;
 RETURN public.edu_visibility_outcome(motion,outcome,p_cut);
END $$;

CREATE FUNCTION public.edu_visibility_repeat(a public.core_cqact,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE step jsonb; spec jsonb:=a.request#>'{attachment,spec}';
BEGIN
 step:=public.edu_visibility_round(a.organism_id,spec->>'circle',spec->>'predecessor',p_cut);
 IF step ? 'open' THEN PERFORM public.cq_refuse('CQ_COURSE_PENDING'); END IF;
 IF step ? 'repeat_result' THEN PERFORM public.cq_refuse('CQ_COURSE_HANDOVER'); END IF;
 IF step ? 'repeat_of' AND NOT EXISTS(
    SELECT FROM public.core_cqact r JOIN public.core_cqact i ON i.thread_uuid=r.thread_uuid
    WHERE r.act_uuid::text=step->>'repeat_of' AND i.operation='INITIATE'
      AND i.board_uuid=a.board_uuid AND i.organism_id=a.organism_id
      AND i.request#>'{attachment,spec}'=spec
      AND public.cq3_result_visible(r.act_uuid,a.organism_id,a.actor_id,p_cut))
 THEN PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
 RETURN step;
END $$;

CREATE FUNCTION public.edu_visibility_office(p_lo bigint,p_actor bigint,p_circle text,p_cut timestamptz,
 OUT target bigint, OUT owner_uuid uuid, OUT office jsonb)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
BEGIN
 SELECT c.id,lo.organism_id INTO target,owner_uuid FROM public.core_circle c
 JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
 WHERE lo.id=p_lo AND c.circle_uuid::text=p_circle;
 IF target IS NULL OR public.disc_member_state(p_lo,p_actor,p_cut) IS DISTINCT FROM 'ACTIVE'
    OR public.disc_audience(p_lo,target,p_actor,'MEMBERS',p_cut) IS NOT TRUE
 THEN PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
 office:=public.disc_office(p_lo,target,p_actor,p_cut);
 IF office IS NULL OR office->>'route' IS DISTINCT FROM 'CIRCLE_COORDINATOR'
    OR office->>'circle' IS DISTINCT FROM p_circle
 THEN PERFORM public.cq_refuse('CQ_COURSE_OFFICE'); END IF;

END $$;

CREATE FUNCTION public.edu_visibility_basis(p_lo bigint,p_actor bigint,p_args jsonb,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE target bigint; owner_uuid uuid; office jsonb; voting boolean; eligible integer; pair jsonb:='{}'::jsonb;
BEGIN
 IF jsonb_typeof(p_args) IS DISTINCT FROM 'object' THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
 SELECT o.target,o.owner_uuid,o.office INTO STRICT target,owner_uuid,office
 FROM public.edu_visibility_office(p_lo,p_actor,p_args->>'circle',p_cut) o;

 IF NOT (p_args ?& ARRAY['circle','choice','predecessor','reason'])
    OR p_args-ARRAY['circle','choice','predecessor','reason','first_result','repeat_result']<>'{}'::jsonb
    OR jsonb_typeof(p_args->'predecessor') NOT IN ('string','null')
    OR p_args->>'choice' IS NULL OR p_args->>'choice' NOT IN ('ON','OFF')
 THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;

 IF jsonb_typeof(p_args->'reason') IS DISTINCT FROM 'string'
    OR public.text_is_blank(p_args->>'reason')
    OR char_length(p_args->>'reason') > 999
 THEN PERFORM public.cq_refuse('CQ_COURSE_REASON'); END IF;

 voting:=(public.cq_settings_at(p_lo,p_cut)->>'enabled')::boolean;
 IF voting IS NULL THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 -- As in cq4_eligible, but for this Circle, including before the first thread.
 SELECT count(DISTINCT m.identity_id) INTO eligible FROM public.core_organismmembership m
 WHERE m.living_organism_id=p_lo AND public.disc_member_state(p_lo,m.identity_id,p_cut)='ACTIVE'
   AND public.disc_audience(p_lo,target,m.identity_id,'MEMBERS',p_cut);
 IF p_args ?| ARRAY['first_result','repeat_result'] THEN
   pair:=public.edu_visibility_round(p_lo,p_args->>'circle',p_args->>'predecessor',p_cut);
   IF NOT (pair ? 'repeat_result') OR pair IS DISTINCT FROM
        jsonb_build_object('first_result',p_args->'first_result','repeat_result',p_args->'repeat_result')
      OR EXISTS(SELECT FROM public.core_cqact r
          WHERE r.organism_id=p_lo AND r.act_uuid::text IN (pair->>'first_result',pair->>'repeat_result')
          AND (public.cq3_result_visible(r.act_uuid,p_lo,p_actor,p_cut) IS NOT TRUE
            OR EXISTS(SELECT FROM public.core_cqact c WHERE c.thread_uuid=r.thread_uuid
                      AND c.organism_id=p_lo AND c.operation='CONFLICT' AND c.actor_id=p_actor
                      AND c.recorded_at<=p_cut AND c.effective_at<=p_cut)))
   THEN PERFORM public.cq_refuse('CQ_COURSE_RESULTS'); END IF;
 ELSIF voting AND eligible>=3 THEN PERFORM public.cq_refuse('CQ_COURSE_VOTE'); END IF;
 IF p_args->>'choice'='ON' AND public.s015_entitlement_effective(
       owner_uuid,'COURSE_MEMBER_VISIBILITY',p_cut) IS NOT TRUE
 THEN PERFORM public.cq_refuse('CQ_COURSE_SUBSCRIBER'); END IF;
 RETURN pair||jsonb_build_object('office',office,'eligible_count',eligible,'voting',voting,
     'basis',CASE WHEN pair ? 'repeat_result' THEN 'TWO_UNDECIDED' WHEN voting THEN 'BELOW_THREE' ELSE 'VOTING_OFF' END);
END $$;

CREATE FUNCTION public.edu_visibility_direct(p_lo bigint,p_actor bigint,p_args jsonb,p_received timestamptz,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE prior public.core_cqact; basis jsonb; target bigint; last_choice text;
BEGIN
 basis:=public.edu_visibility_basis(p_lo,p_actor,p_args,p_cut);
 IF basis IS DISTINCT FROM public.edu_visibility_basis(p_lo,p_actor,p_args,p_received)
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 SELECT c.id INTO STRICT target FROM public.core_circle c
 WHERE c.parent_organism_id=p_lo AND c.circle_uuid::text=p_args->>'circle';
 prior:=public.edu_visibility_version(p_lo,target,p_cut);
 IF p_args->>'predecessor' IS DISTINCT FROM prior.act_uuid::text
 THEN PERFORM public.cq_refuse('CQ_COURSE_STALE'); END IF;
 last_choice:=coalesce(prior.facts#>>'{domain_plan,choice}','OFF');
 IF last_choice=p_args->>'choice' AND NOT (basis ? 'repeat_result') THEN PERFORM public.cq_refuse('CQ_COURSE_UNCHANGED'); END IF;
 RETURN jsonb_build_object('authority',basis,'domain_plan',jsonb_build_object(
    'domain','CIRCLE_COURSE_VISIBILITY','route','CIRCLE_COORDINATOR',
    'circle',p_args->>'circle','choice',p_args->>'choice','reason',p_args->>'reason',
    'predecessor',prior.act_uuid,'previous_choice',last_choice));
END $$;

CREATE FUNCTION public.edu_visibility_plan(p_lo bigint,p_board uuid,p_actor bigint,p_att jsonb,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE spec jsonb:=p_att->'spec'; choice text:=spec->>'choice'; previous_act public.core_cqact;
 target public.core_circle; owner_uuid uuid;
BEGIN
 SELECT * INTO target FROM public.core_circle c
 WHERE c.parent_organism_id=p_lo AND c.circle_uuid::text=spec->>'circle';
 IF target.id IS NULL THEN PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
 IF NOT EXISTS(SELECT FROM public.core_discboard b WHERE b.board_uuid=p_board
     AND b.organism_id=p_lo AND b.circle_id=target.id) THEN
   IF NOT coalesce(public.disc_audience(p_lo,target.id,p_actor,'MEMBERS',p_cut),false) THEN
     PERFORM public.cq_refuse('DISC_UNAVAILABLE'); END IF;
   RETURN jsonb_build_object('code','CQ_BODY','reason','Only the owning Circle can decide this change.');
 END IF;
 IF public.circle_effective_state(target.id,p_cut,p_cut) IS DISTINCT FROM 'ACTIVE' THEN
   RETURN jsonb_build_object('code','CQ_BODY','reason','The Circle is not active.');
 END IF;
 IF (p_att->>'text')::jsonb IS DISTINCT FROM spec THEN PERFORM public.cq_refuse('CQ_SETTINGS_WORDING'); END IF;
 IF NOT(spec ?& ARRAY['organism','circle','predecessor','choice'])
    OR spec-ARRAY['organism','circle','predecessor','choice']<>'{}'::jsonb
    OR jsonb_typeof(spec->'predecessor') NOT IN ('string','null')
    OR choice IS NULL OR choice NOT IN ('ON','OFF') THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
 IF (public.cq_settings_at(p_lo,p_cut)->>'enabled')::boolean IS NOT TRUE THEN
   RETURN jsonb_build_object('code','CQ_DISABLED','reason','Voting is off.');
 END IF;
 previous_act:=public.edu_visibility_version(p_lo,target.id,p_cut);
 IF spec->>'predecessor' IS DISTINCT FROM previous_act.act_uuid::text THEN
   RETURN jsonb_build_object('code','CQ_COURSE_STALE','reason','Course visibility has changed. Check the current setting and try again.');
 END IF;
 SELECT lo.organism_id INTO STRICT owner_uuid FROM public.core_livingorganism lo WHERE lo.id=p_lo;
 IF choice='ON' AND public.s015_entitlement_effective(owner_uuid,'COURSE_MEMBER_VISIBILITY',p_cut) IS NOT TRUE THEN
   RETURN jsonb_build_object('code','CQ_COURSE_SUBSCRIBER','reason','Subscriber access is needed to show Courses to members.');
 END IF;
 IF choice=coalesce(previous_act.facts->'domain_plan'->>'choice','OFF') THEN
   RETURN jsonb_build_object('code','CQ_COURSE_UNCHANGED','reason','This Circle already has that Course visibility setting.');
 END IF;
 RETURN jsonb_build_object('domain','CIRCLE_COURSE_VISIBILITY','route','CQ_CIRCLE',
    'circle',target.circle_uuid,'choice',choice,'predecessor',previous_act.act_uuid,
    'previous_choice',coalesce(previous_act.facts->'domain_plan'->>'choice','OFF'));
EXCEPTION WHEN invalid_text_representation THEN
 PERFORM public.cq_refuse('CQ_SETTINGS_WORDING'); RETURN NULL;
END $$;
"""


REFERRAL = "IF NEW.operation IN ('SETTLE','NO_BALLOT') AND NEW.facts->>'event_kind' IS DISTINCT FROM 'ELECTION' AND NEW.facts->'count'->>'kind'='NO_DECISION_FEWER_THAN_THREE' THEN"
SOURCE = """ELSIF NEW.operation='ELECT_VACANCY' THEN
   SELECT jsonb_build_object('kind','RULE','route','ELECT_VACANCY'"""
FACTS = """ELSIF NEW.operation='ELECT_VACANCY' THEN
   SELECT jsonb_build_object('instruction'"""
COMPLETE = "IF v_act.operation='ELECT_VACANCY' THEN"


def extend_operations(editor):
    # 0080 identifies the scope guard by its columns. Preserve all existing
    # expressions verbatim, admitting just one new threadless operation.
    with editor.connection.cursor() as cursor:
        cursor.execute("""
            SELECT conname,pg_get_expr(conbin,conrelid),
              ARRAY(SELECT attname::text FROM pg_attribute
                    WHERE attrelid=g.conrelid AND attnum=ANY(g.conkey) ORDER BY attname)
            FROM pg_constraint g WHERE conrelid='public.core_cqact'::regclass AND contype='c'
        """)
        checks = cursor.fetchall()
    for columns in (["operation"], ["board_uuid", "operation", "thread_uuid"]):
        matches = [(name, expr) for name, expr, keys in checks if keys == columns and "ELECT_VACANCY" in expr]
        if len(matches) != 1:
            raise RuntimeError(f"core_cqact expected one ELECT_VACANCY guard for {columns}, found {len(matches)}.")
        name, expr = matches[0]
        name = editor.quote_name(name)
        permitted = "TRUE" if len(columns) == 1 else "board_uuid IS NULL AND thread_uuid IS NULL"
        editor.execute(
            f"ALTER TABLE public.core_cqact DROP CONSTRAINT {name}, ADD CONSTRAINT {name} "
            f"CHECK (CASE WHEN operation='COURSE_VISIBILITY' THEN {permitted} "
            f"ELSE ({expr}) END)", params=None,
        )


def install(apps, editor):
    # Preserve intervening changes to shared functions. A missing or ambiguous
    # anchor aborts the atomic migration before any function is replaced.
    effects = "'CIRCLE_REPORTING','CIRCLE_COURSE_VISIBILITY'"
    edits = {
        "cq_input()": [
            (REFERRAL, """IF NEW.operation='INITIATE' AND NEW.request#>>'{attachment,kind}'='CIRCLE_COURSE_VISIBILITY' THEN
   NEW.facts:=NEW.facts||public.edu_visibility_repeat(NEW,v_stamp);
 END IF;
 IF NEW.operation IN ('SETTLE','NO_BALLOT') AND EXISTS(
    SELECT FROM public.core_cqact i WHERE i.thread_uuid=NEW.thread_uuid AND i.operation='INITIATE'
      AND i.request#>>'{attachment,kind}'='CIRCLE_COURSE_VISIBILITY')
 THEN
   -- The next decision stays in this Circle. Do not refer to another body.
   NEW.facts:=NEW.facts||(SELECT CASE
     WHEN step ? 'repeat_result' THEN jsonb_build_object('visibility_next','CIRCLE_COORDINATOR')
     WHEN step ? 'repeat_of' THEN jsonb_build_object('visibility_next','REPEAT_VOTE')
     ELSE '{}'::jsonb END
     FROM public.core_cqact i CROSS JOIN LATERAL public.edu_visibility_outcome(i,NEW,v_stamp) AS decision(step)
     WHERE i.thread_uuid=NEW.thread_uuid AND i.operation='INITIATE');
 ELS""" + REFERRAL),
            (SOURCE, """ELSIF NEW.operation='COURSE_VISIBILITY' THEN
   IF NEW.board_uuid IS NOT NULL OR NEW.thread_uuid IS NOT NULL THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
   NEW.facts:=public.edu_visibility_direct(NEW.organism_id,NEW.actor_id,NEW.request,NEW.received_at,v_stamp);
   v_source:=NEW.facts#>'{authority,office}';
 """ + SOURCE),
            ("WHEN 'ELECT_VACANCY' THEN ARRAY['ending']",
             "WHEN 'COURSE_VISIBILITY' THEN ARRAY['circle','choice','predecessor','reason','first_result','repeat_result'] "
             "WHEN 'ELECT_VACANCY' THEN ARRAY['ending']"),
            (FACTS, """ELSIF NEW.operation='COURSE_VISIBILITY' THEN
   IF v_source IS NULL THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
 """ + FACTS),
        ],
        "cq_complete()": [
            (COMPLETE, """IF v_act.operation='COURSE_VISIBILITY' THEN
   IF v_act.authority_source IS DISTINCT FROM v_act.facts#>'{authority,office}'
      OR v_act.facts->'authority' IS DISTINCT FROM public.edu_visibility_basis(
           v_act.organism_id,v_act.actor_id,v_act.request,public.intevia_clock_statement())
   THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
   RETURN NULL;
 END IF;
 """ + COMPLETE),
        ],
        "s015_entitlement_effective(uuid,text,timestamptz)": [
            ("'DISCUSSION_CUSTOM_CATEGORIES'", "'DISCUSSION_CUSTOM_CATEGORIES','COURSE_MEMBER_VISIBILITY'"),
        ],
        "cq3_apply()": [
            ("->>'domain' IN ('COMMITTEE','CIRCLE_REPORTING')",
             "->>'domain' IN ('COMMITTEE','CIRCLE_REPORTING','CIRCLE_COURSE_VISIBILITY')"),
        ],
        "cq3_plan(bigint,uuid,bigint,jsonb,timestamptz)": [
            ("'SETTINGS','CIRCLE_REPORTING'", "'SETTINGS'," + effects),
            ("IF op='CIRCLE_REPORTING' THEN",
             "IF op='CIRCLE_COURSE_VISIBILITY' THEN RETURN public.edu_visibility_plan("
             "p_lo,p_board,p_actor,p_attachment,p_cut); END IF;\n IF op='CIRCLE_REPORTING' THEN"),
        ],
    }
    # The implementation itself is the version. Reuse the Circle receipt
    # checks and the same result citation in both halves of the ILC pair.
    for signature in ("cq3_check_committed(public.core_cqact)",
                      "cq_append()", "cq_event_matches(public.core_livingorganismevent)"):
        edits[signature] = [("->>'domain'='CIRCLE_REPORTING'", "->>'domain' IN (" + effects + ")")]
    definitions = []
    with editor.connection.cursor() as cursor:
        for signature, replacements in edits.items():
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", ["public." + signature])
            definition = cursor.fetchone()[0]
            for anchor, replacement in replacements:
                count = definition.count(anchor)
                if count != 1:
                    raise RuntimeError(f"{signature} expected {anchor!r} once, found {count}.")
                definition = definition.replace(anchor, replacement)
            definitions.append(definition)
    extend_operations(editor)
    editor.execute(SQL, params=None)
    for definition in definitions:
        editor.execute(definition, params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0160_education_sessions")]
    operations = [migrations.RunPython(install)]
