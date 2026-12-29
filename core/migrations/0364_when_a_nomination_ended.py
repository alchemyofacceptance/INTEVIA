"""When a nomination for a Circle Coordinator's office stopped waiting, and why (direction 265, findings 2 and 3).

One new reading, and no rule changes here. It was the pages' own reading before (core/circle_recovery.py, _ENDED), and
the engine did not know it, so a direct call could still use what the page had closed. ASKER_GONE is new.

PUT_AWAY     a Coordinator put the acceptance away.
OVERTAKEN    it was made for an empty office, and somebody else has taken that office since.
UNANSWERED   nobody answered in the seven days that a Circle with a task gives.
ASKER_GONE   in a Circle with a task only the person who asked can complete it, from the very office they asked from,
             and that office ended, its term passed, or they left the organisation. The proposal names the office by
             its recorded decision.

Each reason rests on what the record keeps for good, so a nomination that once ended never stands again (direction 282,
finding 1). While the person who asked is only suspended, or their sign-in is closed, nothing has ended: it waits.

No row, no table, no trigger. A request in progress is only read. Forward-only (practice item 340)."""

from django.db import migrations

SQL = """
CREATE FUNCTION public.circle_nomination_ended(p_office bigint,p_cut timestamptz,p_known timestamptz)
 RETURNS TABLE(ended_at timestamptz,reason text)
 LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path=pg_catalog SET row_security=off
 AS $ended$
 SELECT found.ended_at,found.reason
 FROM public.core_contextualroleassignment a
 JOIN public.core_circle c ON c.id=a.circle_id
 JOIN public.core_organismmembership m ON m.id=a.membership_id
 JOIN public.core_contextualroleassignmentstateevent p ON p.assignment_id=a.id AND p.sequence=1 AND p.action='PROPOSE'
  AND p.effective_at<=p_cut AND p.recorded_at<=p_known
 CROSS JOIN LATERAL (
   SELECT s.set_aside_at,'PUT_AWAY' FROM public.core_circleofficesetaside s
    WHERE s.assignment_id=a.id AND s.set_aside_at<=p_known
   UNION ALL
   SELECT min(e.recorded_at),'OVERTAKEN'
     FROM public.core_contextualroleassignment o
     JOIN public.core_organismroledefinition od ON od.id=o.role_definition_id AND od.scope='CIRCLE' AND od.code='COORDINATOR'
     JOIN public.core_contextualroleassignmentstateevent e ON e.assignment_id=o.id AND e.action='ASSIGN'
    WHERE o.circle_id=c.id AND o.id<>a.id AND e.recorded_at>p.recorded_at AND e.recorded_at<=p_known
      AND NOT EXISTS (SELECT FROM public.core_contextualroleassignment h
        JOIN public.core_organismroledefinition hd ON hd.id=h.role_definition_id AND hd.scope='CIRCLE' AND hd.code='COORDINATOR'
        WHERE h.circle_id=c.id AND public.s015_fold_effective_state(
            'core_contextualroleassignment',h.id,p.recorded_at,p.recorded_at)='ACTIVE')
   UNION ALL
   SELECT p.recorded_at+interval '168 hours','UNANSWERED'
    WHERE c.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND NOT public.u4a_in_time(p.recorded_at,p_known)
      AND public.circle_office_consent(a.id,p_cut,p_known) IS NULL
   UNION ALL
   SELECT gone.ended_at,'ASKER_GONE'
     FROM public.core_organismmembership asker
     CROSS JOIN LATERAL (
       SELECT greatest(e.effective_at,e.recorded_at) FROM public.core_organismmembershiptransition e
        WHERE e.membership_id=asker.id AND e.resulting_state IN ('ENDED','PRIVACY_TRANSFORMED')
          AND e.recorded_at>p.recorded_at AND e.effective_at<=p_cut AND e.recorded_at<=p_known
       UNION ALL
       SELECT over.at FROM public.core_contextualroleassignment held
         CROSS JOIN LATERAL (
           SELECT greatest(e.effective_at,e.recorded_at) FROM public.core_contextualroleassignmentstateevent e
            WHERE e.assignment_id=held.id AND e.resulting_state IN ('ENDED','PRIVACY_TRANSFORMED')
              AND e.effective_at<=p_cut AND e.recorded_at<=p_known
           UNION ALL
           SELECT e.effective_until FROM public.core_contextualroleassignmentstateevent e
            WHERE e.assignment_id=held.id AND e.action='ASSIGN' AND e.effective_until_state='FIXED'
              AND e.recorded_at<=p_known AND e.effective_until<=least(p_cut,p_known)
              AND NOT EXISTS (SELECT FROM public.core_contextualroleassignmentstateevent renewed
                WHERE renewed.assignment_id=held.id AND renewed.action='ASSIGN' AND renewed.sequence>e.sequence
                  AND renewed.recorded_at<e.effective_until)) over(at)
        WHERE held.membership_id=asker.id
          AND p.authority_decision_reference=public.circle_office_decision(held.assignment_uuid,c.circle_uuid,
              'NOMINATE:'||a.assignment_uuid||':'||p.evidence_reference,p.actor_id,m.identity_id)) gone(ended_at)
    WHERE c.kind IN ('APPLICATION','FINANCE','OPERATIONS')
      AND asker.living_organism_id=c.parent_organism_id AND asker.identity_id=p.actor_id
 ) found(ended_at,reason)
 WHERE a.id=p_office AND found.ended_at IS NOT NULL
 ORDER BY found.ended_at,found.reason LIMIT 1
 $ended$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0363_a_circle_with_a_task_finds_its_coordinator")]
    operations = [migrations.RunSQL(SQL)]
