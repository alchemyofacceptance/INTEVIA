from django.db import migrations


# 0452 checks the content of each answer. Also check coverage, keeping the
# order and multiplicity of questions even for two rules in one clause.
BEFORE = " AND NOT (a.rule ? 'casting_block')"
AFTER = BEFORE + r"""
        AND coalesce(jsonb_typeof(a.rule->'casting_review'),'array')='array'
        AND coalesce(jsonb_typeof(a.rule->'casting'),'array')='array'
        AND (WITH review AS (
               SELECT item, n FROM jsonb_array_elements(
                 CASE WHEN jsonb_typeof(a.rule->'casting_review')='array'
                      THEN a.rule->'casting_review' ELSE '[]'::jsonb END) WITH ORDINALITY r(item,n)
             ), answers AS (
               SELECT item, n FROM jsonb_array_elements(
                 CASE WHEN jsonb_typeof(a.rule->'casting')='array'
                      THEN a.rule->'casting' ELSE '[]'::jsonb END) WITH ORDINALITY s(item,n)
             )
             SELECT NOT EXISTS (SELECT FROM review WHERE (item->>1 IN ('CLEAR','ASK')) IS NOT TRUE)
               AND coalesce((SELECT jsonb_agg(item->0 ORDER BY n) FROM review),'[]'::jsonb)
                   =coalesce(a.rule#>'{sources,casting}','[]'::jsonb)
               AND ARRAY(SELECT jsonb_build_array(item->0,item->2) FROM review WHERE item->>1='ASK' ORDER BY n)
                   =ARRAY(SELECT jsonb_build_array(item->'source',item->'words') FROM answers ORDER BY n)
               AND NOT EXISTS (SELECT FROM public.core_constitutionclause c
                   WHERE c.reading_id=copy.id AND c.left_out_note=''
                     AND c.words ~* '\m(casting\)?|deciding|second)\s+vote\M'
                     AND NOT EXISTS (SELECT FROM review WHERE item->0=to_jsonb(c.id))))"""


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.cq4_checked(bigint,uuid,jsonb,timestamptz)'::regprocedure)")
        sql, = cursor.fetchone()
        if sql.count(BEFORE) != 1 or "CQ_ESSENTIALS" not in sql:
            raise RuntimeError("Expected the casting vote check")
        cursor.execute(sql.replace(BEFORE, AFTER), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0452_the_switch_follows_where_the_casting_vote_holds")]
    operations = [migrations.RunPython(install)]
