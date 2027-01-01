from django.db import migrations


# Once voting is on, the Board's own vote says that an office is added to the Board. The vote adds nothing by itself:
# an Organisation Coordinator then adds the office that was voted, by the one act that adds every office.
FUNCTIONS = r"""
CREATE FUNCTION public.board_office_plan(p_lo bigint,p_board uuid,p_att jsonb,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE spec jsonb:=p_att->'spec'; code_ text:=spec->>'code'; gov bigint:=public.cq3_board(p_lo,p_cut,p_cut);
BEGIN
 IF gov IS NULL OR NOT EXISTS(SELECT FROM public.core_discboard b WHERE b.board_uuid=p_board AND b.organism_id=p_lo AND b.circle_id=gov)
 THEN RETURN jsonb_build_object('code','CQ_BODY','reason','The Board decides this by its vote.'); END IF;
 IF spec-ARRAY['organism','code','clause','version']<>'{}'::jsonb OR (p_att->>'text')::jsonb IS DISTINCT FROM spec
    OR coalesce(code_,'') !~ '^[A-Z0-9][A-Z0-9_]{0,39}$' OR code_='COORDINATOR' OR starts_with(code_,'INTEVIA_')
    OR char_length(coalesce(btrim(spec->>'clause'),'')) NOT BETWEEN 1 AND 40 OR spec->>'version' IS NULL
 THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
 IF (public.cq_settings_at(p_lo,p_cut)->>'enabled')::boolean IS NOT TRUE THEN
   RETURN jsonb_build_object('code','CQ_DISABLED','reason','Voting is off.'); END IF;
 IF NOT EXISTS(SELECT FROM public.core_organismlawbinding b WHERE b.organism_id=p_lo AND b.law_class='ARTICLE'
      AND b.scope_kind='LIVING_ORGANISM' AND b.in_force_until IS NULL AND b.version_id::text=spec->>'version') THEN
   RETURN jsonb_build_object('code','CQ_ATTACHMENT','reason','The constitution has changed. Put the office forward again.'); END IF;
 IF EXISTS(SELECT FROM public.core_organismroledefinition d WHERE d.living_organism_id=p_lo AND d.code=code_) THEN
   RETURN jsonb_build_object('code','CQ_ATTACHMENT','reason','The Board already has this office.'); END IF;
 RETURN jsonb_build_object('domain','BOARD_OFFICE','route','CQ_GOVERNANCE_CIRCLE','code',code_,'clause',spec->>'clause',
   'version',spec->>'version');
EXCEPTION WHEN invalid_text_representation THEN PERFORM public.cq_refuse('CQ_INPUT'); RETURN NULL;
END $$;

-- The Board's carried votes for an office that has not been added yet.
CREATE FUNCTION public.board_offices_voted(p_lo bigint,p_cut timestamptz)
RETURNS TABLE(act uuid,thread uuid,code text,clause text,version text,at timestamptz) LANGUAGE sql STABLE AS $$
 SELECT a.act_uuid,a.thread_uuid,p.plan->>'code',p.plan->>'clause',p.plan->>'version',a.effective_at
   FROM public.core_cqact a CROSS JOIN LATERAL (SELECT a.facts->'domain_plan' AS plan) p
  WHERE a.organism_id=p_lo AND a.operation='IMPLEMENT' AND p.plan->>'domain'='BOARD_OFFICE' AND a.recorded_at<=p_cut
    AND NOT EXISTS(SELECT FROM public.core_organismroledefinition d WHERE d.living_organism_id=p_lo AND d.code=p.plan->>'code')
$$;
"""

EDITS = {
    "cq3_plan(bigint,uuid,bigint,jsonb,timestamptz)": [
        ("'CIRCLE_REQUESTS','ELECTION'", "'CIRCLE_REQUESTS','BOARD_OFFICE','ELECTION'"),
        (" IF op='CIRCLE_REQUESTS' THEN", " IF op='BOARD_OFFICE' THEN RETURN public.board_office_plan(p_lo,p_board,p_attachment,p_cut); END IF;\n"
         " IF op='CIRCLE_REQUESTS' THEN"),
    ],
    "cq3_apply()": [
        (" IF plan->>'domain'='CIRCLE_REQUESTS' THEN", " IF plan->>'domain'='BOARD_OFFICE' THEN RETURN NULL; END IF;\n"
         " IF plan->>'domain'='CIRCLE_REQUESTS' THEN"),
    ],
    "cq3_check_committed(public.core_cqact)": [
        (" IF plan->>'domain'='CIRCLE_REQUESTS' THEN", """ IF plan->>'domain'='BOARD_OFFICE' THEN
   IF public.cq3_implement_source(a) IS DISTINCT FROM a.authority_source OR NOT EXISTS(SELECT FROM public.core_cqact r
        WHERE r.act_uuid::text=a.request->>'result' AND r.facts->'domain_plan'=plan)
   THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
   RETURN;
 END IF;
 IF plan->>'domain'='CIRCLE_REQUESTS' THEN"""),
    ],
}


def install(apps, editor):
    # A missing or ambiguous anchor stops the migration before any function is replaced.
    definitions = []
    with editor.connection.cursor() as cursor:
        for signature, replacements in EDITS.items():
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", ["public." + signature])
            definition = cursor.fetchone()[0]
            for anchor, replacement in replacements:
                count = definition.count(anchor)
                if count != 1:
                    raise RuntimeError(f"{signature} expected {anchor!r} once, found {count}.")
                definition = definition.replace(anchor, replacement)
            definitions.append(definition)
    editor.execute(FUNCTIONS, params=None)
    for definition in definitions:
        editor.execute(definition, params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0600_members_discussion")]
    operations = [migrations.RunPython(install)]
