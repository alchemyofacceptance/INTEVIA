from django.db import migrations


SQL = """
CREATE TABLE public.core_boardseal (
    seal_uuid uuid PRIMARY KEY,
    request_uuid uuid NOT NULL UNIQUE,
    organism_id bigint NOT NULL REFERENCES public.core_livingorganism,
    board_id bigint NOT NULL REFERENCES public.core_circle,
    kind text NOT NULL CHECK (kind IN ('DISCUSSION','DOCUMENT')),
    number bigint NOT NULL CHECK (number>0),
    actor_id bigint NOT NULL REFERENCES public.core_identity,
    meeting_id bigint REFERENCES public.core_boardmeeting,
    capacity text NOT NULL,
    office uuid,
    nomination_id bigint REFERENCES public.core_meetingnomination,
    CHECK ((office IS NOT NULL AND nomination_id IS NULL) OR
           (meeting_id IS NOT NULL AND capacity='CHOSEN' AND nomination_id IS NOT NULL AND office IS NULL)),
    warning integer NOT NULL CHECK (warning=1),
    sealed_at timestamptz NOT NULL,
    UNIQUE(board_id,kind,number)
);

-- A trustee reads until their seat ends (AOS3). A term that is over does not end a seat: they still
-- vote and can hold an office until the term is renewed or the seat is ended.
CREATE FUNCTION public.sealed_reader(lo bigint, board bigint, person bigint, cut timestamptz)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS (
    SELECT FROM public.core_circle c
    JOIN public.core_circleparticipation p ON p.circle_id=c.id AND p.seat_id IS NOT NULL
    JOIN public.core_organismmembership m ON m.id=p.membership_id
    WHERE c.id=board AND c.kind='GOVERNANCE' AND c.parent_organism_id=lo
      AND public.s015_fold_effective_state('core_circle',c.id,cut,cut)='ACTIVE'
      AND m.living_organism_id=lo AND m.identity_id=person
      AND public.board_can_act(lo,board,person,cut)
      AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=person)
      AND greatest(p.effective_at,p.received_at,p.recorded_at)<=cut
      AND NOT EXISTS (SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=p.id
                      AND greatest(e.effective_at,e.received_at,e.recorded_at)<=cut)
 )
$$;

-- Use the meeting's own constitutional answer. Outside, choose the first occupied
-- office before checking its holder. Ambiguity or ineligibility is not a vacancy.
CREATE FUNCTION public.sealing_office(lo bigint, board bigint, actor bigint, meeting bigint, cut timestamptz)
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
 END IF;
 IF (lead->>'person')::bigint=actor THEN RETURN lead; END IF;
 RETURN NULL;
END $$;

CREATE FUNCTION public.seal_scope(board bigint, actor bigint) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT current_setting('intevia.sealed_board',true) =
        pg_current_xact_id_if_assigned()::text || ':' || board::text || ':' || actor::text
$$;

CREATE FUNCTION public.keep_board_seal() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
DECLARE lead jsonb;
BEGIN
 IF TG_OP<>'INSERT' THEN
    RAISE EXCEPTION 'The seal stands' USING ERRCODE='23514';
 END IF;
 IF public.seal_scope(NEW.board_id,NEW.actor_id) IS NOT TRUE OR current_setting('transaction_isolation')<>'read committed' THEN
    RAISE EXCEPTION 'Seal unavailable' USING ERRCODE='23514';
 END IF;
 PERFORM public.s015_lock_organisms(ARRAY[(SELECT organism_id FROM public.core_livingorganism WHERE id=NEW.organism_id)]);
 NEW.sealed_at:=public.intevia_clock_instant();
 lead:=public.sealing_office(NEW.organism_id,NEW.board_id,NEW.actor_id,NEW.meeting_id,NEW.sealed_at);
 NEW.office:=(lead->>'office')::uuid;
 NEW.capacity:=lead->>'capacity';
 NEW.nomination_id:=(lead->>'choice')::bigint;
 IF lead IS NULL OR NEW.number<>(SELECT coalesce(max(number),0)+1 FROM public.core_boardseal
                                      WHERE board_id=NEW.board_id AND kind=NEW.kind) THEN
    RAISE EXCEPTION 'Seal unavailable' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER keep_seal BEFORE INSERT OR UPDATE OR DELETE ON public.core_boardseal
 FOR EACH ROW EXECUTE FUNCTION public.keep_board_seal();
CREATE TRIGGER keep_seals BEFORE TRUNCATE ON public.core_boardseal
 FOR EACH STATEMENT EXECUTE FUNCTION public.keep_board_seal();
"""


class Migration(migrations.Migration):
    dependencies = [('core', '0401_event_guests')]
    operations = [migrations.RunSQL(SQL)]
