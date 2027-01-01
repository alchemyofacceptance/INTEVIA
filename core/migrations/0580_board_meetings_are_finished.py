"""Who leads where the constitution is silent, and how a Board that decides only at meetings confirms its constitution."""

from django.db import migrations


SQL = """
-- The Secretary, then the Treasurer (capture AOW). Where two people hold one of these offices, neither leads by it.
CREATE FUNCTION public.meeting_stand_ins(k bigint,t timestamptz)
RETURNS TABLE(person bigint,capacity text,office uuid) LANGUAGE sql STABLE AS $$
 SELECT s.person,s.capacity,s.office FROM (
   SELECT u.identity_id AS person,d.code::text AS capacity,a.assignment_uuid AS office,
          count(*) OVER (PARTITION BY d.code) AS holders
   FROM public.core_boardmeeting m JOIN public.core_circle c ON c.id=m.board_id
   JOIN public.core_organismroledefinition d ON d.living_organism_id=c.parent_organism_id
   JOIN public.core_contextualroleassignment a ON a.role_definition_id=d.id
   JOIN public.core_organismmembership u ON u.id=a.membership_id AND u.living_organism_id=c.parent_organism_id
   WHERE m.id=k AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM' AND d.code IN ('SECRETARY','TREASURER')
   AND public.elect_office_effective(a.id,t,t)) s WHERE s.holders=1
$$;

-- As migration 0420 knows the vote that confirms the constitution read from a file.
CREATE FUNCTION public.meeting_confirms_constitution(p_lo bigint,p_thread uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS (
   SELECT FROM public.core_boardconfirmationitem item
   JOIN public.core_livingorganism lo ON lo.id=item.living_organism_id
   JOIN public.core_libraryresource r ON r.id=item.resource_id
   JOIN public.core_organismlawbinding law ON law.organism_id=lo.id
     AND law.resource_id=r.id AND law.version_id=item.version_id AND law.law_class='ARTICLE'
   WHERE item.thread_uuid=p_thread AND lo.id=p_lo
     AND r.resource_id='constitution-words-'||replace(lo.organism_id::text,'-',''))
$$;
"""


def install(apps, schema_editor):
    with schema_editor.connection.cursor() as c:
        def amend(sig, *changes):
            c.execute("SELECT pg_get_functiondef(%s::regprocedure)", ["public." + sig])
            body, = c.fetchone()
            for before, after in changes:
                if body.count(before) != 1:
                    raise RuntimeError(f"795: unexpected definition of {sig}")
                body = body.replace(before, after)
            c.execute(body, params=None)

        found = "   ORDER BY o.capacity LIMIT 1;"
        amend("meeting_selection(bigint,timestamptz)",
              ("route IN ('VICE','VICE_CHOICE')", "route IN ('VICE','VICE_CHOICE','OFFICES')"),
              (found, found + """
 IF leader IS NULL AND route='OFFICES' AND t>=wait_until THEN
   SELECT to_jsonb(o) INTO leader FROM public.meeting_stand_ins(k,t) o JOIN public.meeting_here_at(k,t) h USING(person)
     ORDER BY o.capacity LIMIT 1;
 END IF;"""),
              ("route NOT IN ('CHOICE','VICE_CHOICE')", "route NOT IN ('CHOICE','VICE_CHOICE','OFFICES')"))
        amend("meeting_order_guard()", ('{"order":"VICE_CHOICE","minutes":0}', '{"order":"OFFICES","minutes":0}'))
        # Every trustee in office must be here to open this vote, and must vote for. Nobody has a casting vote in it.
        need = " need:=public.meeting_needed(rules,total);"
        amend("meeting_plan(uuid,timestamptz)", (need, """ IF public.meeting_confirms_constitution(i.organism_id,topic) THEN
   rules:=(rules-ARRAY['third','share','quorum_share_numerator','quorum_share_denominator','quorum_share_rounding'])
     ||'{"quorum_form":"PERCENT","quorum_value":100,"threshold":"FRACTION","numerator":1,"denominator":1,
         "threshold_base":"ELIGIBLE","casting":{"holder":"NONE"},"constitution_confirmation":true}'::jsonb;
 END IF;
""" + need))


class Migration(migrations.Migration):
    dependencies = [("core", "0561_the_voting_policy_as_the_counts_own_rules")]
    operations = [migrations.RunSQL(SQL), migrations.RunPython(install)]
