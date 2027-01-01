from django.db import migrations


# Where the Board can vote, it decides by its vote whether CARE helps. The Organisation Coordinator can still turn CARE off
# at once, and where no Board can vote decides both ways as before. "The Board can vote" is one answer, circle_requests_board.
COLUMN = r"""
ALTER TABLE public.core_careassistancesettingact ALTER COLUMN office_uuid DROP NOT NULL,
 ADD CONSTRAINT care_setting_office_or_vote CHECK (CASE authority_source->>'kind' WHEN 'OFFICE' THEN office_uuid IS NOT NULL ELSE office_uuid IS NULL END);
"""

FUNCTIONS = r"""
CREATE FUNCTION public.care_setting_plan(p_lo bigint,p_board uuid,p_att jsonb,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE spec jsonb:=p_att->'spec'; gov bigint:=public.cq3_board(p_lo,p_cut,p_cut); was public.core_careassistancesettingact;
BEGIN
 IF gov IS NULL OR NOT EXISTS(SELECT FROM public.core_discboard b WHERE b.board_uuid=p_board AND b.organism_id=p_lo AND b.circle_id=gov)
 THEN RETURN jsonb_build_object('code','CQ_BODY','reason','The Board decides this by its vote.'); END IF;
 IF NOT(spec ?& ARRAY['organism','predecessor','choice']) OR spec-ARRAY['organism','predecessor','choice']<>'{}'::jsonb
    OR (p_att->>'text')::jsonb IS DISTINCT FROM spec OR coalesce(spec->>'choice','') NOT IN ('ON','OFF')
    OR jsonb_typeof(spec->'predecessor') NOT IN ('string','null') THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
 IF public.circle_requests_board(p_lo,p_cut) IS NOT TRUE THEN
   RETURN jsonb_build_object('code','CQ_BODY','reason','The Organisation Coordinator decides this at present.'); END IF;
 SELECT * INTO was FROM public.core_careassistancesettingact a WHERE a.organism_id=p_lo ORDER BY a.version DESC LIMIT 1;
 IF spec->>'predecessor' IS DISTINCT FROM was.act_uuid::text THEN
   RETURN jsonb_build_object('code','CQ_REQUESTS_STALE','reason','This setting has changed. Check the current setting and try again.'); END IF;
 IF (spec->>'choice'='ON')=coalesce(was.enabled,true) THEN
   RETURN jsonb_build_object('code','CQ_REQUESTS_UNCHANGED','reason','This setting is already in force.'); END IF;
 RETURN jsonb_build_object('domain','CARE_ASSISTANCE','route','CQ_GOVERNANCE_CIRCLE','choice',spec->>'choice','predecessor',was.act_uuid);
EXCEPTION WHEN invalid_text_representation THEN PERFORM public.cq_refuse('CQ_INPUT'); RETURN NULL;
END $$;

-- The setting's own entry has its own name, made from the vote's, so that one vote can write one entry.
CREATE FUNCTION public.care_setting_vote_name(p_act uuid) RETURNS uuid LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT md5('care-setting-vote:'||p_act::text)::uuid
$$;

-- The carried vote of this very transaction that made this entry, or nothing.
CREATE FUNCTION public.care_setting_vote(p_entry public.core_careassistancesettingact) RETURNS public.core_cqact LANGUAGE sql STABLE AS $$
 SELECT a.* FROM public.core_cqact a WHERE a.organism_id=p_entry.organism_id AND a.operation='IMPLEMENT'
  AND a.execution_xid=pg_current_xact_id() AND public.care_setting_vote_name(a.act_uuid)=p_entry.act_uuid
  AND public.cq3_implement_source(a)=a.authority_source AND a.facts->'domain_plan'->>'domain'='CARE_ASSISTANCE'
  AND (a.facts->'domain_plan'->>'choice'='ON')=p_entry.enabled
  AND a.facts->'domain_plan'->>'predecessor' IS NOT DISTINCT FROM p_entry.predecessor::text
  AND (a.actor_id,a.actor_epoch,a.effective_at)=(p_entry.actor_id,p_entry.actor_epoch,p_entry.received_at)
$$;

CREATE FUNCTION public.care_setting_apply(a public.core_cqact) RETURNS void LANGUAGE plpgsql AS $$
DECLARE choice public.core_careassistancesettingact; org public.core_livingorganism; head public.core_livingorganismevent;
BEGIN
 INSERT INTO public.core_careassistancesettingact(act_uuid,organism_id,predecessor,enabled,actor_id,actor_epoch,received_at)
 VALUES(public.care_setting_vote_name(a.act_uuid),a.organism_id,(a.facts->'domain_plan'->>'predecessor')::uuid,
   a.facts->'domain_plan'->>'choice'='ON',a.actor_id,a.actor_epoch,a.effective_at) RETURNING * INTO STRICT choice;
 SELECT * INTO STRICT org FROM public.core_livingorganism WHERE id=choice.organism_id;
 SELECT * INTO STRICT head FROM public.core_livingorganismevent WHERE id=org.head_event_id;
 PERFORM public.s015_append_event('core_livingorganism',org.id,'SET_CARE_ASSISTANCE',
   public.s015_fold_effective_state('core_livingorganism',org.id,choice.effective_at,choice.recorded_at),
   choice.effective_at,choice.occurred_at,choice.received_at,choice.actor_id,org.founding_authority_basis_id,
   public.care_setting_decision(choice.authority_source,choice.fingerprint),'care-setting-act:'||choice.act_uuid,
   'care-setting:'||choice.act_uuid,choice.fingerprint,'{}'::jsonb,NULL,choice.act_uuid,head.id,head.sequence::integer,
   NULL,NULL,'care-setting:'||choice.act_uuid);
END $$;
"""

EDITS = {
    "care_setting_input()": [
        ("    source_at_receipt := public.disc_office(", """    source_at_execution := (public.care_setting_vote(NEW)).authority_source;
    IF source_at_execution IS NULL THEN
    source_at_receipt := public.disc_office("""),
        ("""            IS DISTINCT FROM source_at_execution THEN
        RAISE EXCEPTION 'CARE_SETTING_AUTHORITY' USING ERRCODE='23514';
    END IF;
""", """            IS DISTINCT FROM source_at_execution THEN
        RAISE EXCEPTION 'CARE_SETTING_AUTHORITY' USING ERRCODE='23514';
    END IF;
    -- While the Board can vote, an office turns CARE off and never on.
    IF NEW.enabled AND public.circle_requests_board(NEW.organism_id,execution_at) THEN
        RAISE EXCEPTION 'CARE_SETTING_VOTE' USING ERRCODE='23514';
    END IF;
    END IF;
"""),
        ("    NEW.office_uuid := (source_at_execution->>'reference')::uuid;",
         "    NEW.office_uuid := CASE WHEN source_at_execution->>'kind'='OFFICE' THEN (source_at_execution->>'reference')::uuid END;"),
    ],
    "cq3_plan(bigint,uuid,bigint,jsonb,timestamptz)": [
        ("'BOARD_OFFICE','ELECTION'", "'BOARD_OFFICE','CARE_ASSISTANCE','ELECTION'"),
        (" IF op='BOARD_OFFICE' THEN", " IF op='CARE_ASSISTANCE' THEN RETURN public.care_setting_plan(p_lo,p_board,p_attachment,p_cut); END IF;\n"
         " IF op='BOARD_OFFICE' THEN"),
    ],
    "cq3_apply()": [
        (" IF plan->>'domain'='BOARD_OFFICE' THEN", " IF plan->>'domain'='CARE_ASSISTANCE' THEN PERFORM public.care_setting_apply(NEW); RETURN NULL; END IF;\n"
         " IF plan->>'domain'='BOARD_OFFICE' THEN"),
    ],
    "cq3_check_committed(public.core_cqact)": [
        (" IF plan->>'domain'='BOARD_OFFICE' THEN", """ IF plan->>'domain'='CARE_ASSISTANCE' THEN
   IF NOT EXISTS(SELECT FROM public.core_careassistancesettingact s WHERE s.act_uuid=public.care_setting_vote_name(a.act_uuid)
        AND s.authority_source=a.authority_source AND (public.care_setting_vote(s)).act_uuid IS NOT NULL)
   THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
   RETURN;
 END IF;
 IF plan->>'domain'='BOARD_OFFICE' THEN"""),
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
    editor.execute(COLUMN, params=None)
    editor.execute(FUNCTIONS, params=None)
    for definition in definitions:
        editor.execute(definition, params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0620_an_office_by_the_boards_vote")]
    operations = [migrations.RunPython(install)]
