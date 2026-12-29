"""Enforce the recorded answer on Board decisions in Discussion. Forward only."""
from django.db import migrations


ANSWER = """
CREATE FUNCTION public.cq_meeting_only(p_lo bigint, p_board uuid, p_thread uuid)
RETURNS boolean LANGUAGE sql STABLE AS $function$
 SELECT public.cq_board_vote(p_board,p_thread) AND coalesce((
   SELECT r.rule->>'answer'='NO' FROM public.core_votingrulecheck r
   JOIN public.core_discboard b ON b.organism_id=r.living_organism_id
   WHERE b.board_uuid=p_board AND b.organism_id=p_lo
     AND r.body='BOARD' AND r.line='outside' ORDER BY r.id DESC LIMIT 1
 ),false)
$function$;
-- Everybody may run a new function unless a migration takes that away, and none does here. The grant by name is
-- only a second hold. A managed database may refuse a grant to a login, and that must not stop the migration
-- (direction 505, as migration 0334 does it).
DO $$
BEGIN
 IF EXISTS(SELECT FROM pg_catalog.pg_roles WHERE rolname='intevia_web')
    AND NOT has_function_privilege('intevia_web','public.cq_meeting_only(bigint,uuid,uuid)','EXECUTE') THEN
   BEGIN
     GRANT EXECUTE ON FUNCTION public.cq_meeting_only(bigint,uuid,uuid) TO intevia_web;
   EXCEPTION WHEN OTHERS THEN
     GRANT EXECUTE ON FUNCTION public.cq_meeting_only(bigint,uuid,uuid) TO PUBLIC;
   END;
 END IF;
END $$;
"""


def guard_openings(apps, schema_editor):
    # Keep the installed bodies (including election and Clarity rules), identities and rights.
    with schema_editor.connection.cursor() as cursor:
        def amend(signature, changes):
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
            source, = cursor.fetchone()
            for before, after in changes:
                if source.count(before) != 1:
                    raise RuntimeError(f"502: unexpected definition of {signature}")
                source = source.replace(before, after)
            cursor.execute(source, params=None)

        # At initiation an incoming election has no stored attachment yet. Use the
        # very branch that recognises a Board decision before tagging its Clarity.
        tag = "v_facts:=v_facts||jsonb_build_object('board_clarity_rule','SEATED_QUESTIONS');"
        amend("public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)", [
            (tag, """IF public.cq_meeting_only(p_lo,p_board,p_thread) THEN
       PERFORM public.cq_refuse('CQ_MEETING_ONLY');
     END IF;
     """ + tag),
        ])
        # A deadline must still complete. Record why no ballot opened on RULE_OPEN.
        # Settlement of a running ballot is unconditional. Only its new attempt is gated.
        opening = "IF p_op IN ('PROCEED','RULE_OPEN','REOPEN_VOTE') THEN"
        amend("public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)", [
            (opening, opening + """
   IF p_op<>'RULE_OPEN' AND public.cq_meeting_only(p_lo,p_board,p_thread) THEN
     PERFORM public.cq_refuse('CQ_MEETING_ONLY');
   END IF;"""),
            ("IF v_stale<>'[]'::jsonb THEN v_block:='CQ_LAW';",
             """IF public.cq_meeting_only(p_lo,p_board,p_thread) THEN v_block:='CQ_MEETING_ONLY';
     ELSIF v_stale<>'[]'::jsonb THEN v_block:='CQ_LAW';"""),
            ("CASE v_block WHEN 'CQ_LAW'", """CASE v_block WHEN 'CQ_MEETING_ONLY' THEN 'NO_DECISION_MEETING_ONLY'
             WHEN 'CQ_LAW'"""),
            ("IF att IS NOT NULL AND v_retry THEN", """IF v_retry AND public.cq_meeting_only(p_lo,p_board,p_thread) THEN
   v_retry:=false;
 END IF;
 IF att IS NOT NULL AND v_retry THEN"""),
        ])


class Migration(migrations.Migration):
    dependencies = [("core", "0346_board_outside")]
    operations = [migrations.RunSQL(ANSWER), migrations.RunPython(guard_openings)]
