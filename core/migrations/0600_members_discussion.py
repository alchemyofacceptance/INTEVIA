from django.db import migrations


# Count distinct current holders in this place, never a substitute Chair or an office elsewhere.
SQL = """
CREATE FUNCTION public.disc_local_coordinators(org bigint, place bigint, cut timestamptz)
RETURNS TABLE(person bigint) LANGUAGE sql STABLE AS $$
 SELECT DISTINCT m.identity_id FROM public.core_organismmembership m
 JOIN public.core_contextualroleassignment a ON a.membership_id=m.id
 JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
 WHERE place IS NULL AND m.living_organism_id=org AND a.circle_id IS NULL AND r.code='COORDINATOR'
   AND public.circle_lo_office(org,m.identity_id,cut,cut) IS NOT NULL
 UNION
 SELECT h.person FROM public.core_circle c
 CROSS JOIN LATERAL public.circle_holders(c.id,cut,cut) h
 WHERE c.id=place AND c.parent_organism_id=org
$$;
-- This person holds the office here, and somebody else does too.
CREATE FUNCTION public.disc_two_coordinators(org bigint, place bigint, reader bigint, cut timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT count(*)>1 AND coalesce(bool_or(person=reader),false) FROM public.disc_local_coordinators(org,place,cut)
$$;
"""
BEFORE = "v_state:=public.disc_member_state(v_board.organism_id,p_person,p_cut);"
AFTER = """
 -- A new Topic needs two Coordinators here. What stands already stays open to whoever holds the office, a Board's Chair too.
 IF v_category.functional_code='COORDINATION' AND v_op='START' AND NOT public.edu_asker(p_payload,p_person,p_cut)
    AND NOT public.disc_two_coordinators(v_board.organism_id,v_board.circle_id,p_person,p_cut) THEN RETURN NULL; END IF;
 """ + BEFORE


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.discp_source(jsonb,bigint,timestamptz)'::regprocedure)")
        source, = cursor.fetchone()
        if source.count(BEFORE) != 1 or "public.edu_asker" not in source:
            raise RuntimeError("Expected the posting rule with the Course question exception")
        cursor.execute(SQL, params=None)
        cursor.execute(source.replace(BEFORE, AFTER), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0580_board_meetings_are_finished")]
    operations = [migrations.RunPython(install)]
