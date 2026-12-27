"""One nomination may cite an office proposal, directly or through the nominee's consent.

The election writer already serialises the organisation. Check the resulting facts, including
older rows, without rewriting previous elections or removing any existing guard. Forward only.
"""
from django.db import migrations, models


ONE_NOMINATION = """
CREATE FUNCTION public.elect_proposal_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS (SELECT FROM public.core_cqact old_act
            WHERE old_act.organism_id=NEW.organism_id
              AND old_act.operation IN ('ELECT_NOMINATE','ELECT_CONSENT')
              AND old_act.facts->>'assignment'=NEW.facts->>'assignment'
              AND old_act.act_uuid<>NEW.act_uuid) THEN
    PERFORM public.cq_refuse('ELECT_CANDIDATE');
 END IF;
 RETURN NULL;
END $$;
CREATE TRIGGER elect_proposal_once AFTER INSERT ON public.core_cqact
 FOR EACH ROW WHEN (NEW.operation IN ('ELECT_NOMINATE','ELECT_CONSENT')
                   AND NEW.facts->>'assignment' IS NOT NULL)
 EXECUTE FUNCTION public.elect_proposal_once();
"""


# Save the previous answer and its own attribution in the very update that supersedes it.
# No backfill can recover an answer that was already gone before this migration.
KEEP_ANSWER = """
CREATE FUNCTION public.keep_clause_answer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.whose<>'' AND (OLD.whose, OLD.whose_by_id, OLD.whose_at)
    IS DISTINCT FROM (NEW.whose, NEW.whose_by_id, NEW.whose_at) THEN
    INSERT INTO public.core_earlierclauseanswer(fact_id,answer,value,speaker_id,said_at,unnamed)
    VALUES(OLD.fact_id,'whose',OLD.whose,OLD.whose_by_id,OLD.whose_at,OLD.whose_unnamed);
 END IF;
 IF OLD.rounding<>'' AND (OLD.rounding, OLD.rounding_by_id, OLD.rounding_at)
    IS DISTINCT FROM (NEW.rounding, NEW.rounding_by_id, NEW.rounding_at) THEN
    INSERT INTO public.core_earlierclauseanswer(fact_id,answer,value,speaker_id,said_at,unnamed)
    VALUES(OLD.fact_id,'rounding',OLD.rounding,OLD.rounding_by_id,OLD.rounding_at,OLD.rounding_unnamed);
 END IF;
 RETURN NULL;
END $$;
CREATE TRIGGER keep_clause_answer AFTER UPDATE ON public.core_votingrulechoice
 FOR EACH ROW EXECUTE FUNCTION public.keep_clause_answer();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0301_a_private_page_with_the_decision")]
    operations = [
        migrations.RunSQL(ONE_NOMINATION),
        migrations.CreateModel(
            name="EarlierClauseAnswer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("answer", models.CharField(max_length=8)),
                ("value", models.CharField(max_length=8)),
                ("said_at", models.DateTimeField()),
                ("unnamed", models.BooleanField()),
                ("fact", models.ForeignKey(on_delete=models.PROTECT, related_name="+", to="core.constitutionfact")),
                ("speaker", models.ForeignKey(on_delete=models.PROTECT, related_name="+", to="core.identity")),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(KEEP_ANSWER),
    ]
