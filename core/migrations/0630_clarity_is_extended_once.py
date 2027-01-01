from django.db import migrations

# A Board's Coordinator extends Clarity on a Suggestion once (capture AQZ). A second extension is refused. A Suggestion that
# a meeting sent back begins its Clarity again, and what was extended before that does not count.
SIGNATURE = "public.cq_phase_facts(bigint,uuid,uuid,text,jsonb,bigint,timestamptz)"
ANCHOR = " IF p_op='EXTEND' THEN\n"
ONCE = ANCHOR + """    IF EXISTS(SELECT FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id WHERE b.board_uuid=p_board AND c.kind='GOVERNANCE')
       AND EXISTS(SELECT FROM public.core_cqact ext WHERE ext.thread_uuid=p_thread AND ext.operation='EXTEND'
         AND NOT EXISTS(SELECT FROM public.meeting_returns back WHERE back.thread_uuid=ext.thread_uuid AND back.ordinal>=ext.ordinal))
    THEN PERFORM public.cq_refuse('CQ_EXTENDED_ONCE'); END IF;
"""


def install(apps, editor):
    # A missing or ambiguous place stops the migration before the function is replaced.
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [SIGNATURE])
        definition = cursor.fetchone()[0]
    if definition.count(ANCHOR) != 1:
        raise RuntimeError(f"{SIGNATURE} expected {ANCHOR!r} once, found {definition.count(ANCHOR)}.")
    editor.execute(definition.replace(ANCHOR, ONCE), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0621_the_board_decides_care")]
    operations = [migrations.RunPython(install)]
