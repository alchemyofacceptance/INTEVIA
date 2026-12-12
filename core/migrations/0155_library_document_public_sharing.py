"""Bind a shared document’s declaration to the audience of its permanent Library home."""

from django.db import migrations


INSTALL = r"""
CREATE FUNCTION public.lib_document_sharing_words(p_home bigint) RETURNS text
LANGUAGE sql STABLE STRICT SET search_path = pg_catalog, public AS $$
    SELECT CASE WHEN platform_root THEN 'I confirm I may share this exact version publicly.'
                ELSE 'I confirm I may share this exact version with the members of this organisation.' END
      FROM public.core_livingorganism WHERE id=p_home
$$;

CREATE OR REPLACE FUNCTION public.lib_document_claim_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE home public.core_librarydocument; v public.core_libraryresourceversion;
        detail public.core_librarydocumentversion; stamp timestamptz := public.intevia_clock_statement();
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_REQUIRES_READ_COMMITTED' USING ERRCODE='23514';
    END IF;
    SELECT * INTO STRICT detail FROM public.core_librarydocumentversion WHERE version_id = NEW.version_id;
    SELECT * INTO STRICT home FROM public.core_librarydocument WHERE resource_id = detail.document_id;
    PERFORM 1 FROM public.core_libraryresource WHERE id = home.resource_id FOR UPDATE;
    SELECT * INTO STRICT v FROM public.core_libraryresourceversion WHERE id = NEW.version_id FOR UPDATE;
    -- Every successor belongs to the member who added its predecessor.
    IF NOT (v.version_number = 1 AND v.predecessor_id IS NULL) AND NOT EXISTS (
        SELECT FROM public.core_libraryresourceversion prior_version
        JOIN public.core_libdocumentauthorclaim prior_claim ON prior_claim.version_id = prior_version.id
        WHERE prior_version.id = v.predecessor_id AND prior_version.resource_id = v.resource_id
          AND v.version_number > 1 AND prior_version.version_number = v.version_number - 1
          AND prior_claim.author_id = NEW.author_id
    ) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_PREDECESSOR_AUTHOR_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF NEW.received_at > stamp OR NEW.received_at < v.created_at OR NEW.author_id IS DISTINCT FROM v.created_by_id
        OR NEW.digest IS DISTINCT FROM detail.digest
        OR (CASE NEW.declaration_kind
            WHEN 'OWN' THEN NEW.declaration IS DISTINCT FROM 'I declare my authorship of this exact version and confirm I am its sole author.'
                OR detail.author_credit IS DISTINCT FROM
                   (SELECT display_name FROM public.core_identity WHERE id=NEW.author_id)
                OR detail.source IS DISTINCT FROM 'My own work'
                OR detail.source_version_id IS NOT NULL
            WHEN 'SHARED' THEN NEW.declaration IS DISTINCT FROM
                public.lib_document_sharing_words(home.organisation_id)
            ELSE true
           END)
        OR NOT EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
                       WHERE i.id=NEW.author_id AND i.access_epoch=NEW.actor_epoch AND i.access_state='active' AND u.is_active)
        OR NOT EXISTS (SELECT FROM public.core_libraryresource r WHERE r.id=home.resource_id
                       AND r.current_version_id=v.id AND r.state='draft')
        OR public.lib_document_source(home.organisation_id,NEW.author_id,NEW.received_at,NEW.received_at)
           IS DISTINCT FROM NEW.authority_source
        OR public.lib_document_source(home.organisation_id,NEW.author_id,stamp,stamp)
           IS DISTINCT FROM NEW.authority_source
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED' USING ERRCODE='23514'; END IF;
    NEW.effective_at := stamp; NEW.recorded_at := stamp;
    RETURN NEW;
END $$;

-- A root draft saved under 0154 cannot use its earlier, members-only claim for a new publication.
CREATE FUNCTION public.lib_document_sharing_at_publication() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF EXISTS (
        SELECT FROM public.core_libdocumentauthorclaim claim
        JOIN public.core_librarydocumentversion detail USING (version_id)
        JOIN public.core_librarydocument home ON home.resource_id=detail.document_id
        WHERE claim.version_id=NEW.version_id AND claim.declaration_kind='SHARED'
          AND claim.declaration IS DISTINCT FROM public.lib_document_sharing_words(home.organisation_id)
    ) THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_AUDIENCE_DECLARATION_REQUIRED' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER lib_document_sharing_at_publication BEFORE INSERT ON public.core_libdocumentpublicationfact
FOR EACH ROW WHEN (NEW.kind='PUBLICATION') EXECUTE FUNCTION public.lib_document_sharing_at_publication();
"""


class Migration(migrations.Migration):
    dependencies = (("core", "0154_library_document_declarations"),)
    operations = (migrations.RunSQL(INSTALL),)
