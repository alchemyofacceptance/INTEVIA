"""Extend the checked-line vocabulary. Every old value remains valid. Forward only."""
from django.db import migrations, models


def require_answer(apps, schema_editor):
    # Enforce both live presses, including callers that bypass the forms entirely.
    # Keep the installed function's identity and grants. No backfill of existing Boards.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.cq4_checked(bigint,uuid,jsonb,timestamptz)'::regprocedure)")
        definition, = cursor.fetchone()
        anchor = " RETURN checked;"
        if definition.count(anchor) != 1:
            raise RuntimeError("502: voting settings check differs")
        guard = """
 IF p_key IS NOT NULL AND checked#>>'{settings,enabled}'='true'
    AND checked#>>'{previous,enabled}' IS DISTINCT FROM 'true'
    AND EXISTS (SELECT FROM public.core_circle WHERE parent_organism_id=p_lo AND kind='GOVERNANCE')
    AND NOT EXISTS (SELECT FROM public.core_votingrulecheck WHERE living_organism_id=p_lo
      AND body='BOARD' AND line='outside' AND rule->>'answer' IN ('YES','SILENT','NO'))
 THEN PERFORM public.cq_refuse('CQ_OUTSIDE_ANSWER'); END IF;
"""
        cursor.execute(definition.replace(anchor, guard + anchor), params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0345_privacy_appointment_consent")]
    operations = [migrations.SeparateDatabaseAndState(
        database_operations=[migrations.RunSQL("""
            ALTER TABLE public.core_votingrulecheck DROP CONSTRAINT voting_rule_check_line;
            ALTER TABLE public.core_votingrulecheck ADD CONSTRAINT voting_rule_check_line
            CHECK (line IN ('take_part','carried') OR (body='BOARD' AND line='outside')) NOT VALID;
        """)],
        state_operations=[
            migrations.RemoveConstraint(model_name="votingrulecheck", name="voting_rule_check_line"),
            migrations.AddConstraint(model_name="votingrulecheck", constraint=models.CheckConstraint(
                condition=models.Q(line__in=["take_part", "carried"]) | models.Q(body="BOARD", line="outside"),
                name="voting_rule_check_line")),
        ],
    ), migrations.RunPython(require_answer)]
