from django.db import migrations


# An organisation's own Guiding Intentions are its Board's to decide while the Board can vote, and its Organisation
# Coordinator's otherwise (ruling APT). A Circle's own stay as they were. What is recorded already is not touched.
DIRECT = r"""
-- The office that may act by itself here now, or NULL. "The Board can vote" is one answer, circle_requests_board.
CREATE FUNCTION public.gi_direct(p_lo bigint,p_circle bigint,p_person bigint,p_operation text,p_route text,p_cut timestamptz,p_known timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE src jsonb:=public.gi_source(p_lo,p_circle,p_person,p_operation,p_route,p_cut,p_known); office uuid;
BEGIN
 IF p_circle IS NOT NULL THEN
   RETURN CASE WHEN public.cq_settings_at(p_lo,p_cut)->>'enabled'='true' THEN NULL ELSE src END;
 END IF;
 IF p_route IS DISTINCT FROM 'COORDINATOR_ROUTE' OR public.circle_requests_board(p_lo,p_cut) THEN RETURN NULL; END IF;
 -- After a Board has stood down with voting on, main's rule for laws sends the Coordinator to the members. An intention is the Coordinator's.
 IF src IS NULL AND p_operation IN ('CREATE','REVISE','RETIRE') AND public.c108_reverted(p_lo,p_cut,p_known)
    AND public.disc_member_state(p_lo,p_person,p_cut)='ACTIVE' THEN
   office:=public.circle_lo_office(p_lo,p_person,p_cut,p_known);
   IF office IS NOT NULL THEN
     src:=jsonb_build_object('kind','OFFICE','reference',office,'route',p_route,
       'organism',(SELECT organism_id FROM public.core_livingorganism WHERE id=p_lo)); END IF;
 END IF;
 RETURN src;
END $$;
"""

EDITS = {
    "cq3_gi_plan(public.core_livingorganism,uuid,bigint,jsonb,timestamptz)": [
        (" IF board.circle_id IS DISTINCT FROM owner_circle.id THEN\n", """ IF owner_circle.id IS NULL THEN
   IF public.circle_requests_board(p_lo.id,p_cut) IS NOT TRUE THEN
     RETURN jsonb_build_object('reason','The Organisation Coordinator decides this at present.','code','CQ_BODY'); END IF;
   IF board.circle_id IS DISTINCT FROM public.cq3_board(p_lo.id,p_cut,p_cut) THEN
     RETURN jsonb_build_object('reason','The Board decides this by its vote.','code','CQ_BODY'); END IF;
 ELSIF board.circle_id IS DISTINCT FROM owner_circle.id THEN
"""),
        ("public.gi_laws_ok(p_lo.organism_id,board.circle_id,", "public.gi_laws_ok(p_lo.organism_id,owner_circle.id,"),
        ("CASE WHEN board.circle_id IS NULL THEN 'CQ_MEMBERSHIP' ELSE 'CQ_CIRCLE' END",
         "CASE WHEN owner_circle.id IS NULL THEN 'CQ_GOVERNANCE_CIRCLE' ELSE 'CQ_CIRCLE' END"),
    ],
    "cq3_gi_source(bigint,bigint,bigint,text,jsonb,timestamptz,timestamptz)": [
        ("route IN ('CQ_MEMBERSHIP','CQ_CIRCLE')", "route IN ('CQ_GOVERNANCE_CIRCLE','CQ_CIRCLE')"),
        ("board_circle IS DISTINCT FROM p_circle\n", """(route='CQ_CIRCLE')<>(p_circle IS NOT NULL)
      OR board_circle IS NULL OR board_circle IS DISTINCT FROM coalesce(p_circle,public.cq3_board(p_lo,p_cut,p_known))
"""),
        (""" src:=public.gi_source(p_lo,p_circle,p_person,p_operation,route,p_cut,p_known);
 IF src IS NOT NULL AND public.cq_settings_at(p_lo,p_cut)->>'enabled'='true' THEN
   IF p_circle IS NULL THEN RAISE EXCEPTION 'GI_CQ_LO' USING ERRCODE='23514'; END IF;
   RAISE""", """ src:=public.gi_direct(p_lo,p_circle,p_person,p_operation,route,p_cut,p_known);
 IF src IS NULL AND public.gi_source(p_lo,p_circle,p_person,p_operation,route,p_cut,p_known) IS NOT NULL THEN
   IF p_circle IS NULL AND public.circle_requests_board(p_lo,p_cut) THEN RAISE EXCEPTION 'GI_CQ_LO' USING ERRCODE='23514'; END IF;
   IF p_circle IS NULL THEN RETURN NULL; END IF;
   RAISE"""),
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
    editor.execute(DIRECT, params=None)
    for definition in definitions:
        editor.execute(definition, params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0460_a_seat_that_has_ended")]
    operations = [migrations.RunPython(install)]
