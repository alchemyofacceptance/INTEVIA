"""Make member responses and every ballot opening identify the exact reviewed pair."""
from importlib import import_module

from django.db import migrations
from core.migrations._clock_conversion import swap

prior = import_module("core.migrations.0118_author_clarity_and_conflict")
dispatch = import_module("core.migrations.0125_typed_mandates")

PAIR = """
CREATE FUNCTION public.c500_pair_at(p_thread uuid) RETURNS uuid LANGUAGE sql STABLE AS $$
 SELECT pair FROM public.c500_pairs WHERE thread_uuid=p_thread ORDER BY ordinal DESC LIMIT 1
$$;
"""

def qualified_bodies():
    """Use the exact installed 0118 bodies; reserve the ordinary opening identity for CQ lineage."""
    for signature, _, before in prior.qualified_bodies():
        if signature == prior.BR2.PHASE:
            changes = [
                ("DECLARE v_head", "DECLARE reviewed uuid; pair_id uuid; v_head"),
                (" v_facts:=jsonb_build_object('version',", """ pair_id:=public.c500_pair_at(p_thread);
 reviewed:=coalesce(pair_id,v_first.version_uuid);
 v_facts:=jsonb_build_object('version',"""),
                (" IF p_op='INITIATE' THEN", """ IF pair_id IS NOT NULL THEN v_facts:=v_facts||jsonb_build_object('pair',pair_id); END IF;
 IF p_op='INITIATE' THEN"""),
                ("IF v_first.version_uuid::text IS DISTINCT FROM p_args->>'version' THEN PERFORM public.cq_refuse('CQ_VERSION')",
                 "IF reviewed::text IS DISTINCT FROM p_args->>'version' THEN PERFORM public.cq_refuse('CQ_VERSION')"),
                ("AND a.facts->>'version'=p_args->>'version'", "AND coalesce(a.facts->>'pair',a.facts->>'version')=p_args->>'version'"),
                ("IF p_actor<>v_first.author_id AND (","IF (pair_id IS NOT NULL OR p_actor<>v_first.author_id) AND ("),
                ("a.facts->>'version'=v_first.version_uuid::text","coalesce(a.facts->>'pair',a.facts->>'version')=reviewed::text"),
                ("CASE WHEN (m.value->>'person')::bigint=v_first.author_id","CASE WHEN pair_id IS NULL AND (m.value->>'person')::bigint=v_first.author_id"),
                ("r.facts->>'version'=v_first.version_uuid::text","coalesce(r.facts->>'pair',r.facts->>'version')=reviewed::text"),
            ]
        elif signature == prior.CHAIR.PREPARER.SIGNATURE:
            changes=[("IF p_op IN ('CONFIRM','QUESTION') AND v_first.author_id=p_person THEN",
                      "IF p_op IN ('CONFIRM','QUESTION') AND v_first.author_id=p_person AND public.c500_pair_at(p_thread) IS NULL THEN")]
        else:
            continue
        after=before
        for old,new in changes:
            if after.count(old)!=1:
                raise RuntimeError("Pair Clarity predecessor differs in "+signature)
            after=after.replace(old,new)
        yield signature,before,after


def install(apps,schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for sig,before,after in qualified_bodies():
            swap(cursor,sig,before,after)


def uninstall(apps,schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for sig,before,after in reversed(list(qualified_bodies())):
            swap(cursor,sig,after,before)


BASE = "CREATE OR REPLACE FUNCTION public.cq3_attachment_facts" + dispatch.FORWARD.split("CREATE FUNCTION public.cq3_attachment_facts")[1]
FREEZE = """     IF a.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE') AND accepted->>'kind'='BUNDLED_BALLOT' THEN
       SELECT * INTO STRICT expected FROM public.c500_mandate_source WHERE thread_uuid=a.thread_uuid;
       IF a.operation='REOPEN_VOTE' THEN
         SELECT facts->'frozen_instrument' INTO STRICT accepted FROM public.core_cqact
           WHERE thread_uuid=a.thread_uuid AND operation IN ('PROCEED','OPEN_VOTE');
       ELSE
         accepted:=expected.mandate;
         IF a.operation='OPEN_VOTE' AND NOT EXISTS(SELECT FROM public.core_cqact cause
           WHERE cause.act_uuid=(a.request->>'trigger_act')::uuid AND cause.thread_uuid=a.thread_uuid
             AND cause.facts->>'pair'=accepted->>'pair') THEN PERFORM public.cq_refuse('CQ_VERSION'); END IF;
       END IF;
       IF accepted->>'pair' IS NULL THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
       RETURN jsonb_build_object('frozen_instrument',accepted,'attachment_fingerprint',
         (SELECT facts->>'attachment_fingerprint' FROM public.core_cqact WHERE thread_uuid=a.thread_uuid AND operation='INITIATE'));
     END IF;
"""


class Migration(migrations.Migration):
    dependencies=[("core","0125_typed_mandates")]
    operations=[migrations.RunSQL(PAIR,"DROP FUNCTION public.c500_pair_at(uuid)"),
                migrations.RunPython(install,uninstall),
                migrations.RunSQL(BASE.replace("     IF a.operation='SETTLE'",FREEZE+"     IF a.operation='SETTLE'"),BASE)]
