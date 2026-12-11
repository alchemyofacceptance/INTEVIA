"""Give Library documents a home, exact version details and an anonymous view total."""

import uuid

from django.db import migrations, models


INSTALL = """
CREATE FUNCTION public.guard_library_document_home() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_HOME_IMMUTABLE' USING ERRCODE = '23514';
    END IF;

    -- The insert-only home binds document_key permanently, including for raw writes.
    IF NEW.document_key IS NULL THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_KEY_REQUIRED' USING ERRCODE = '23514';
    END IF;
    -- A fresh snapshot after waiting for the resource lock is needed for completeness.
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_REQUIRES_READ_COMMITTED' USING ERRCODE = '23514';
    END IF;

    -- Serialise the initial home assignment with version registration.
    PERFORM 1 FROM public.core_libraryresource AS resource_row
     WHERE resource_row.id = NEW.resource_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_RESOURCE_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (
        SELECT FROM public.core_libpolicyversion p
        JOIN public.core_libraryresourceversion v ON v.id = p.version_id
        WHERE v.resource_id = NEW.resource_id
    ) OR EXISTS (
        SELECT FROM public.core_organismlawbinding b WHERE b.resource_id = NEW.resource_id
    ) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_RESOURCE_KIND_CONFLICT' USING ERRCODE = '23514';
    END IF;
    -- As in 0066's archive fence, create a row version without changing the clock.
    -- The FOR UPDATE lock above conflicts with the publication key-share lock.
    -- A publisher with an older fixed snapshot must retry after this first binding.
    UPDATE public.core_libraryresource parent_row SET updated_at = parent_row.updated_at
     WHERE parent_row.id = NEW.resource_id;
    IF EXISTS (
        SELECT FROM public.core_libraryresourcetransition prior_step
        WHERE (prior_step.command = 'publish_library_resource' OR prior_step.to_state = 'published')
          AND (prior_step.resource_id = NEW.resource_id OR prior_step.version_id IN (
              SELECT version_row.id FROM public.core_libraryresourceversion version_row
              WHERE version_row.resource_id = NEW.resource_id
          ))
    ) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_PRIOR_PUBLICATION' USING ERRCODE = '23514';
    END IF;
    IF NEW.owning_circle_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM public.core_circle AS circle_row
         WHERE circle_row.id = NEW.owning_circle_id
           AND circle_row.parent_organism_id = NEW.organisation_id
    ) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_CIRCLE_ORGANISATION' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER library_document_home_guard
BEFORE INSERT OR UPDATE OR DELETE ON public.core_librarydocument
FOR EACH ROW EXECUTE FUNCTION public.guard_library_document_home();

CREATE TRIGGER library_document_no_truncate
BEFORE TRUNCATE ON public.core_librarydocument
FOR EACH STATEMENT EXECUTE FUNCTION public.guard_library_document_home();

CREATE FUNCTION public.guard_library_document_detail() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
    version_row public.core_libraryresourceversion;
    home_row public.core_librarydocument;
    separator bytea := decode('00', 'hex');
    expected_digest text;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_DETAIL_IMMUTABLE' USING ERRCODE = '23514';
    END IF;
    -- A fresh snapshot after waiting for the resource lock is needed for completeness.
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_REQUIRES_READ_COMMITTED' USING ERRCODE = '23514';
    END IF;
    PERFORM 1 FROM public.core_libraryresource WHERE id = NEW.document_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_RESOURCE_REQUIRED' USING ERRCODE = '23514';
    END IF;
    SELECT home_record.* INTO home_row FROM public.core_librarydocument AS home_record
     WHERE home_record.resource_id = NEW.document_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_HOME_REQUIRED' USING ERRCODE = '23514';
    END IF;
    SELECT version_record.* INTO version_row FROM public.core_libraryresourceversion AS version_record
     WHERE version_record.id = NEW.version_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_VERSION_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF version_row.resource_id IS DISTINCT FROM NEW.document_id THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_VERSION_HOME' USING ERRCODE = '23514';
    END IF;
    IF NEW.grammar IS DISTINCT FROM 'simple Markdown 1' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_GRAMMAR_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF NEW.title IS NULL OR NEW.title !~ '[^[:space:]]' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_TITLE_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF NEW.author_credit IS NULL OR NEW.author_credit !~ '[^[:space:]]' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_CREDIT_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF NEW.source IS NULL OR NEW.source !~ '[^[:space:]]' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_SOURCE_REQUIRED' USING ERRCODE = '23514';
    END IF;

    -- Match LibraryDocumentVersion.compute_digest byte for byte, using persisted content.
    expected_digest := encode(sha256(
        convert_to('library-document-v1', 'UTF8') || separator ||
        convert_to(home_row.resource_id::text, 'UTF8') || separator ||
        convert_to(home_row.organisation_id::text, 'UTF8') || separator ||
        convert_to(coalesce(home_row.owning_circle_id::text, ''), 'UTF8') || separator ||
        convert_to(version_row.id::text, 'UTF8') || separator ||
        convert_to(version_row.version_number::text, 'UTF8') || separator ||
        convert_to(version_row.created_by_id::text, 'UTF8') || separator ||
        convert_to(NEW.title, 'UTF8') || separator ||
        convert_to(NEW.author_credit, 'UTF8') || separator ||
        convert_to(NEW.source, 'UTF8') || separator ||
        convert_to(coalesce(NEW.source_version_id::text, ''), 'UTF8') || separator ||
        convert_to(NEW.grammar, 'UTF8') || separator ||
        convert_to(version_row.content, 'UTF8')
    ), 'hex');
    IF NEW.digest IS DISTINCT FROM expected_digest THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_DIGEST_MISMATCH' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER library_document_detail_guard
BEFORE INSERT OR UPDATE OR DELETE ON public.core_librarydocumentversion
FOR EACH ROW EXECUTE FUNCTION public.guard_library_document_detail();

CREATE TRIGGER library_document_version_no_truncate
BEFORE TRUNCATE ON public.core_librarydocumentversion
FOR EACH STATEMENT EXECUTE FUNCTION public.guard_library_document_detail();

-- Second line of defence: 0066's l_immutable fires first on version update/delete.
-- P1e witnesses should expect that existing refusal, not the message below.
CREATE FUNCTION public.guard_library_document_text() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF EXISTS (SELECT FROM public.core_librarydocument AS original_home
                WHERE original_home.resource_id = OLD.resource_id) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_TEXT_IMMUTABLE' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    IF EXISTS (SELECT FROM public.core_librarydocument AS target_home
                WHERE target_home.resource_id = NEW.resource_id) THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_VERSION_REASSIGNED' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER library_document_text_guard
BEFORE UPDATE OR DELETE ON public.core_libraryresourceversion
FOR EACH ROW EXECUTE FUNCTION public.guard_library_document_text();

-- LibraryService writes the version before the document detail. Require both
-- by transaction end, including every version already present on first binding.
CREATE FUNCTION public.require_library_document_detail() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    -- A fresh snapshot after waiting for the resource lock is needed for completeness.
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_REQUIRES_READ_COMMITTED' USING ERRCODE = '23514';
    END IF;
    IF TG_TABLE_NAME = 'core_librarydocument' THEN
        IF NOT EXISTS (SELECT FROM public.core_libraryresourceversion AS first_version
                        WHERE first_version.resource_id = NEW.resource_id) THEN
            RAISE EXCEPTION 'LIBRARY_DOCUMENT_EMPTY_HOME' USING ERRCODE = '23514';
        END IF;
        IF EXISTS (
            SELECT FROM public.core_libraryresourceversion AS member_version
             WHERE member_version.resource_id = NEW.resource_id
               AND NOT EXISTS (
                   SELECT FROM public.core_librarydocumentversion AS bound_detail
                    WHERE bound_detail.version_id = member_version.id
                      AND bound_detail.document_id = NEW.resource_id
               )
        ) THEN
            RAISE EXCEPTION 'LIBRARY_DOCUMENT_INCOMPLETE_HOME' USING ERRCODE = '23514';
        END IF;
    ELSE
        PERFORM 1 FROM public.core_libraryresource AS parent_resource
         WHERE parent_resource.id = NEW.resource_id FOR KEY SHARE;
        IF EXISTS (SELECT FROM public.core_librarydocument AS version_home
                    WHERE version_home.resource_id = NEW.resource_id)
           AND NOT EXISTS (SELECT FROM public.core_librarydocumentversion AS exact_detail
                            WHERE exact_detail.version_id = NEW.id
                              AND exact_detail.document_id = NEW.resource_id) THEN
            RAISE EXCEPTION 'LIBRARY_DOCUMENT_DETAIL_REQUIRED' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER library_document_home_complete
AFTER INSERT ON public.core_librarydocument
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.require_library_document_detail();

CREATE CONSTRAINT TRIGGER library_document_version_complete
AFTER INSERT ON public.core_libraryresourceversion
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.require_library_document_detail();
"""


class Migration(migrations.Migration):
    dependencies = (("core", "0151_application_notice_presentation"),)
    operations = (
        migrations.CreateModel(
            name="LibraryDocument",
            fields=[
                ("document_key", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("resource", models.OneToOneField(
                    on_delete=models.PROTECT, primary_key=True, related_name="document",
                    serialize=False, to="core.libraryresource",
                )),
                ("organisation", models.ForeignKey(
                    on_delete=models.PROTECT, related_name="library_documents", to="core.livingorganism",
                )),
                ("owning_circle", models.ForeignKey(
                    blank=True, null=True, on_delete=models.PROTECT, related_name="library_documents",
                    to="core.circle",
                )),
            ],
        ),
        migrations.CreateModel(
            name="LibraryDocumentVersion",
            fields=[
                ("version", models.OneToOneField(
                    on_delete=models.PROTECT, primary_key=True, related_name="document_detail",
                    serialize=False, to="core.libraryresourceversion",
                )),
                ("document", models.ForeignKey(
                    on_delete=models.PROTECT, related_name="details", to="core.librarydocument",
                )),
                ("title", models.TextField()),
                ("grammar", models.CharField(max_length=64, default="simple Markdown 1", db_default="simple Markdown 1", editable=False)),
                ("author_credit", models.TextField()),
                ("source", models.TextField()),
                ("source_version", models.ForeignKey(
                    blank=True, null=True, on_delete=models.PROTECT, related_name="+",
                    to="core.libraryresourceversion",
                )),
                ("digest", models.CharField(blank=True, editable=False, max_length=64)),
            ],
        ),
        migrations.CreateModel(
            name="LibraryDocumentViewCount",
            fields=[
                ("document", models.OneToOneField(
                    on_delete=models.PROTECT, primary_key=True, related_name="view_count",
                    serialize=False, to="core.librarydocument",
                )),
                ("views", models.PositiveBigIntegerField(db_default=0, default=0)),
            ],
        ),
        migrations.RunSQL(INSTALL),
    )
