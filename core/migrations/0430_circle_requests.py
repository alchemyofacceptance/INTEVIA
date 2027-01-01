from django.db import migrations


# One new act in a Circle's own chain: requests to join go off or on. The rules that list the known acts learn it, and nothing in them is loosened.
SQL = r"""
CREATE FUNCTION public.circle_requests_office(p_circle bigint, p_person bigint, p_cut timestamptz, p_known timestamptz)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
 SELECT CASE WHEN c.kind='GENERIC' THEN public.circle_current_office(c.id,p_person,p_cut,p_known)
             ELSE public.u4j_office(c.id,p_person,p_cut,p_known) END
 FROM public.core_circle c WHERE c.id=p_circle AND c.kind IN ('GENERIC','FINANCE','OPERATIONS')
  AND NOT EXISTS (SELECT FROM public.cmt_mandates h WHERE h.organism_id=c.parent_organism_id AND h.circle_id=c.id)
$$;

-- With no entry, requests are on.
CREATE FUNCTION public.circle_requests_on(p_circle bigint, p_before bigint, p_known timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT coalesce((SELECT e.evidence_reference='requests:on' FROM public.core_circlestateevent e
  WHERE e.circle_id=p_circle AND e.action='SET_REQUESTS' AND e.recorded_at<=p_known
    AND (p_before IS NULL OR e.sequence<p_before) ORDER BY e.sequence DESC LIMIT 1),true)
$$;

DO $patch$
DECLARE body text; needle text;
BEGIN
 body:=pg_get_functiondef('public.circle_guard_active_event()'::regprocedure);
 needle:='NEW.action NOT IN (''OPEN_WORK'',''LEAVE_CIRCLE'',''CLAIM_WORK'')';
 IF cardinality(string_to_array(body,needle))<>2 THEN RAISE EXCEPTION 'CIRCLE_REQUESTS_EDGE'; END IF;
 EXECUTE replace(body,needle,'NEW.action NOT IN (''OPEN_WORK'',''LEAVE_CIRCLE'',''CLAIM_WORK'',''SET_REQUESTS'')');

 body:=pg_get_functiondef('public.circle_command_valid()'::regprocedure);
 needle:=E' IF NEW.action=''CREATE_DORMANT'' AND c.kind<>''GOVERNANCE'' AND starts_with(';
 IF cardinality(string_to_array(body,needle))<>2 THEN RAISE EXCEPTION 'CIRCLE_REQUESTS_COMMAND'; END IF;
 EXECUTE replace(body,needle,$branch$ IF NEW.action='SET_REQUESTS' THEN
    act:='SET_REQUESTS:'||NEW.evidence_reference;
    IF NEW.evidence_reference NOT IN ('requests:on','requests:off')
       OR (NEW.evidence_reference='requests:on')=public.circle_requests_on(c.id,NEW.sequence,NEW.recorded_at)
       OR NEW.prior_state IS DISTINCT FROM 'ACTIVE' OR NEW.resulting_state<>'ACTIVE'
       OR NEW.actor_state<>'PARTY' OR NEW.actor_id IS DISTINCT FROM NEW.enterer_identity_id
       OR NEW.entry_mode<>'TRANSPORT' OR NEW.effective_until IS NOT NULL
       OR NEW.effective_at<>NEW.received_at OR NEW.occurred_at<>NEW.effective_at OR NEW.received_at>NEW.recorded_at
       OR NEW.authority_basis_id IS DISTINCT FROM lo.founding_authority_basis_id
       OR NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
            WHERE i.id=NEW.actor_id AND i.access_epoch=NEW.actor_access_epoch AND i.access_state='active' AND u.is_active)
    THEN RAISE EXCEPTION 'CIRCLE_REQUESTS_SHAPE' USING ERRCODE='23514'; END IF;
    IF NEW.authority_decision_reference IS DISTINCT FROM public.circle_office_decision(
          public.circle_requests_office(c.id,NEW.actor_id,NEW.effective_at,NEW.recorded_at),c.circle_uuid,act,NEW.actor_id,NEW.actor_id)
       OR NEW.authority_decision_reference IS DISTINCT FROM public.circle_office_decision(
          public.circle_requests_office(c.id,NEW.actor_id,public.intevia_clock_instant(),public.intevia_clock_instant()),
          c.circle_uuid,act,NEW.actor_id,NEW.actor_id)
    THEN RAISE EXCEPTION 'CIRCLE_REQUESTS_OFFICE' USING ERRCODE='23514'; END IF;
    RETURN NULL;
 END IF;
$branch$||needle);

 body:=pg_get_functiondef('public.s015_append_event(text,bigint,text,text,timestamptz,timestamptz,timestamptz,bigint,bigint,text,text,text,text,jsonb,timestamptz,uuid,bigint,integer,bigint,text,text)'::regprocedure);
 needle:='''CREATE_DORMANT'',''LEAVE_CIRCLE'',''OPEN_WORK'',''CLAIM_WORK''';
 IF cardinality(string_to_array(body,needle))<>2 THEN RAISE EXCEPTION 'CIRCLE_REQUESTS_WRITER'; END IF;
 EXECUTE replace(body,needle,needle||',''SET_REQUESTS''');

 -- The entry changes no state, so a dormancy that is recorded late still counts from its own day.
 body:=pg_get_functiondef('public.s015_reduce_projection(text,bigint[])'::regprocedure);
 needle:='e.action IN (''OPEN_WORK'',''CLAIM_WORK'',''LEAVE_CIRCLE'')';
 IF cardinality(string_to_array(body,needle))<>2 THEN RAISE EXCEPTION 'CIRCLE_REQUESTS_STATE'; END IF;
 EXECUTE replace(body,needle,'e.action IN (''OPEN_WORK'',''CLAIM_WORK'',''LEAVE_CIRCLE'',''SET_REQUESTS'')');
END $patch$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0423_rules_named_in_the_motion")]
    operations = [migrations.RunSQL(SQL)]
