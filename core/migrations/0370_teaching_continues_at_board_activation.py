"""Continue standing delivery grants across the change of decision maker.

Forward-only; only the installed read rule changes. Never resurrect a
pre-takeover decision after loss and reactivation.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


BEFORE = """ ), live AS (
   SELECT d.*, c.id AS circle_key,
     (public.s015_fold_effective_state('core_circle',c.id,t,k)='ACTIVE'"""

AFTER = """ ), activation AS MATERIALIZED (
   SELECT e.effective_at AS starts, e.effective_at-interval '1 microsecond' AS cut,
          e.recorded_at AS seen, e.circle_id AS board, e.event_uuid AS tenure
   FROM authority a JOIN public.core_circlestateevent e
     ON e.event_uuid=(a.basis->>'epoch')::uuid
   WHERE a.basis->>'route'='BOARD' AND e.action='ACTIVATE'
     AND e.circle_id=(a.basis->>'board')::bigint
 ), prior AS MATERIALIZED (
   -- Read the immediately preceding non-Board epoch at the activation cut.
   -- Recursion ends there: a non-Board route has no activation row.
   SELECT b.*, CASE WHEN public.education_route(org,b.cut,b.seen)->>'route'
                             IN ('COORDINATOR','MEMBERS')
                 THEN public.education_current(org,b.cut,b.seen) END AS state_
   FROM activation b
 ), inherited AS MATERIALIZED (
   SELECT d.*, (g.value->>'operating')::boolean AS standing_at_start
   FROM prior p CROSS JOIN LATERAL jsonb_each(p.state_->'grants') g
   JOIN public.core_educationdecision d ON d.reference=(g.value->>'decision')::uuid
   WHERE d.organisation_id=org
     AND (
       (g.value->>'operating')::boolean
       -- Preserve a paused free-plan allocation set rather than choosing a
       -- winner by removing an unseated reservation. It cannot operate again.
       OR (p.state_#>>'{package,tier}'='FREE'
           AND (SELECT count(*) FROM jsonb_object_keys(p.state_->'grants'))>1
           AND EXISTS (SELECT FROM jsonb_each(p.state_->'grants') h
                       WHERE (h.value->>'operating')::boolean))
     )
     -- A legacy Board delivery decision made without this grant in its
     -- preview takes precedence; settings alone do not displace delivery.
     AND NOT EXISTS (SELECT FROM history n
       WHERE n.scope IN ('DELIVERY','BOTH','DEFAULT')
         AND (n.preview->'grants'->g.key->>'decision') IS DISTINCT FROM d.reference::text)
     -- Do not retrospectively displace a Board that used its old default.
     AND NOT EXISTS (SELECT FROM public.core_curriculumversion v
       JOIN public.core_curriculum c ON c.id=v.curriculum_id
       WHERE c.organisation_id=org AND v.owner_id=p.board
         AND v.occurred_at>=p.starts AND v.occurred_at<=least(t,k))
     AND NOT EXISTS (SELECT FROM public.core_courserelease r
       JOIN public.core_courseplacement x ON x.id=r.placement_id
       JOIN public.core_curriculumversion v ON v.id=x.introduced_in_id
       JOIN public.core_curriculum c ON c.id=v.curriculum_id
       WHERE c.organisation_id=org AND r.delivery_grant=p.tenure
         AND r.occurred_at>=p.starts AND r.occurred_at<=least(t,k))
 ), delivery_history AS (
   SELECT d.*, true AS standing_at_start FROM history d
   UNION ALL
   SELECT * FROM inherited
 ), live AS (
   SELECT d.*, c.id AS circle_key,
     (d.standing_at_start AND public.s015_fold_effective_state('core_circle',c.id,t,k)='ACTIVE'"""

RULES = (
    ("public.education_current(bigint,timestamptz,timestamptz)",
     "99b1d2fbeaf59b4ffca737f4ba0df398191c243ea6c3e3492766625ee23f6fbe",
     BEFORE, AFTER,
     ("FROM history d JOIN public.core_circle c ON c.circle_uuid=d.target",
      "FROM delivery_history d JOIN public.core_circle c ON c.circle_uuid=d.target"),
     ("SELECT d.* FROM live d WHERE d.scope IN ('SETTINGS','BOTH')",
      "SELECT d.* FROM live d WHERE d.scope IN ('SETTINGS','BOTH')\n"
      "    AND EXISTS (SELECT FROM history n WHERE n.reference=d.reference)")),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0367_meeting_return")]
    operations = [migrations.RunPython(install)]
