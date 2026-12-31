from django.db import migrations


# Preserve the installed signatures and ACLs. Keep each expensive proof behind its
# own selection so planner changes cannot push it in front of the relevant keys.
SQL = r"""
CREATE OR REPLACE FUNCTION public.circle_generic_offices(c_id bigint, at_time timestamp with time zone, known timestamp with time zone)
 RETURNS TABLE(office_uuid uuid, member uuid, person bigint)
 LANGUAGE sql
 STABLE STRICT
AS $function$
 WITH assigned AS MATERIALIZED (
 SELECT a.assignment_uuid,m.membership_uuid,m.identity_id,c.id AS circle_key,m.id AS member_key
 FROM public.core_circle c
 JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
 CROSS JOIN LATERAL public.c2_seat_facts(lo.id,at_time,known) f
 JOIN public.core_contextualroleassignment a ON a.id=f.assignment_id AND a.circle_id=c.id
 JOIN public.core_organismmembership m ON m.id=f.membership_id
 JOIN public.core_contextualroleassignmentstateevent e ON e.assignment_id=a.id AND e.sequence=2 AND e.action='ASSIGN'
 JOIN public.core_contextualroleassignmentstateevent proposal ON proposal.id=e.predecessor_id AND proposal.assignment_id=a.id
 JOIN public.core_circleparticipation place ON place.circle_id=c.id AND place.membership_id=m.id
      AND proposal.evidence_reference='place:'||place.participation_uuid
 LEFT JOIN public.core_contextualroleassignment issuer ON issuer.assignment_uuid::text=split_part(e.evidence_reference,'|',2)
      AND split_part(e.evidence_reference,'|',7)<>'RC1'
 LEFT JOIN public.core_organismmembership signer ON signer.id=issuer.membership_id AND signer.living_organism_id=lo.id
 LEFT JOIN public.core_organismroledefinition role ON role.id=issuer.role_definition_id AND role.code='COORDINATOR'
 WHERE c.id=c_id AND c.kind='GENERIC' AND (NOT lo.platform_root OR public.r_circle_root_qualified(lo.id,at_time,known)) AND a.id IS DISTINCT FROM issuer.id
 AND f.role_scope='CIRCLE' AND f.role_code='COORDINATOR' AND f.standing='QUALIFIED'
 AND ((signer.identity_id=e.enterer_identity_id AND role.living_organism_id=lo.id AND (
         (role.scope='CIRCLE' AND issuer.circle_id=c_id AND split_part(e.evidence_reference,'|',7)='')
         OR (role.scope='LIVING_ORGANISM' AND issuer.circle_id IS NULL AND (
            split_part(e.evidence_reference,'|',7)='CB1' OR (split_part(e.evidence_reference,'|',7)=''
            AND place.birth_event_id IS NOT NULL AND signer.id=m.id AND proposal.actor_id=m.identity_id)))))
      OR (split_part(e.evidence_reference,'|',7)='CMT' AND
               EXISTS(SELECT FROM public.core_cqact authorised WHERE authorised.act_uuid::text=split_part(e.evidence_reference,'|',2)
               AND authorised.operation='IMPLEMENT' AND authorised.facts->'domain_plan'->'committee'->>'act'='FILL_CHAIR'
               AND authorised.facts->'domain_plan'->'committee'->>'assignment'=a.assignment_uuid::text))
      OR (split_part(e.evidence_reference,'|',7)='EDU' AND proposal.actor_id=m.identity_id
          AND e.enterer_identity_id=m.identity_id AND place.birth_event_id IS NOT NULL
          AND public.education_first_seat(c.id,m.identity_id,split_part(e.evidence_reference,'|',2),
                 proposal.evidence_reference,e.effective_at,e.recorded_at))
      OR (split_part(e.evidence_reference,'|',7)='RC1' AND proposal.actor_id=m.identity_id
          AND e.enterer_identity_id=m.identity_id AND split_part(e.evidence_reference,'|',2)=place.participation_uuid::text))
 AND e.resulting_state='ACTIVE' AND e.effective_until_state='NONE' AND e.effective_until IS NULL
 AND e.effective_at<=at_time AND e.recorded_at<=known AND e.received_at<=known
 AND NOT EXISTS (SELECT FROM public.core_circleparticipationend ended WHERE ended.participation_id=place.id
      AND ended.effective_at<=at_time AND ended.received_at<=known AND ended.recorded_at<=known)
 AND e.authority_decision_reference=public.circle_office_decision((CASE WHEN split_part(e.evidence_reference,'|',7) IN ('CMT','EDU') THEN split_part(e.evidence_reference,'|',2)::uuid ELSE coalesce(issuer.assignment_uuid,place.participation_uuid) END),c.circle_uuid,
      'APPOINT:'||a.assignment_uuid||':NONE',e.enterer_identity_id,m.identity_id)
 AND e.evidence_reference=public.circle_standing_text((CASE WHEN split_part(e.evidence_reference,'|',7) IN ('CMT','EDU') THEN split_part(e.evidence_reference,'|',2)::uuid ELSE coalesce(issuer.assignment_uuid,place.participation_uuid) END),proposal.evidence_reference,
      public.circle_office_consent(a.id,e.effective_at,e.recorded_at),public.c1b_period_at(m.id,at_time,known),e.event_uuid)
      || CASE split_part(e.evidence_reference,'|',7) WHEN 'RC1' THEN '|RC1' WHEN 'CB1' THEN '|CB1' WHEN 'CMT' THEN '|CMT' WHEN 'EDU' THEN '|EDU' ELSE '' END
 )
 SELECT assignment_uuid,membership_uuid,identity_id FROM assigned
 WHERE public.circle_place_at(circle_key,member_key,at_time,known)
$function$;

CREATE OR REPLACE FUNCTION public.disc_office(p_lo bigint, p_circle bigint, p_person bigint, p_cut timestamp with time zone)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE
AS $function$
DECLARE v_assignment uuid; v_organism uuid; v_circle uuid; v_as text; v_leads jsonb; v_board uuid;
BEGIN
 -- Every answer below needs an office given to this person: a Coordinator's seat in this very place or, for a
 -- Board, the Chair's office or an Organisation Coordinator's.
 IF NOT EXISTS(SELECT FROM public.core_organismmembership m
   JOIN public.core_contextualroleassignment a ON a.membership_id=m.id
   JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
   WHERE m.living_organism_id=p_lo AND m.identity_id=p_person AND (
     (r.code='COORDINATOR' AND a.circle_id IS NOT DISTINCT FROM p_circle)
     OR ((r.code='CHAIR' OR (r.code='COORDINATOR' AND a.circle_id IS NULL)) AND EXISTS(SELECT FROM public.core_circle c
       WHERE c.id=p_circle AND c.parent_organism_id=p_lo AND c.kind='GOVERNANCE')))) THEN RETURN NULL; END IF;
 SELECT organism_id INTO v_organism FROM public.core_livingorganism WHERE id=p_lo;
 IF p_circle IS NULL THEN
   v_assignment:=public.circle_lo_office(p_lo,p_person,p_cut,p_cut);
 ELSIF EXISTS(SELECT FROM public.core_organismmembership m
   JOIN public.core_contextualroleassignment a ON a.membership_id=m.id
   WHERE m.living_organism_id=p_lo AND m.identity_id=p_person AND a.circle_id=p_circle) THEN
   WITH assigned AS MATERIALIZED (
   SELECT a.id AS assignment_key,a.assignment_uuid,c.circle_uuid,c.id AS circle_key
   FROM public.core_circle c JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
   JOIN public.core_organismmembership m ON m.identity_id=p_person AND m.living_organism_id=p_lo
   JOIN public.core_contextualroleassignment a ON a.membership_id=m.id AND a.circle_id=c.id
   JOIN public.c2_seat_facts(p_lo,p_cut,p_cut) f ON f.assignment_id=a.id
   WHERE c.id=p_circle AND c.parent_organism_id=p_lo
     AND f.role_code='COORDINATOR' AND f.role_scope='CIRCLE' AND f.standing='QUALIFIED'
     AND public.circle_effective_state(c.id,p_cut,p_cut)='ACTIVE'
     AND public.s015_fold_effective_state('core_livingorganism',p_lo,p_cut,p_cut)='ACTIVE'
     AND public.c2_basis_in_force(lo.founding_authority_basis_id,p_cut,p_cut)
     AND (NOT lo.platform_root OR public.r_circle_root_qualified(p_lo,p_cut,p_cut))
   ), held AS MATERIALIZED (
     SELECT DISTINCT h.person FROM (SELECT DISTINCT circle_key FROM assigned) place
     CROSS JOIN LATERAL public.circle_holders(place.circle_key,p_cut,p_cut) h
     WHERE h.person=p_person
   )
   SELECT assignment_uuid,circle_uuid INTO v_assignment,v_circle
   FROM assigned WHERE EXISTS (SELECT FROM held)
   ORDER BY assignment_key LIMIT 1;
 END IF;
 IF p_circle IS NOT NULL THEN
   SELECT c.circle_uuid INTO v_board
   FROM public.core_circle c JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
   WHERE c.id=p_circle AND c.parent_organism_id=p_lo AND c.kind='GOVERNANCE'
     AND public.circle_effective_state(c.id,p_cut,p_cut)='ACTIVE'
     AND public.s015_fold_effective_state('core_livingorganism',p_lo,p_cut,p_cut)='ACTIVE'
     AND public.c2_basis_in_force(lo.founding_authority_basis_id,p_cut,p_cut)
     AND (NOT lo.platform_root OR public.r_circle_root_qualified(p_lo,p_cut,p_cut));
   IF v_board IS NOT NULL THEN
     v_circle:=v_board;
     v_leads:=public.board_leader(p_lo,p_circle,p_person,p_cut,v_assignment);
     v_assignment:=(v_leads->>'office')::uuid;
     v_as:=v_leads->>'as';
   END IF;
 END IF;
 IF v_assignment IS NULL OR NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
   WHERE i.id=p_person AND i.access_state='active' AND u.is_active) THEN RETURN NULL; END IF;
 RETURN jsonb_build_object('kind','OFFICE','reference',v_assignment,'organism',v_organism,'circle',v_circle,
   'route',CASE WHEN p_circle IS NULL THEN 'COORDINATOR_ROUTE' ELSE 'CIRCLE_COORDINATOR' END)
   ||CASE WHEN v_as IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('as',v_as) END;
END $function$;

CREATE OR REPLACE FUNCTION public.edu_clear_office(p_placement bigint, p_actor bigint, p_cut timestamp with time zone)
 RETURNS uuid
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog', 'public'
AS $function$
    WITH owner_place AS MATERIALIZED (
        SELECT c.id, c.circle_uuid, c.parent_organism_id AS lo
        FROM public.core_courseplacement p
        JOIN public.core_curriculumversion origin ON origin.id=p.introduced_in_id
        JOIN LATERAL (
            SELECT v.id, v.owner_id FROM public.core_curriculumversion v
            WHERE v.curriculum_id=origin.curriculum_id ORDER BY v.number DESC LIMIT 1
        ) current_head ON true
        JOIN public.core_curriculumcourse e ON e.revision_id=current_head.id AND e.placement_id=p.id
        JOIN public.core_circle c ON c.id=current_head.owner_id
        WHERE p.id=p_placement
    ), office AS MATERIALIZED (
    SELECT o.circle_uuid, public.disc_office(o.lo,o.id,p_actor,p_cut) AS proof FROM owner_place o
    WHERE public.disc_member_state(o.lo,p_actor,p_cut)='ACTIVE'
      AND public.disc_audience(o.lo,o.id,p_actor,'MEMBERS',p_cut)
    )
    SELECT circle_uuid FROM office
    WHERE proof->>'route'='CIRCLE_COORDINATOR'
      AND proof->>'circle'=circle_uuid::text
$function$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0392_collective_voice_ilc")]
    operations = [migrations.RunSQL(SQL)]
