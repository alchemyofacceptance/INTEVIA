"""Keep a trustee's signed proposal outside the published Policy version chain."""
from django.db import migrations


FORWARD = """
CREATE TABLE public.core_heldpolicyproposal (
    request_uuid uuid PRIMARY KEY,
    organism_id bigint NOT NULL REFERENCES public.core_livingorganism,
    board_uuid uuid NOT NULL REFERENCES public.core_discboard,
    basis_kind text NOT NULL, binding_id uuid NOT NULL REFERENCES public.core_organismlawbinding,
    head_id bigint NOT NULL REFERENCES public.core_libraryresourceversion,
    text_basis_id bigint NOT NULL REFERENCES public.core_libraryresourceversion,
    origin_kind text NOT NULL, origin_thread uuid REFERENCES public.core_discthread,
    origin_result uuid REFERENCES public.core_cqact,
    author_id bigint NOT NULL REFERENCES public.core_identity, author_epoch bigint NOT NULL,
    author_ids bigint[] NOT NULL, wording text NOT NULL CHECK(btrim(wording) <> ''),
    content_sha256 text NOT NULL,
    declaration_code text NOT NULL, declaration text NOT NULL,
    signed_at timestamptz NOT NULL, execution_xid xid8 NOT NULL
);

CREATE FUNCTION public.c500_sign_input() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE cut timestamptz; expected bigint[];
BEGIN
    PERFORM 1 FROM public.core_identity WHERE id=NEW.author_id FOR UPDATE;
    PERFORM 1 FROM public.core_livingorganism WHERE id=NEW.organism_id FOR UPDATE;
    PERFORM r.id FROM public.core_libraryresource r JOIN public.core_organismlawbinding b
        ON b.resource_id=r.id WHERE b.binding_uuid=NEW.binding_id FOR UPDATE OF r,b;
    cut := public.intevia_clock_statement();
    IF NOT public.c500_revision_current(NEW.organism_id,
          ROW(NEW.basis_kind,NEW.binding_id,NEW.head_id,NEW.text_basis_id)::public.c500_basis,cut)
       OR NOT public.c500_origin_ok(NEW.organism_id,NEW.board_uuid,
          ROW(NEW.origin_kind,NEW.origin_thread,NEW.origin_result)::public.c500_origin) THEN
        RAISE EXCEPTION 'C500_STALE' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
        JOIN public.core_discboard b ON b.board_uuid=NEW.board_uuid
        JOIN public.disc_categories c ON c.board_uuid=b.board_uuid
        WHERE i.id=NEW.author_id AND i.access_state='active' AND u.is_active AND i.access_epoch=NEW.author_epoch
          AND c.functional_code='DISCUSSION' AND NOT c.retired
          AND public.disc_member_state(b.organism_id,i.id,cut)='ACTIVE'
          AND public.disc_board_place_ok(b.organism_id,b.circle_id,i.id,cut)
          AND public.disc_audience(b.organism_id,b.circle_id,i.id,c.access_level,cut)) THEN
        RAISE EXCEPTION 'C500_UNAVAILABLE' USING ERRCODE='23514';
    END IF;
    IF NEW.origin_thread IS NOT NULL AND NOT EXISTS (
        SELECT FROM public.discp_threads t JOIN public.disc_categories c USING(category_uuid)
        JOIN public.core_discboard b ON b.board_uuid=t.board_uuid
        JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
        WHERE t.thread_uuid=NEW.origin_thread AND NOT p.author_hidden AND NOT p.coordinator_hidden
          AND public.disc_audience(b.organism_id,b.circle_id,NEW.author_id,c.access_level,cut)) THEN
        RAISE EXCEPTION 'C500_UNAVAILABLE' USING ERRCODE='23514';
    END IF;
    SELECT ARRAY(SELECT DISTINCT n FROM unnest(m.author_ids || ARRAY[NEW.author_id]) AS n ORDER BY n)
      INTO STRICT expected FROM public.core_libpolicyversion m WHERE m.version_id=NEW.text_basis_id;
    IF NEW.author_ids IS DISTINCT FROM expected OR NEW.declaration_code <> 'C500_R4_1'
       OR NEW.declaration <> 'I wrote the changes shown here. The contributor list above is complete.' THEN
        RAISE EXCEPTION 'C500_SIGNATURE' USING ERRCODE='23514';
    END IF;
    NEW.content_sha256 := encode(sha256(convert_to(NEW.wording,'UTF8')),'hex');
    NEW.signed_at := cut;
    NEW.execution_xid := pg_current_xact_id();
    RETURN NEW;
END $$;
CREATE TRIGGER c500_verify_signature BEFORE INSERT ON public.core_heldpolicyproposal
    FOR EACH ROW EXECUTE FUNCTION public.c500_sign_input();
CREATE TRIGGER c500_keep_signature BEFORE UPDATE OR DELETE ON public.core_heldpolicyproposal
    FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER s015_c500_signature_no_truncate BEFORE TRUNCATE ON public.core_heldpolicyproposal
    FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
"""

REVERSE = """
DROP TABLE public.core_heldpolicyproposal;
DROP FUNCTION public.c500_sign_input();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0120_policy_proposal_basis")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
