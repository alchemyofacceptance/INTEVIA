import django.db.models.deletion
from django.db import migrations, models

# Who looks after a document (capture AQN): its author alone, or the organisation, whose office then writes the next version.
# The choice stands beside the sealed versions. The newest counts, and a document without one stays with its author.
RULES = r"""
-- The document's author: whoever declared its first version.
CREATE FUNCTION public.lib_document_author(p_document bigint) RETURNS bigint
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT claim.author_id FROM public.core_libraryresourceversion v
      JOIN public.core_libdocumentauthorclaim claim ON claim.version_id = v.id
     WHERE v.resource_id = p_document AND v.version_number = 1
$$;

-- Whether a version of this document, saved before this one, was written by somebody else.
CREATE FUNCTION public.lib_document_others(p_document bigint, p_person bigint, p_before integer) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT EXISTS (SELECT FROM public.core_libraryresourceversion v
                    WHERE v.resource_id = p_document AND v.created_by_id <> p_person
                      AND (p_before IS NULL OR v.version_number < p_before))
$$;

-- A work of somebody else that is shared stays with the person who added it, whatever they chose while it was their own.
CREATE FUNCTION public.lib_document_keeper(p_document bigint) RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT CASE WHEN (SELECT k.keeper FROM public.core_librarydocumentkeeper k
                       WHERE k.document_id = p_document ORDER BY k.id DESC LIMIT 1) = 'ORGANISATION'
                 AND (public.lib_document_others(p_document, public.lib_document_author(p_document), NULL)
                      OR (SELECT claim.declaration_kind FROM public.core_libraryresourceversion v
                            JOIN public.core_libdocumentauthorclaim claim ON claim.version_id = v.id
                           WHERE v.resource_id = p_document ORDER BY v.version_number DESC LIMIT 1) = 'OWN')
           THEN 'ORGANISATION' ELSE 'AUTHOR' END
$$;

CREATE FUNCTION public.lib_document_keeper_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE home public.core_librarydocument; stamp timestamptz := public.intevia_clock_statement();
BEGIN
    SELECT * INTO STRICT home FROM public.core_librarydocument WHERE resource_id = NEW.document_id;
    PERFORM 1 FROM public.core_libraryresource WHERE id = NEW.document_id FOR UPDATE;
    IF NEW.chosen_by_id IS DISTINCT FROM public.lib_document_author(NEW.document_id)
       OR NOT EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id = i.credential_id
                       WHERE i.id = NEW.chosen_by_id AND i.access_state = 'active' AND u.is_active)
       OR NOT (coalesce(public.disc_member_state(home.organisation_id, NEW.chosen_by_id, stamp), '') IN ('ACTIVE','PROBATIONARY')
               OR public.lib_document_source(home.organisation_id, NEW.chosen_by_id, stamp, stamp) IS NOT NULL)
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_KEEPER_AUTHOR' USING ERRCODE = '23514'; END IF;
    -- A work of somebody else, shared here, stays with the person who added it.
    IF NOT EXISTS (SELECT FROM public.core_libraryresource r
                     JOIN public.core_libdocumentauthorclaim claim ON claim.version_id = r.current_version_id
                    WHERE r.id = NEW.document_id AND claim.declaration_kind = 'OWN')
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_KEEPER_SHARED' USING ERRCODE = '23514'; END IF;
    IF NEW.keeper = 'AUTHOR' AND public.lib_document_others(NEW.document_id, NEW.chosen_by_id, NULL)
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_KEEPER_SETTLED' USING ERRCODE = '23514'; END IF;
    NEW.chosen_at := stamp;
    RETURN NEW;
END $$;
CREATE TRIGGER lib_document_keeper_input BEFORE INSERT ON public.core_librarydocumentkeeper
FOR EACH ROW EXECUTE FUNCTION public.lib_document_keeper_input();
CREATE TRIGGER lib_document_keeper_immutable BEFORE UPDATE OR DELETE ON public.core_librarydocumentkeeper
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
"""

# The rule of 0395 for each new version, with two changes: whoever holds the office may follow another writer where the
# organisation looks after the document, and a version that builds on another person's words says so.
FOLLOWS = (
    ("          AND prior_claim.author_id = NEW.author_id\n    ) THEN", """          AND (prior_claim.author_id = NEW.author_id
               OR public.lib_document_keeper(v.resource_id) = 'ORGANISATION')
          -- The root's standing declaration covers a sole recorded author alone (core/root_publication_contract.py).
          AND NOT (NEW.authority_source->>'route' = 'ROOT_EXCEPTION'
                   AND public.lib_document_others(v.resource_id, NEW.author_id, v.version_number))
    ) THEN"""),
    ("NEW.declaration IS DISTINCT FROM 'I declare my authorship of this exact version and confirm I am its sole author.'",
     """NEW.declaration IS DISTINCT FROM CASE WHEN public.lib_document_others(v.resource_id, NEW.author_id, v.version_number)
                    THEN 'I declare that I wrote this exact version from the version before it, which holds another person''s words, with the leave that the author of the document gave.'
                    ELSE 'I declare my authorship of this exact version and confirm I am its sole author.' END"""),
    ("detail.source IS DISTINCT FROM 'My own work'",
     """detail.source IS DISTINCT FROM CASE WHEN public.lib_document_others(v.resource_id, NEW.author_id, v.version_number)
                    THEN 'The version before it' ELSE 'My own work' END"""),
)


def follow(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.lib_document_claim_input()'::regprocedure)")
        body = cursor.fetchone()[0]
        for old, new in FOLLOWS:
            if body.count(old) != 1:
                raise RuntimeError("Who looks after a document: unexpected rule for a document's next version")
            body = body.replace(old, new)
        cursor.execute(body)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0490_what_changed_in_a_document"),
    ]

    operations = [
        migrations.CreateModel(
            name="LibraryDocumentKeeper",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("keeper", models.CharField(choices=[("ORGANISATION", "The organisation"), ("AUTHOR", "Its author alone")], max_length=12)),
                ("chosen_at", models.DateTimeField()),
                ("chosen_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.identity")),
                ("document", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="keepers", to="core.librarydocument")),
            ],
            options={
                "default_permissions": (),
                "constraints": [models.CheckConstraint(condition=models.Q(("keeper__in", ("ORGANISATION", "AUTHOR"))), name="library_keeper_known")],
            },
        ),
        migrations.RunSQL(RULES),
        migrations.RunPython(follow),
    ]
