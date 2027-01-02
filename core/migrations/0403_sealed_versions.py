from django.db import migrations


SQL = """
-- No shared resource, Topic or person-facing index. Even a physical copy holds
-- only an authenticated envelope for the title and body, never searchable text.
CREATE TABLE public.core_sealedversion (
    version_uuid uuid PRIMARY KEY,
    seal_uuid uuid NOT NULL REFERENCES public.core_boardseal,
    item_uuid uuid NOT NULL,
    previous uuid,
    ordinal bigint NOT NULL CHECK (ordinal>0),
    request_uuid uuid NOT NULL UNIQUE,
    actor_id bigint NOT NULL REFERENCES public.core_identity,
    key_number integer NOT NULL CHECK (key_number>0),
    envelope bytea NOT NULL CHECK (octet_length(envelope)>28),
    recorded_at timestamptz NOT NULL,
    UNIQUE(seal_uuid,ordinal),
    UNIQUE(seal_uuid,item_uuid,version_uuid),
    FOREIGN KEY (seal_uuid,item_uuid,previous)
        REFERENCES public.core_sealedversion(seal_uuid,item_uuid,version_uuid)
);
CREATE INDEX sealed_item ON public.core_sealedversion(seal_uuid,item_uuid,ordinal DESC);

CREATE FUNCTION public.sealed_versions(k uuid, actor bigint)
RETURNS SETOF public.core_sealedversion LANGUAGE sql STABLE SET search_path=pg_catalog,public AS $$
 SELECT v.* FROM public.core_boardseal s JOIN public.core_sealedversion v USING(seal_uuid)
 WHERE s.seal_uuid=k AND public.seal_scope(s.board_id,actor)
   AND public.sealed_reader(s.organism_id,s.board_id,actor,public.intevia_clock_statement())
$$;

CREATE FUNCTION public.keep_sealed_version() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
DECLARE s public.core_boardseal; last_row public.core_sealedversion; ok boolean:=false;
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
 IF NEW.ordinal=1 THEN
    ok:=NEW.item_uuid=s.seal_uuid AND NEW.actor_id=s.actor_id;
 ELSIF s.kind='DISCUSSION' THEN
    IF NEW.previous IS NULL THEN
        ok:=NEW.item_uuid=NEW.version_uuid AND NEW.item_uuid<>s.seal_uuid;
    ELSE
        ok:=NEW.actor_id=last_row.actor_id;
    END IF;
 ELSE
    SELECT count(*)=1 AND bool_and(c.person=NEW.actor_id AND c.can_act) INTO ok
    FROM public.board_chairs(s.organism_id,s.board_id,NEW.recorded_at) c
    WHERE NEW.item_uuid=s.seal_uuid AND NEW.previous IS NOT NULL;
 END IF;
 IF ok IS NOT TRUE THEN RAISE EXCEPTION 'Version unavailable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER keep_sealed_version BEFORE INSERT OR UPDATE OR DELETE ON public.core_sealedversion
 FOR EACH ROW EXECUTE FUNCTION public.keep_sealed_version();
CREATE TRIGGER keep_sealed_versions BEFORE TRUNCATE ON public.core_sealedversion
 FOR EACH STATEMENT EXECUTE FUNCTION public.keep_sealed_version();
"""


class Migration(migrations.Migration):
    dependencies = [('core', '0402_board_seal')]
    operations = [migrations.RunSQL(SQL)]
