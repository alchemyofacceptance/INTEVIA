from django.db import migrations, models


GUARD = """
 IF p_key IS NOT NULL AND checked#>>'{settings,enabled}'='true'
    AND checked#>>'{previous,enabled}' IS DISTINCT FROM 'true'
    AND EXISTS (SELECT FROM public.core_circle WHERE parent_organism_id=p_lo AND kind='GOVERNANCE')
    AND EXISTS (
      SELECT FROM (SELECT id FROM public.core_constitutionimport
          WHERE living_organism_id=p_lo AND approved_at IS NOT NULL ORDER BY approved_at DESC,id DESC LIMIT 1) copy
      LEFT JOIN LATERAL (SELECT rule FROM public.core_votingrulecheck
          WHERE living_organism_id=p_lo AND body='BOARD' AND line='essentials' ORDER BY id DESC LIMIT 1) a ON true
      WHERE (a.rule->'copy'=to_jsonb(copy.id)
        AND a.rule->>'members' IN ('YES','NO')
        AND a.rule->>'participates' IN ('YES','NO','SILENT')
        AND (a.rule->>'abstain'='NO' OR (a.rule->>'abstain'='YES' AND a.rule->>'participates'='YES'))
        AND (checked#>>'{settings,abstention}')::boolean=(a.rule->>'abstain'='YES')
        AND NOT EXISTS (
          SELECT FROM (VALUES ('BOARD','take_part'),('BOARD','carried'),
                              ('MEMBERS','take_part'),('MEMBERS','carried')) need(body,line)
          LEFT JOIN LATERAL (SELECT * FROM public.core_votingrulecheck
              WHERE living_organism_id=p_lo AND body=need.body AND line=need.line ORDER BY id DESC LIMIT 1) v ON true
          LEFT JOIN public.core_constitutionclause c ON c.id=v.clause_id
          WHERE (need.body='BOARD' OR a.rule->>'members'='YES')
            AND (v.id IS NULL OR v.rule ? 'something_else'
                 OR (need.line='take_part' AND NOT v.rule ? 'quorum_form')
                 OR (need.line='carried' AND NOT v.rule ?& ARRAY['threshold','threshold_base'])
                 OR (v.clause_id IS NOT NULL AND (c.reading_id<>copy.id OR c.left_out_note<>''
                      OR btrim(c.words,E' \\t\\n\\r')<>v.clause_words))))
      ) IS NOT TRUE)
 THEN PERFORM public.cq_refuse('CQ_ESSENTIALS'); END IF;
"""


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.cq4_checked(bigint,uuid,jsonb,timestamptz)'::regprocedure)")
        sql, = cursor.fetchone()
        anchor = " RETURN checked;"
        if sql.count(anchor) != 1 or "CQ_OUTSIDE_ANSWER" not in sql:
            raise RuntimeError("Unexpected voting switch function")
        cursor.execute(sql.replace(anchor, GUARD + anchor), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0420_confirm_the_imported_constitution")]
    operations = [
        migrations.RemoveConstraint(model_name="votingrulecheck", name="voting_rule_check_line"),
        migrations.AddConstraint(model_name="votingrulecheck", constraint=models.CheckConstraint(
            condition=models.Q(line__in=["take_part", "carried"]) |
                      models.Q(body="BOARD", line__in=["outside", "essentials"]), name="voting_rule_check_line")),
        migrations.RunPython(install),
    ]
