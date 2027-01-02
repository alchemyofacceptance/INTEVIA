import django.db.models.deletion
from django.db import migrations, models

RULES = r"""
CREATE FUNCTION public.lib_document_off_list(p_document bigint) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT coalesce((SELECT NOT listed FROM public.core_librarydocumentlisting
        WHERE document_id=p_document ORDER BY id DESC LIMIT 1), false)
$$;

CREATE FUNCTION public.lib_document_listing_holder(p_document bigint, p_person bigint, stamp timestamptz)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT EXISTS (SELECT FROM public.core_librarydocument d
       JOIN public.core_identity i ON i.id=p_person
       JOIN public.auth_user u ON u.id=i.credential_id
       WHERE d.resource_id=p_document AND i.access_state='active' AND u.is_active
       AND d.document_key NOT IN (
          '799ae589-24fb-4419-b383-999c4f9f338a', 'f72cab24-3abc-4b88-9f70-77b124282db4',
          'f065e9ed-5bff-43f9-ad76-4153402403eb', '93a139db-7d4e-4159-9235-7e8278fa7621',
          '2994d81e-0165-48d7-909c-654f24f56e06', 'ece08d39-bfb3-4b1b-a33e-c6ac6a69c958')
       AND CASE WHEN public.lib_document_keeper(p_document)='ORGANISATION'
         THEN public.lib_document_source(d.organisation_id,p_person,stamp,stamp) IS NOT NULL
         ELSE public.lib_document_author(p_document)=p_person
              AND (coalesce(public.disc_member_state(d.organisation_id,p_person,stamp),'') IN ('ACTIVE','PROBATIONARY')
                   OR public.lib_document_source(d.organisation_id,p_person,stamp,stamp) IS NOT NULL)
         END)
$$;

CREATE FUNCTION public.lib_document_listing_use(p_document bigint) RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT CASE
      WHEN EXISTS (SELECT FROM public.core_librarydocument d
        WHERE d.resource_id=p_document AND (
          EXISTS (SELECT FROM public.core_coursecollectionitem c WHERE c.document_id=d.document_key)
          OR EXISTS (SELECT FROM public.core_deliveryreadingitem r WHERE r.document_id=d.document_key)
          OR EXISTS (SELECT FROM public.core_courseenrolment e WHERE e.explanation_document_id=d.document_key)
          OR EXISTS (SELECT FROM public.core_courseversion cv
               LEFT JOIN public.core_courseversiondetail cd ON cd.version_id=cv.id
               WHERE concat_ws(' ',cv.course_name,cv.course_description,
                               cv.course_learning_objectives,cd.audience) ILIKE '%' || d.document_key::text || '%')
          OR EXISTS (SELECT FROM public.core_sessionbody s
               WHERE concat_ws(' ',s.title,s.objective,s.teaching_text,s.sequence_context,
                               s.materials,s.source_references,s.evidence_expected) ILIKE '%' || d.document_key::text || '%')))
        THEN 'COURSE'
      WHEN EXISTS (SELECT FROM public.core_librarydocument d
        JOIN public.core_libraryresourceversion v ON v.content ILIKE '%' || d.document_key::text || '%'
        WHERE d.resource_id=p_document AND (
           EXISTS (SELECT FROM public.core_lawparticulars law WHERE law.resource_id=v.resource_id)
           OR EXISTS (SELECT FROM public.core_organismlawbinding law WHERE law.resource_id=v.resource_id)
           OR EXISTS (SELECT FROM public.core_libpolicyversion policy WHERE policy.version_id=v.id)))
        THEN 'LAW'
      WHEN EXISTS (SELECT FROM public.core_boardconfirmationitem b WHERE b.resource_id=p_document)
        THEN 'LAW'
      ELSE NULL END
$$;

CREATE FUNCTION public.lib_document_listing_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE stamp timestamptz;
BEGIN
    PERFORM 1 FROM public.core_libraryresource WHERE id=NEW.document_id FOR UPDATE;
    stamp := public.intevia_clock_statement();
    IF NOT public.lib_document_listing_holder(NEW.document_id,NEW.actor_id,stamp)
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_LISTING_HOLDER' USING ERRCODE='23514'; END IF;
    IF NOT EXISTS (SELECT FROM public.lib_document_editions(NEW.document_id))
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_LISTING_UNPUBLISHED' USING ERRCODE='23514'; END IF;
    IF NEW.listed <> public.lib_document_off_list(NEW.document_id)
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_LISTING_STALE' USING ERRCODE='23514'; END IF;
    IF NOT NEW.listed AND public.lib_document_listing_use(NEW.document_id)='COURSE'
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_LISTING_COURSE' USING ERRCODE='23514'; END IF;
    IF NOT NEW.listed AND public.lib_document_listing_use(NEW.document_id)='LAW'
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_LISTING_LAW' USING ERRCODE='23514'; END IF;
    IF (NOT NEW.listed AND (NEW.reason !~ '[^[:space:]]' OR NEW.reason ~ '[\n\r]'))
       OR (NEW.listed AND NEW.reason<>'')
    THEN RAISE EXCEPTION 'LIBRARY_DOCUMENT_LISTING_REASON' USING ERRCODE='23514'; END IF;
    NEW.changed_at := stamp;
    RETURN NEW;
END $$;
CREATE TRIGGER lib_document_listing_input BEFORE INSERT ON public.core_librarydocumentlisting
FOR EACH ROW EXECUTE FUNCTION public.lib_document_listing_input();
CREATE TRIGGER lib_document_listing_immutable BEFORE UPDATE OR DELETE ON public.core_librarydocumentlisting
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER s015_lib_document_listing_no_truncate BEFORE TRUNCATE ON public.core_librarydocumentlisting
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0651_the_boards_voting_policy_is_sent")]
    operations = [
        migrations.CreateModel(
            name="LibraryDocumentListing",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("listed", models.BooleanField()),
                ("reason", models.CharField(max_length=200, blank=True)),
                ("changed_at", models.DateTimeField()),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.identity")),
                ("document", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="listing_steps", to="core.librarydocument")),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(RULES),
    ]
