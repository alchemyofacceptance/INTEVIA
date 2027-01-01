from django.db import migrations


SQL = """
CREATE TABLE public.core_sealednote (
 request_uuid uuid PRIMARY KEY,
 seal_uuid uuid NOT NULL REFERENCES public.core_sealedmotion,
 actor_id bigint NOT NULL REFERENCES public.core_identity,
 purpose text NOT NULL CHECK(purpose IN ('QUESTION','CONFLICT','REASON','REVIEW','REPLY')),
 key_number integer NOT NULL CHECK(key_number>0),
 envelope bytea NOT NULL CHECK(octet_length(envelope)>28),
 recorded_at timestamptz NOT NULL
);
CREATE INDEX sealed_notes ON public.core_sealednote(seal_uuid,recorded_at);

CREATE FUNCTION public.keep_sealed_note() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE s public.core_boardseal;
BEGIN
 IF TG_OP='INSERT' THEN
    SELECT * INTO STRICT s FROM public.core_boardseal WHERE seal_uuid=NEW.seal_uuid;
    NEW.recorded_at:=public.intevia_clock_instant();
    IF public.seal_scope(s.board_id,NEW.actor_id) AND
       public.sealed_reader(s.organism_id,s.board_id,NEW.actor_id,NEW.recorded_at) THEN RETURN NEW; END IF;
 END IF;
 RAISE EXCEPTION 'Keep the sealed record' USING ERRCODE='23514';
END $$;
CREATE TRIGGER sealed_note BEFORE INSERT OR UPDATE OR DELETE ON public.core_sealednote
 FOR EACH ROW EXECUTE FUNCTION public.keep_sealed_note();
CREATE TRIGGER sealed_notes_stay BEFORE TRUNCATE ON public.core_sealednote
 FOR EACH STATEMENT EXECUTE FUNCTION public.keep_sealed_note();

CREATE FUNCTION public.sealed_fixed_act() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE fixed constant text := 'The details are in the sealed Board record.';
BEGIN
 IF TG_TABLE_NAME='core_discpostact' THEN
    IF NEW.payload->>'quote' IS NOT NULL AND EXISTS (
        SELECT FROM public.core_discpostversion v JOIN public.core_discpost p USING(post_uuid)
        JOIN public.core_sealedmotion m USING(thread_uuid)
        WHERE v.version_uuid=(NEW.payload->>'quote')::uuid)
    THEN RAISE EXCEPTION 'DISC_QUOTE' USING ERRCODE='23514'; END IF;
    IF EXISTS (SELECT FROM public.core_sealedmotion m WHERE m.thread_uuid=(NEW.payload->>'thread')::uuid)
       AND NOT (NEW.operation='REPLY' AND NEW.payload->>'quote' IS NULL AND EXISTS (
          SELECT FROM public.core_cqact a WHERE a.thread_uuid=(NEW.payload->>'thread')::uuid
            AND a.actor_id=NEW.actor_id AND a.operation='QUESTION' AND a.execution_xid=pg_current_xact_id()))
    THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='core_discbody' THEN
    IF NEW.markdown IS DISTINCT FROM fixed AND EXISTS (
        SELECT FROM public.core_discpostversion v JOIN public.core_discpost p USING(post_uuid)
        JOIN public.core_sealedmotion m USING(thread_uuid) WHERE v.version_uuid=NEW.version_uuid)
    THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='core_cqact' THEN
    IF (NEW.operation='INITIATE' AND (
        EXISTS(SELECT FROM public.core_sealedmotion WHERE thread_uuid=(NEW.request->>'previous_thread')::uuid)
        OR EXISTS(SELECT FROM public.core_cqact a JOIN public.core_sealedmotion m USING(thread_uuid)
                  WHERE a.act_uuid=(NEW.request->>'referral_result')::uuid)))
       OR (NEW.operation='CONFLICT' AND NEW.request->>'basis' IS DISTINCT FROM fixed AND
           EXISTS(SELECT FROM public.core_sealedmotion WHERE thread_uuid=NEW.thread_uuid))
    THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='core_ballotthought' THEN
    IF EXISTS (SELECT FROM public.core_cqact a JOIN public.core_sealedmotion m USING(thread_uuid)
               WHERE a.act_uuid=NEW.ballot_uuid)
    THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='core_decisionreasonsline' THEN
    IF NEW.words IS DISTINCT FROM fixed AND EXISTS (
        SELECT FROM public.core_decisionreasons r JOIN public.core_sealedmotion m USING(thread_uuid)
        WHERE r.id=NEW.reasons_id)
    THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='core_decisionlookagain' THEN
    IF coalesce(NEW.why,'') NOT IN ('',fixed) AND EXISTS (
        SELECT FROM public.core_cqact a JOIN public.core_sealedmotion m USING(thread_uuid)
        WHERE a.act_uuid=NEW.result_uuid)
    THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='core_meetingmotion' THEN
    IF EXISTS(SELECT FROM public.core_sealedmotion m WHERE m.thread_uuid=NEW.thread_uuid)
    THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER sealed_fixed BEFORE INSERT ON public.core_discpostact
 FOR EACH ROW EXECUTE FUNCTION public.sealed_fixed_act();
CREATE TRIGGER sealed_fixed BEFORE INSERT ON public.core_discbody
 FOR EACH ROW EXECUTE FUNCTION public.sealed_fixed_act();
CREATE TRIGGER sealed_fixed BEFORE INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation IN ('INITIATE','CONFLICT')) EXECUTE FUNCTION public.sealed_fixed_act();
CREATE TRIGGER sealed_fixed BEFORE INSERT OR UPDATE ON public.core_ballotthought
 FOR EACH ROW EXECUTE FUNCTION public.sealed_fixed_act();
CREATE TRIGGER sealed_fixed BEFORE INSERT ON public.core_decisionreasonsline
 FOR EACH ROW EXECUTE FUNCTION public.sealed_fixed_act();
CREATE TRIGGER sealed_fixed BEFORE INSERT OR UPDATE ON public.core_decisionlookagain
 FOR EACH ROW EXECUTE FUNCTION public.sealed_fixed_act();
CREATE TRIGGER sealed_fixed BEFORE INSERT ON public.core_meetingmotion
 FOR EACH ROW EXECUTE FUNCTION public.sealed_fixed_act();
"""


class Migration(migrations.Migration):
    dependencies = [('core', '0405_sealed_motion')]
    operations = [migrations.RunSQL(SQL)]
