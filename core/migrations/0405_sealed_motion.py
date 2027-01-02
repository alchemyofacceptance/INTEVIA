from django.db import migrations


SQL = """
CREATE TABLE public.core_sealedmotion (
    seal_uuid uuid PRIMARY KEY REFERENCES public.core_boardseal,
    thread_uuid uuid UNIQUE NOT NULL REFERENCES public.core_discthread,
    version_uuid uuid UNIQUE NOT NULL REFERENCES public.core_discpostversion,
    request_uuid uuid UNIQUE NOT NULL,
    actor_id bigint NOT NULL REFERENCES public.core_identity,
    frozen_at timestamptz NOT NULL,
    versions uuid[] NOT NULL CHECK (cardinality(versions)>0),
    fingerprint bytea NOT NULL,
    question text NOT NULL
);

CREATE FUNCTION public.sealed_cut(k uuid, upto bigint) RETURNS bytea
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT sha256(string_agg(uuid_send(version_uuid)||sha256(envelope),''::bytea ORDER BY ordinal))
 FROM public.core_sealedversion WHERE seal_uuid=k AND ordinal<=upto
$$;

CREATE FUNCTION public.keep_sealed_motion() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
DECLARE s public.core_boardseal;
BEGIN
 IF TG_OP='INSERT' THEN
    SELECT * INTO STRICT s FROM public.core_boardseal WHERE seal_uuid=NEW.seal_uuid;
    IF public.seal_scope(s.board_id,NEW.actor_id) IS TRUE
       AND public.sealing_office(s.organism_id,s.board_id,NEW.actor_id,NULL,public.intevia_clock_instant()) IS NOT NULL
       AND NEW.versions=(SELECT array_agg(version_uuid ORDER BY ordinal)
                         FROM public.core_sealedversion WHERE seal_uuid=NEW.seal_uuid)
       AND NEW.fingerprint=public.sealed_cut(s.seal_uuid,cardinality(NEW.versions))
       AND EXISTS (SELECT FROM public.core_cqact a JOIN public.core_discboard b USING(board_uuid)
          JOIN public.core_discpost p USING(thread_uuid)
          JOIN public.core_discpostversion v USING(post_uuid)
          JOIN public.core_discbody body USING(version_uuid)
          WHERE a.operation='INITIATE' AND a.execution_xid=pg_current_xact_id()
            AND a.thread_uuid=NEW.thread_uuid AND a.actor_id=NEW.actor_id AND a.organism_id=s.organism_id
            AND b.circle_id=s.board_id AND p.post_number=1 AND v.version_uuid=NEW.version_uuid
            AND body.markdown=NEW.question) THEN RETURN NEW; END IF;
 END IF;
 RAISE EXCEPTION 'Keep the frozen record' USING ERRCODE='23514';
END $$;
CREATE TRIGGER keep_sealed_motion BEFORE INSERT OR UPDATE OR DELETE ON public.core_sealedmotion
 FOR EACH ROW EXECUTE FUNCTION public.keep_sealed_motion();
CREATE TRIGGER keep_sealed_motions BEFORE TRUNCATE ON public.core_sealedmotion
 FOR EACH STATEMENT EXECUTE FUNCTION public.keep_sealed_motion();

CREATE FUNCTION public.sealed_answer_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF EXISTS (SELECT FROM public.core_sealedmotion m WHERE m.thread_uuid=NEW.thread_uuid)
    AND current_setting('intevia.sealed_opening',true) IS DISTINCT FROM
       concat_ws(':',pg_current_xact_id(),NEW.actor_id,NEW.thread_uuid,NEW.request->>'ballot')
 THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER sealed_answer BEFORE INSERT ON public.core_cqact FOR EACH ROW
 WHEN (NEW.operation='ANSWER') EXECUTE FUNCTION public.sealed_answer_guard();
"""


class Migration(migrations.Migration):
    dependencies = [('core', '0404_document_office')]
    operations = [migrations.RunSQL(SQL)]
