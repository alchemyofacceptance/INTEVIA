from django.db import migrations

# An Organisation Coordinator records a seat that has ended already: why, and since which day (ruling APJ).
# The place ends at the moment of recording, as before, so no vote is counted again. The day that was said is kept beside it.
# Each pair is a place in the function as it stands, and what takes it. A place that is not there exactly once stops the migration.
EDITS = (
    (" IN ('notice','term','decision') THEN split_part(said_,':',1) END);",
     " IN ('notice','term','decision','resigned','died','clause') THEN split_part(said_,':',1) END);"),
    (" IF why_ IN ('term','decision') THEN", " IF why_ IN ('term','decision','resigned','died','clause') THEN"),
    ("   IF day_<today_ THEN PERFORM public.cq_refuse('ELECT_RESIGN_DATE'); END IF;",
     "   IF why_ IN ('notice','decision') AND day_<today_ OR why_ NOT IN ('notice','decision')\n"
     "      AND (day_>today_ OR day_<(target.effective_at AT TIME ZONE 'UTC')::date) THEN PERFORM public.cq_refuse('ELECT_RESIGN_DATE'); END IF;"),
    ("   IF why_='term' AND NOT coalesce((SELECT t.ends_on<=today_ FROM", "   IF why_='term' AND (SELECT t.no_term OR t.ends_on>day_ FROM"),
    ("ORDER BY t.recorded_at DESC,t.id DESC LIMIT 1),false) THEN", "ORDER BY t.recorded_at DESC,t.id DESC LIMIT 1) THEN"),
    ("   due_:=(CASE WHEN day_=today_ THEN p_cut", "   due_:=(CASE WHEN day_<=today_ THEN p_cut"),
    ("'effect',(CASE WHEN due_ IS NULL THEN 'AWAITING_BASIS' ELSE 'DATED' END));",
     "'effect',(CASE WHEN due_ IS NULL THEN 'AWAITING_BASIS' ELSE 'DATED' END))\n"
     "    ||(CASE WHEN why_ IN ('term','resigned','died','clause') THEN jsonb_build_object('since',day_) ELSE '{}'::jsonb END);"),
)


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.elect_resignation_facts(public.core_cqact,timestamptz)'::regprocedure)")
        body, = cursor.fetchone()
        for place, (before, after) in enumerate(EDITS, 1):
            if body.count(before) != 1:
                raise RuntimeError(f"A_SEAT_THAT_HAS_ENDED {place}")
            body = body.replace(before, after)
        cursor.execute(body, params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0453_require_every_casting_answer")]
    operations = [migrations.RunPython(install)]
