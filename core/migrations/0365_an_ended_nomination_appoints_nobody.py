"""An ended nomination appoints nobody, also by a direct call (direction 265, finding 3).

Two installed rules each gain one condition, and each is pinned to the installed predecessor text. Both only narrow.

public.u4a_issuer                 Finance, Operations and Applications Circles: who may complete an appointment.
public.circle_appointing_office   a General Circle: the same. A committee's chair, whom the body that formed the
                                  committee appoints, keeps that body's own rule.

No row, no table, no trigger. A request in progress that has not ended is completed as before. One that a page already
showed as ended can no longer be completed past the page. Forward-only (practice item 340)."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

APPOINT = "        p.action='PROPOSE' AND p.actor_id=p_actor AND p.enterer_identity_id=p_actor\n"
APPOINT_NEW = APPOINT + "        AND NOT EXISTS (SELECT FROM public.circle_nomination_ended(a.id,p_cut,p_known))\n"

GENERAL = " FROM public.core_circle x WHERE x.id=c AND x.kind='GENERIC'\n"
GENERAL_NEW = """ FROM public.core_circle x WHERE x.id=c AND x.kind='GENERIC'
 AND (public.cmt_appointment(c,actor,subject,nominee_office,at_time,known) IS NOT NULL
      OR NOT EXISTS (SELECT FROM public.core_contextualroleassignment a
          CROSS JOIN LATERAL public.circle_nomination_ended(a.id,at_time,known)
          WHERE a.assignment_uuid=nominee_office AND a.circle_id=c))
"""

RULES = (
    ("public.u4a_issuer(bigint,bigint,bigint,uuid,text,timestamptz,timestamptz)",
     "5c5f31b33c929984e7381ade935f1206ba6779664e559def417693d8e6dd9eae", APPOINT, APPOINT_NEW),
    ("public.circle_appointing_office(bigint,bigint,bigint,uuid,timestamptz,timestamptz)",
     "d5a9edf756f7a704135e1e8f836101c265d59e3751ba231154a3802f7b2f5ccc", GENERAL, GENERAL_NEW),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0364_when_a_nomination_ended")]
    operations = [migrations.RunPython(install)]
