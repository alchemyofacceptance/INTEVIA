"""Record the declaration for each document version and the publisher's name at publication."""

from django.db import migrations


INSTALL = r"""
-- 0153 admitted only the exact sole-author declaration. Classify these immutable claims in place.
ALTER TABLE public.core_libdocumentauthorclaim
    ADD COLUMN declaration_kind text NOT NULL DEFAULT 'OWN' CHECK (declaration_kind IN ('OWN', 'SHARED'));
ALTER TABLE public.core_libdocumentauthorclaim ALTER COLUMN declaration_kind DROP DEFAULT;

-- Earlier publications are all own work and have no recorded publisher name at that time.
ALTER TABLE public.core_libdocumentpublicationfact ADD COLUMN added_by_name text;

CREATE OR REPLACE FUNCTION public.lib_document_source(p_lo bigint, p_actor bigint, p_cut timestamptz, p_known timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE STRICT SET search_path = pg_catalog, public AS $$
DECLARE lo public.core_livingorganism; office_ref text;
BEGIN
    SELECT * INTO lo FROM public.core_livingorganism WHERE id = p_lo;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id = i.credential_id
        WHERE i.id = p_actor AND i.access_state = 'active' AND u.is_active
    ) THEN RETURN NULL; END IF;
    IF lo.platform_root THEN
        IF public.r_founder_office(p_lo, p_actor, p_cut, p_known) IS NULL THEN
            RETURN NULL;
        END IF;
        RETURN public.lib_policy_source(p_lo, p_actor, 'ROOT_EXCEPTION', p_cut, p_known);
    END IF;
    IF public.s015_fold_effective_state('core_livingorganism', p_lo, p_cut, p_known)
        IS DISTINCT FROM 'ACTIVE'
        OR NOT coalesce(public.c2_basis_in_force(lo.founding_authority_basis_id, p_cut, p_known), false)
    THEN RETURN NULL; END IF;
    office_ref := public.circle_lo_office(p_lo, p_actor, p_cut, p_known)::text;
    IF office_ref IS NULL THEN RETURN NULL; END IF;
    RETURN jsonb_build_object('kind','OFFICE','reference',office_ref,
        'route','COORDINATOR_ROUTE','organism',lo.organism_id);
END $$;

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
            WHEN 'SHARED' THEN NEW.declaration IS DISTINCT FROM 'I confirm I may share this exact version with the members of this organisation.'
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

CREATE OR REPLACE FUNCTION public.lib_document_fact_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE home public.core_librarydocument; detail public.core_librarydocumentversion;
        claim public.core_libdocumentauthorclaim; stamp timestamptz := public.intevia_clock_statement();
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_REQUIRES_READ_COMMITTED' USING ERRCODE='23514';
    END IF;
    SELECT * INTO STRICT detail FROM public.core_librarydocumentversion WHERE version_id=NEW.version_id;
    SELECT * INTO STRICT home FROM public.core_librarydocument WHERE resource_id=detail.document_id;
    PERFORM 1 FROM public.core_libraryresource WHERE id=home.resource_id FOR UPDATE;
    PERFORM 1 FROM public.core_libraryresourceversion WHERE id=NEW.version_id FOR UPDATE;
    SELECT * INTO STRICT claim FROM public.core_libdocumentauthorclaim WHERE version_id=NEW.version_id;
    IF NEW.received_at > stamp OR NEW.actor_id IS DISTINCT FROM claim.author_id
        OR NEW.organisation_id IS DISTINCT FROM home.organisation_id
        OR NEW.digest IS DISTINCT FROM claim.digest OR NEW.digest IS DISTINCT FROM detail.digest
        OR claim.recorded_at > stamp OR claim.received_at > NEW.received_at
        OR NOT EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
                       WHERE i.id=NEW.actor_id AND i.access_epoch=NEW.actor_epoch AND i.access_state='active' AND u.is_active)
        OR NOT EXISTS (SELECT FROM public.core_libraryresource r WHERE r.id=home.resource_id
                       AND r.current_version_id=NEW.version_id
                       AND (NEW.kind='ACCEPTANCE' AND r.state IN ('draft','published')
                            OR NEW.kind='PUBLICATION' AND r.state='published'))
        OR public.lib_document_source(home.organisation_id,NEW.actor_id,NEW.received_at,NEW.received_at)
           IS DISTINCT FROM NEW.authority_source
        OR public.lib_document_source(home.organisation_id,NEW.actor_id,stamp,stamp)
           IS DISTINCT FROM NEW.authority_source
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_PUBLICATION_AUTHORITY' USING ERRCODE='23514'; END IF;
    IF NEW.authority_source->>'route'='ROOT_EXCEPTION' THEN
        IF NOT EXISTS (
            SELECT FROM public.core_rootpublicationdeclaration d WHERE d.id=NEW.root_declaration_id
              AND d.living_organism_id=home.organisation_id AND d.actor_id=NEW.actor_id
              AND d.effective_at<=NEW.received_at AND d.recorded_at<=NEW.received_at
        ) THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_ROOT_DECLARATION_REQUIRED' USING ERRCODE='23514'; END IF;
    ELSIF NEW.root_declaration_id IS NOT NULL THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_ROOT_DECLARATION_SCOPE' USING ERRCODE='23514';
    END IF;
    IF NEW.kind='PUBLICATION' AND NOT EXISTS (
        SELECT FROM public.core_libraryresourcetransition t WHERE t.id=NEW.transition_id
          AND t.lib_document_publication_xid=pg_current_xact_id()
          AND t.resource_id=home.resource_id AND t.version_id=NEW.version_id AND t.actor_id=NEW.actor_id
          AND t.command='publish_library_resource' AND t.from_state='draft' AND t.to_state='published'
          AND t.authority_reference='lib-document:'||NEW.authority_source::text
          AND t.occurred_at=NEW.received_at
    ) THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_EXACT_TRANSITION_REQUIRED' USING ERRCODE='23514'; END IF;
    IF NEW.kind='PUBLICATION' THEN
        SELECT display_name INTO STRICT NEW.added_by_name
          FROM public.core_identity WHERE id=NEW.actor_id FOR SHARE;
        IF NEW.added_by_name IS NULL OR NEW.added_by_name !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'LIBRARY_DOCUMENT_PUBLISHER_NAME_REQUIRED' USING ERRCODE='23514';
        END IF;
    ELSE
        NEW.added_by_name := NULL;
    END IF;
    NEW.effective_at := stamp; NEW.recorded_at := stamp;
    RETURN NEW;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = (("core", "0153_library_document_publication"),)
    operations = (migrations.RunSQL(INSTALL),)
