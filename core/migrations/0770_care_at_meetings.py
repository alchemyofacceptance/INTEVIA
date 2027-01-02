"""Interim CARE authority where the Board's recorded answer permits only meeting votes."""
from django.db import migrations


# Extract the existing 0347 answer lookup, preserving the Board/topic guards of
# cq_meeting_only. Both the page and the office entry now ask the same answer.
ANSWER = """
CREATE FUNCTION public.board_meeting_only(p_lo bigint)
RETURNS boolean LANGUAGE sql STABLE AS $function$
 SELECT coalesce((
   SELECT r.rule->>'answer'='NO' FROM public.core_votingrulecheck r
   WHERE r.living_organism_id=p_lo AND r.body='BOARD' AND r.line='outside'
   ORDER BY r.id DESC LIMIT 1
 ),false)
$function$;

CREATE OR REPLACE FUNCTION public.cq_meeting_only(p_lo bigint, p_board uuid, p_thread uuid)
RETURNS boolean LANGUAGE sql STABLE AS $function$
 SELECT public.cq_board_vote(p_board,p_thread)
 AND EXISTS(SELECT FROM public.core_discboard b WHERE b.board_uuid=p_board AND b.organism_id=p_lo)
 AND public.board_meeting_only(p_lo)
$function$;
"""

OLD = """-- While the Board can vote, an office turns CARE off and never on.
    IF NEW.enabled AND public.circle_requests_board(NEW.organism_id,execution_at) THEN"""
NEW = """-- An office turns CARE off at once, and on only if no standing Board can vote in Discussion.
    IF NEW.enabled AND public.circle_requests_board(NEW.organism_id,execution_at)
       AND NOT public.board_meeting_only(NEW.organism_id) THEN"""


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.care_setting_input()'::regprocedure)")
        definition = cursor.fetchone()[0]
    if definition.count(OLD) != 1:
        raise RuntimeError("CARE office authority anchor is missing or ambiguous.")
    editor.execute(ANSWER, params=None)
    editor.execute(definition.replace(OLD, NEW), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0754_public_course_begin_again")]
    operations = [migrations.RunPython(install)]
