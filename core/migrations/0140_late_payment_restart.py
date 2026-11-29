"""A fresh personal payment may cite the exact joint result defeated by a late nomination."""
from importlib import import_module

from django.db import migrations

from core.migrations._clock_conversion import swap

prior = import_module("core.migrations.0128_independent_suggestions")
view = "CREATE OR REPLACE VIEW public.c500_independent_words AS" + prior.FORWARD.split(
    "CREATE VIEW public.c500_independent_words AS", 1)[1].split("FROM origin;", 1)[0] + "FROM origin;"
late_entry = """
   UNION ALL
   SELECT a.child,a.source_child,r.thread_uuid,(words->>'pair_version')::uuid,'PAYMENT',
          a.proposer,a.request_uuid,NULL::text,false
     FROM public.core_c500alternative a JOIN public.core_cqact r ON r.act_uuid=a.origin_result
     CROSS JOIN LATERAL public.c500_payment_evidence((r.facts->>'ballot')::uuid) words
    WHERE r.thread_uuid=a.source_child AND words IS NOT NULL
"""
extended = view.replace(" ), origin AS (", late_entry + " ), origin AS (")
signature = "public.c500_alternative_check()"
before = prior.FORWARD.split("CREATE FUNCTION " + signature, 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]
check = """
 IF NEW.origin_result IS NOT NULL THEN
   IF NEW.changed_words IS NOT NULL OR NEW.declaration IS NOT NULL OR NEW.base_is_law
      OR NOT public.c500_can_restart_payment(NEW.origin_result,NEW.source_child,NEW.proposer)
      OR NOT EXISTS(SELECT FROM public.core_discthread child
        JOIN public.core_discthread source ON source.thread_uuid=NEW.source_child AND source.category_uuid=child.category_uuid
        JOIN public.core_discpostact act ON act.act_uuid=child.creation_act
        JOIN public.discp_posts opening ON opening.thread_uuid=child.thread_uuid AND opening.post_number=1
        JOIN public.core_discbody body ON body.version_uuid=opening.version_uuid
        WHERE child.thread_uuid=NEW.child AND child.topic_type='SUGGESTION' AND act.operation='START'
          AND act.execution_xid=pg_current_xact_id() AND act.actor_id=NEW.proposer AND act.actor_epoch=NEW.actor_epoch
          AND opening.version_number=1 AND body.markdown='I suggest that the Board considers this part separately.')
      OR EXISTS(SELECT FROM public.c500_independent_words WHERE child=NEW.child)
      OR EXISTS(SELECT FROM public.core_c500bundle WHERE thread_uuid=NEW.child)
      OR EXISTS(SELECT FROM public.core_cqact WHERE thread_uuid=NEW.child)
      OR EXISTS(SELECT FROM public.core_policyproposalstart WHERE thread_uuid=NEW.child)
   THEN RAISE EXCEPTION 'C500_INDEPENDENT' USING ERRCODE='23514'; END IF;
   RETURN NEW;
 END IF;
"""
after = before.replace("BEGIN\n", "BEGIN\n" + check, 1)
admission = """
CREATE FUNCTION public.c500_can_restart_payment(result_id uuid,thread_id uuid,person_id bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.core_cqact r
   JOIN public.core_discboard b ON b.board_uuid=r.board_uuid
   JOIN public.discp_threads t ON t.thread_uuid=r.thread_uuid
   JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
   JOIN public.disc_categories c ON c.category_uuid=t.category_uuid
   WHERE r.act_uuid=result_id AND r.thread_uuid=thread_id AND r.operation='SETTLE'
     AND r.facts->>'disposition'='NO_EFFECT' AND r.facts->>'settlement_row'='08'
     AND public.c500_payment_evidence((r.facts->>'ballot')::uuid)->>'intent'=thread_id::text
     AND NOT t.closed AND NOT c.retired AND NOT p.author_hidden AND NOT p.coordinator_hidden
     AND public.disc_member_state(r.organism_id,person_id,public.intevia_clock_statement())='ACTIVE'
     AND public.disc_audience(r.organism_id,b.circle_id,person_id,c.access_level,public.intevia_clock_statement())
     AND public.c500_recovery_state(r.organism_id)='OPEN'
     AND EXISTS(SELECT FROM jsonb_array_elements(public.cq_roster(r.board_uuid,thread_id,public.intevia_clock_statement())) m
                WHERE m->>'person'=person_id::text))
$$;
"""


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("ALTER TABLE public.core_c500alternative ADD COLUMN origin_result uuid REFERENCES public.core_cqact(act_uuid)")
        cursor.execute(admission)
        cursor.execute(extended)
        swap(cursor, signature, before, after)


def uninstall(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS(SELECT FROM public.core_c500alternative WHERE origin_result IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError("A separate payment still cites its recorded result.")
        swap(cursor, signature, after, before)
        cursor.execute(view)
        cursor.execute("DROP FUNCTION public.c500_can_restart_payment(uuid,uuid,bigint)")
        cursor.execute("ALTER TABLE public.core_c500alternative DROP COLUMN origin_result")


class Migration(migrations.Migration):
    dependencies = [("core", "0139_care_offer_uptake")]
    operations = [migrations.RunPython(install, uninstall)]
