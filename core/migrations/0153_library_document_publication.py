"""Record document-only authorship and paired publication facts (C1-50)."""

from django.db import migrations


INSTALL = r"""
-- Same top-level transaction across savepoints (0067's l_execution_xid precedent).
-- The transition is immutable under 0066. No caller supplies the stamp.
ALTER TABLE public.core_libraryresourcetransition ADD COLUMN lib_document_publication_xid xid8;

-- A publication from before installation cannot acquire its facts retrospectively.
DO $$ BEGIN
    IF EXISTS (
        SELECT FROM public.core_libraryresourcetransition prior_step
        JOIN public.core_libraryresourceversion prior_version ON prior_version.id = prior_step.version_id
        JOIN public.core_librarydocument home_record
          ON home_record.resource_id IN (prior_step.resource_id, prior_version.resource_id)
        WHERE prior_step.command = 'publish_library_resource' OR prior_step.to_state = 'published'
    ) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_PRIOR_PUBLICATION' USING ERRCODE = '23514';
    END IF;
END $$;

CREATE FUNCTION public.lib_document_transition_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF NEW.lib_document_publication_xid IS NOT NULL THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_TRANSACTION_DATABASE_ASSIGNED' USING ERRCODE = '23514';
    END IF;
    -- Serialise first home assignment with publication, even for a bare resource.
    -- Lock both owners in key order if a raw transition names inconsistent parents.
    PERFORM 1 FROM public.core_libraryresource parent_row
     WHERE parent_row.id = NEW.resource_id OR parent_row.id = (
         SELECT version_row.resource_id FROM public.core_libraryresourceversion version_row
         WHERE version_row.id = NEW.version_id
     ) ORDER BY parent_row.id FOR KEY SHARE;
    IF EXISTS (SELECT FROM public.core_librarydocument home_record
               WHERE home_record.resource_id = NEW.resource_id) THEN
        NEW.lib_document_publication_xid := pg_current_xact_id();
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER lib_document_transition_input BEFORE INSERT ON public.core_libraryresourcetransition
FOR EACH ROW WHEN (NEW.command = 'publish_library_resource' OR NEW.to_state = 'published'
                   OR NEW.lib_document_publication_xid IS NOT NULL)
EXECUTE FUNCTION public.lib_document_transition_input();

CREATE TABLE public.core_libdocumentauthorclaim (
    version_id bigint PRIMARY KEY REFERENCES public.core_librarydocumentversion(version_id),
    claim_uuid uuid NOT NULL UNIQUE,
    author_id bigint NOT NULL REFERENCES public.core_identity(id),
    actor_epoch bigint NOT NULL,
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    declaration text NOT NULL,
    authority_source jsonb NOT NULL,
    received_at timestamptz NOT NULL,
    effective_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL
);
CREATE TABLE public.core_libdocumentpublicationfact (
    fact_uuid uuid PRIMARY KEY,
    operation_uuid uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('ACCEPTANCE','PUBLICATION')),
    version_id bigint NOT NULL REFERENCES public.core_libdocumentauthorclaim(version_id),
    organisation_id bigint NOT NULL REFERENCES public.core_livingorganism(id),
    actor_id bigint NOT NULL REFERENCES public.core_identity(id),
    actor_epoch bigint NOT NULL,
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    authority_source jsonb NOT NULL,
    root_declaration_id bigint REFERENCES public.core_rootpublicationdeclaration(id),
    transition_id bigint UNIQUE REFERENCES public.core_libraryresourcetransition(id),
    self_accepted boolean NOT NULL CHECK (self_accepted),
    independent_review boolean NOT NULL CHECK (NOT independent_review),
    received_at timestamptz NOT NULL,
    effective_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL,
    UNIQUE (operation_uuid, kind),
    UNIQUE (version_id, kind),
    CHECK ((kind = 'PUBLICATION') = (transition_id IS NOT NULL))
);

-- KK3 is an interim document route, not a Policy adoption or Board decision.
-- The office reference is the ordinary LO's permission; the root must also
-- have the recorded standing declaration. Neither is inferred from authorship.
CREATE FUNCTION public.lib_document_source(p_lo bigint, p_actor bigint, p_cut timestamptz, p_known timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE STRICT SET search_path = pg_catalog, public AS $$
DECLARE lo public.core_livingorganism; office_ref text;
BEGIN
    SELECT * INTO lo FROM public.core_livingorganism WHERE id = p_lo;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id = i.credential_id
        WHERE i.id = p_actor AND i.access_state = 'active' AND u.is_active
    ) THEN RETURN NULL; END IF;
    IF lo.platform_root THEN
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

-- Refuse an inconsistent intermediate 0152 database rather than reclassifying records.
DO $$ BEGIN
    IF EXISTS (SELECT FROM public.core_librarydocument d
        JOIN public.core_libraryresourceversion v ON v.resource_id=d.resource_id
        JOIN public.core_libpolicyversion p ON p.version_id=v.id)
       OR EXISTS (SELECT FROM public.core_librarydocument d
        JOIN public.core_organismlawbinding b ON b.resource_id=d.resource_id)
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_RESOURCE_KIND_CONFLICT' USING ERRCODE='23514'; END IF;
END $$;

-- Both sides of the kind boundary serialize on the resource. Read committed
-- is required so the read after a competing writer's lock sees its new record.
CREATE FUNCTION public.lib_document_other_kind() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE resource_key bigint;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_REQUIRES_READ_COMMITTED' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME = 'core_libpolicyversion' THEN
        SELECT resource_id INTO STRICT resource_key FROM public.core_libraryresourceversion WHERE id = NEW.version_id;
    ELSE
        resource_key := NEW.resource_id;
    END IF;
    PERFORM 1 FROM public.core_libraryresource WHERE id = resource_key FOR UPDATE;
    IF EXISTS (SELECT FROM public.core_librarydocument WHERE resource_id = resource_key) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_RESOURCE_KIND_CONFLICT' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
-- Sort after the existing input guards: the law guard locks its LO before resource.
CREATE TRIGGER z_lib_document_policy_kind BEFORE INSERT ON public.core_libpolicyversion
FOR EACH ROW EXECUTE FUNCTION public.lib_document_other_kind();
CREATE TRIGGER z_lib_document_law_kind BEFORE INSERT ON public.core_organismlawbinding
FOR EACH ROW EXECUTE FUNCTION public.lib_document_other_kind();

CREATE FUNCTION public.lib_document_claim_input() RETURNS trigger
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
    -- A missing predecessor claim cannot establish sole authorship.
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
        OR NEW.declaration IS DISTINCT FROM 'I declare my authorship of this exact version and confirm I am its sole author.'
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

CREATE FUNCTION public.lib_document_fact_input() RETURNS trigger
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
    NEW.effective_at := stamp; NEW.recorded_at := stamp;
    RETURN NEW;
END $$;

-- The pair check runs from each fact. The transition checks the converse below.
CREATE FUNCTION public.lib_document_fact_commit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE stamp timestamptz := public.intevia_clock_statement();
BEGIN
    IF public.lib_document_source(NEW.organisation_id,NEW.actor_id,stamp,stamp)
       IS DISTINCT FROM NEW.authority_source
       OR NOT EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
                       WHERE i.id=NEW.actor_id AND i.access_epoch=NEW.actor_epoch AND i.access_state='active' AND u.is_active)
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_PUBLICATION_AUTHORITY_CHANGED' USING ERRCODE='23514'; END IF;
    IF NOT EXISTS (
        SELECT FROM public.core_libdocumentpublicationfact f
        WHERE f.operation_uuid=NEW.operation_uuid AND f.kind<>NEW.kind
          AND f.version_id=NEW.version_id AND f.organisation_id=NEW.organisation_id
          AND f.actor_id=NEW.actor_id AND f.actor_epoch=NEW.actor_epoch
          AND f.digest=NEW.digest AND f.authority_source=NEW.authority_source
          AND f.root_declaration_id IS NOT DISTINCT FROM NEW.root_declaration_id
          AND f.received_at=NEW.received_at
          AND f.self_accepted=NEW.self_accepted AND f.independent_review=NEW.independent_review
    ) THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_PUBLICATION_PAIR_REQUIRED' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION public.lib_document_claim_commit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE owner_id bigint; stamp timestamptz := public.intevia_clock_statement();
BEGIN
    SELECT h.organisation_id INTO STRICT owner_id
    FROM public.core_librarydocumentversion v JOIN public.core_librarydocument h ON h.resource_id=v.document_id
    WHERE v.version_id=NEW.version_id;
    IF public.lib_document_source(owner_id,NEW.author_id,stamp,stamp) IS DISTINCT FROM NEW.authority_source
       OR NOT EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
                       WHERE i.id=NEW.author_id AND i.access_epoch=NEW.actor_epoch AND i.access_state='active' AND u.is_active)
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_AUTHOR_AUTHORITY_CHANGED' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;

-- Single publication-basis decision for an exact document transition.
-- Only the declared sole author's self-accepted pair qualifies here.
CREATE FUNCTION public.lib_document_publication_complete(
    p_transition public.core_libraryresourcetransition
) RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT EXISTS (
        SELECT FROM public.core_libdocumentpublicationfact pub
        JOIN public.core_libdocumentpublicationfact acc
          ON acc.operation_uuid = pub.operation_uuid AND acc.kind = 'ACCEPTANCE'
         AND acc.version_id = pub.version_id AND acc.organisation_id = pub.organisation_id
         AND acc.actor_id = pub.actor_id AND acc.actor_epoch = pub.actor_epoch
         AND acc.authority_source = pub.authority_source AND acc.digest = pub.digest
         AND acc.root_declaration_id IS NOT DISTINCT FROM pub.root_declaration_id
         AND acc.received_at = pub.received_at
        JOIN public.core_libdocumentauthorclaim authorship
          ON authorship.version_id = pub.version_id AND authorship.author_id = pub.actor_id
         AND authorship.digest = pub.digest
        JOIN public.core_librarydocumentversion detail_row
          ON detail_row.version_id = pub.version_id AND detail_row.digest = pub.digest
        JOIN public.core_librarydocument home_record
          ON home_record.resource_id = detail_row.document_id
         AND home_record.organisation_id = pub.organisation_id
        WHERE pub.kind = 'PUBLICATION' AND pub.transition_id = (p_transition).id
          AND pub.version_id = (p_transition).version_id
          AND home_record.resource_id = (p_transition).resource_id
          AND pub.actor_id = (p_transition).actor_id
          AND (p_transition).command = 'publish_library_resource'
          AND (p_transition).from_state = 'draft' AND (p_transition).to_state = 'published'
          AND (p_transition).authority_reference = 'lib-document:' || pub.authority_source::text
          AND (p_transition).occurred_at = pub.received_at
          AND pub.self_accepted AND acc.self_accepted
          AND NOT pub.independent_review AND NOT acc.independent_review
    )
$$;

-- A sibling to 0069's lib_tracked_publication: the Policy route remains intact.
-- Classify by either end of the relationship, never by a caller's authority prefix.
CREATE FUNCTION public.lib_document_transition_commit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF EXISTS (
        SELECT FROM public.core_librarydocument home_record
        WHERE home_record.resource_id = NEW.resource_id OR home_record.resource_id = (
            SELECT version_row.resource_id FROM public.core_libraryresourceversion version_row
            WHERE version_row.id = NEW.version_id
        )
    ) THEN
        IF NEW.lib_document_publication_xid IS DISTINCT FROM pg_current_xact_id()
           OR public.lib_document_publication_complete(NEW) IS NOT TRUE THEN
            RAISE EXCEPTION 'LIBRARY_DOCUMENT_PUBLICATION_FACT_REQUIRED' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER lib_document_transition_commit AFTER INSERT ON public.core_libraryresourcetransition
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN (NEW.command = 'publish_library_resource' OR NEW.to_state = 'published')
EXECUTE FUNCTION public.lib_document_transition_commit();

CREATE TRIGGER lib_document_claim_input BEFORE INSERT ON public.core_libdocumentauthorclaim
FOR EACH ROW EXECUTE FUNCTION public.lib_document_claim_input();
CREATE TRIGGER lib_document_claim_immutable BEFORE UPDATE OR DELETE ON public.core_libdocumentauthorclaim
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER s015_lib_document_claim_no_truncate BEFORE TRUNCATE ON public.core_libdocumentauthorclaim
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE CONSTRAINT TRIGGER lib_document_claim_commit AFTER INSERT ON public.core_libdocumentauthorclaim
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.lib_document_claim_commit();
CREATE TRIGGER lib_document_fact_input BEFORE INSERT ON public.core_libdocumentpublicationfact
FOR EACH ROW EXECUTE FUNCTION public.lib_document_fact_input();
CREATE TRIGGER lib_document_fact_immutable BEFORE UPDATE OR DELETE ON public.core_libdocumentpublicationfact
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER s015_lib_document_fact_no_truncate BEFORE TRUNCATE ON public.core_libdocumentpublicationfact
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE CONSTRAINT TRIGGER lib_document_fact_commit AFTER INSERT ON public.core_libdocumentpublicationfact
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.lib_document_fact_commit();
"""


class Migration(migrations.Migration):
    dependencies = (("core", "0152_library_documents"),)
    operations = (migrations.RunSQL(INSTALL),)
