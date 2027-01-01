from django.db import migrations


SQL = """
-- The standing order governs later editions even while someone else leads a meeting.
-- Keep the meeting rule on the seal. The first edition inherits that exact act.
ALTER TABLE public.core_sealedversion
 ADD COLUMN writer_capacity text,
 ADD COLUMN writer_office uuid;

CREATE FUNCTION public.standing_seal_office(lo bigint, board bigint, actor bigint, cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public AS $$
DECLARE lead jsonb;
BEGIN
 IF NOT public.sealed_reader(lo,board,actor,cut) THEN RETURN NULL; END IF;
    WITH holders AS (
      SELECT m.identity_id AS person,d.code AS capacity,a.assignment_uuid AS office,
             array_position(ARRAY['CHAIR','VICE_CHAIR','SECRETARY','TREASURER'],d.code::text) AS priority
      FROM public.core_contextualroleassignment a
      JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id
      JOIN public.core_organismmembership m ON m.id=a.membership_id AND m.living_organism_id=lo
      WHERE d.living_organism_id=lo AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM'
        AND d.code IN ('CHAIR','VICE_CHAIR','SECRETARY','TREASURER')
        AND public.elect_office_effective(a.id,cut,cut)
    )
    SELECT CASE WHEN count(*)=1 THEN (jsonb_agg(h)->0) END INTO lead
    FROM holders h WHERE priority=(SELECT min(priority) FROM holders);
 IF (lead->>'person')::bigint=actor THEN RETURN lead; END IF;
 RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION public.sealing_office(lo bigint, board bigint, actor bigint, meeting bigint, cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public AS $$
DECLARE lead jsonb;
BEGIN
 IF NOT public.sealed_reader(lo,board,actor,cut) THEN RETURN NULL; END IF;
 -- Do not let omitting the meeting select a second leader while it is open.
 IF EXISTS (SELECT FROM public.core_boardmeeting m WHERE m.board_id=board
            AND m.id IS DISTINCT FROM meeting AND public.meeting_phase(m.id,cut)='OPEN') THEN RETURN NULL; END IF;
 IF meeting IS NOT NULL THEN
    IF NOT EXISTS (SELECT FROM public.core_boardmeeting m WHERE m.id=meeting AND m.board_id=board
                   AND public.meeting_phase(m.id,cut)='OPEN') THEN RETURN NULL; END IF;
    lead:=public.meeting_leads(meeting,cut);
 ELSE
    RETURN public.standing_seal_office(lo,board,actor,cut);
 END IF;
 IF (lead->>'person')::bigint=actor THEN RETURN lead; END IF;
 RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION public.keep_sealed_version() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
DECLARE lead jsonb; s public.core_boardseal; last_row public.core_sealedversion; ok boolean:=false;
BEGIN
 IF TG_OP<>'INSERT' OR current_setting('transaction_isolation')<>'read committed' THEN
    RAISE EXCEPTION 'Keep the sealed history' USING ERRCODE='23514';
 END IF;
 SELECT * INTO STRICT s FROM public.core_boardseal WHERE seal_uuid=NEW.seal_uuid;
 IF public.seal_scope(s.board_id,NEW.actor_id) IS NOT TRUE THEN
    RAISE EXCEPTION 'Version unavailable' USING ERRCODE='23514';
 END IF;
 PERFORM public.s015_lock_organisms(ARRAY[(SELECT organism_id FROM public.core_livingorganism WHERE id=s.organism_id)]);
 NEW.recorded_at:=public.intevia_clock_instant();
 IF NOT public.sealed_reader(s.organism_id,s.board_id,NEW.actor_id,NEW.recorded_at)
    OR NEW.ordinal<>(SELECT coalesce(max(ordinal),0)+1 FROM public.core_sealedversion WHERE seal_uuid=s.seal_uuid) THEN
    RAISE EXCEPTION 'Version unavailable' USING ERRCODE='23514';
 END IF;
 SELECT * INTO last_row FROM public.core_sealedversion WHERE seal_uuid=s.seal_uuid AND item_uuid=NEW.item_uuid
 ORDER BY ordinal DESC LIMIT 1;
 IF NEW.previous IS DISTINCT FROM last_row.version_uuid THEN
    RAISE EXCEPTION 'Version unavailable' USING ERRCODE='23514';
 END IF;
 NEW.writer_capacity:=NULL;
 NEW.writer_office:=NULL;
 IF NEW.ordinal=1 THEN
    IF s.kind='DOCUMENT' THEN
        NEW.writer_capacity:=s.capacity;
        NEW.writer_office:=s.office;
    END IF;
    ok:=NEW.item_uuid=s.seal_uuid AND NEW.actor_id=s.actor_id;
 ELSIF s.kind='DISCUSSION' THEN
    IF NEW.previous IS NULL THEN
        ok:=NEW.item_uuid=NEW.version_uuid AND NEW.item_uuid<>s.seal_uuid;
    ELSE
        ok:=NEW.actor_id=last_row.actor_id;
    END IF;
 ELSE
    lead:=public.standing_seal_office(s.organism_id,s.board_id,NEW.actor_id,NEW.recorded_at);
    NEW.writer_capacity:=lead->>'capacity';
    NEW.writer_office:=(lead->>'office')::uuid;
    ok:=NEW.item_uuid=s.seal_uuid AND NEW.previous IS NOT NULL
        AND NEW.writer_capacity IS NOT NULL AND NEW.writer_office IS NOT NULL;
 END IF;
 IF ok IS NOT TRUE THEN RAISE EXCEPTION 'Version unavailable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [('core', '0403_sealed_versions')]
    operations = [migrations.RunSQL(SQL)]
