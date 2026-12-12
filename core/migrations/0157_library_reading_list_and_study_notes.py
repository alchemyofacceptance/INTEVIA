"""Keep personal Reading Lists, pinned Study Notes and their private act history."""

import uuid

from django.db import migrations, models
from django.db.models import Q


GUARDS = """
COMMENT ON COLUMN public.core_readinglistentry.status_source IS
    'PERSON marks a deliberate personal organising choice. A hand-set Finished is never a research measure.';

-- Resolve the login bound for this write. The service scopes every read
-- and write to its authenticated owner, including reads of the act history.
CREATE FUNCTION public.library_private_actor() RETURNS bigint
LANGUAGE sql STABLE PARALLEL UNSAFE SET search_path = pg_catalog AS $$
    SELECT r.identity_id
      FROM public.core_identityresolution AS r
      JOIN public.auth_user AS u ON u.id = r.credential_link
      JOIN public.core_identity AS i ON i.id = r.identity_id
     WHERE u.is_active AND i.access_state = 'active'
       AND has_function_privilege(current_user, 'public.library_bind_personal_login(bigint)', 'EXECUTE')
       AND current_setting('intevia.library_personal_scope', true) =
           pg_current_xact_id_if_assigned()::text || ':' || r.credential_link::text
       AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered AS s
                        WHERE s.identity_id = r.identity_id)
$$;
REVOKE ALL ON FUNCTION public.library_private_actor() FROM PUBLIC;

-- P1b passes the verified request credential here, in the same atomic block
-- as the operation. A transaction boundary invalidates the scope, including
-- on a pooled connection. No caller-supplied note or owner chooses the login.
CREATE FUNCTION public.library_bind_personal_login(p_login bigint) RETURNS void
LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog AS $$
DECLARE
    scope_value text := pg_current_xact_id()::text || ':' || p_login::text;
    earlier text := current_setting('intevia.library_personal_scope', true);
BEGIN
    IF p_login IS NULL OR (split_part(earlier, ':', 1) = pg_current_xact_id()::text
                            AND earlier IS DISTINCT FROM scope_value) THEN
        RAISE EXCEPTION 'Use one signed-in person per personal Library transaction.' USING ERRCODE = '42501';
    END IF;
    PERFORM set_config('intevia.library_personal_scope',
                       scope_value, true);
    IF public.library_private_actor() IS NULL THEN
        RAISE EXCEPTION 'Personal Library access requires a current identity.' USING ERRCODE = '42501';
    END IF;
END
$$;
REVOKE ALL ON FUNCTION public.library_bind_personal_login(bigint) FROM PUBLIC;

CREATE FUNCTION public.library_guard_reading_entry() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    actor_id bigint := public.library_private_actor();
BEGIN
    IF actor_id IS NULL OR (TG_OP <> 'INSERT' AND OLD.owner_id IS DISTINCT FROM actor_id) THEN
        RAISE EXCEPTION 'This Reading List entry is unavailable.' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF NEW.owner_id IS DISTINCT FROM actor_id OR NEW.status_set_by_id IS DISTINCT FROM actor_id THEN
        RAISE EXCEPTION 'Only the owner can set this reading status.' USING ERRCODE = '42501';
    END IF;
    IF NEW.status_source <> 'PERSON' OR NEW.status NOT IN ('NOT_STARTED','READING','FINISHED') THEN
        RAISE EXCEPTION 'Choose a personal reading status.' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (
            SELECT FROM public.core_librarydocument AS d
              JOIN public.core_librarydocumentversion AS v ON v.document_id = d.resource_id
             WHERE d.document_key = NEW.document_id AND v.version_id = NEW.added_version_id
               AND public.lib_document_publication_number(v.version_id) IS NOT NULL
        ) THEN
            RAISE EXCEPTION 'A Reading List entry needs a published version of its document.' USING ERRCODE = '23514';
        END IF;
        NEW.added_at := public.intevia_clock_statement();
    ELSIF (NEW.entry_key, NEW.document_id, NEW.added_version_id, NEW.added_at)
          IS DISTINCT FROM (OLD.entry_key, OLD.document_id, OLD.added_version_id, OLD.added_at) THEN
        RAISE EXCEPTION 'The original Reading List entry cannot be rewritten.' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE FUNCTION public.library_guard_note_anchor() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.owner_id IS NULL OR NEW.owner_id IS DISTINCT FROM public.library_private_actor() THEN
        RAISE EXCEPTION 'Only the owner can create a Study Note.' USING ERRCODE = '42501';
    END IF;
    IF public.lib_document_publication_number(NEW.source_version_id) IS NULL THEN
        RAISE EXCEPTION 'A Study Note needs an exact published version.' USING ERRCODE = '23514';
    END IF;
    NEW.created_at := public.intevia_clock_statement();
    RETURN NEW;
END
$$;

CREATE FUNCTION public.library_guard_note_body() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    target uuid;
BEGIN
    IF TG_OP = 'DELETE' THEN target := OLD.note_id; ELSE target := NEW.note_id; END IF;
    PERFORM 1 FROM public.core_studynote AS n
     WHERE n.note_key = target AND n.owner_id = public.library_private_actor() FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'This Study Note is unavailable.' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF TG_OP = 'UPDATE' AND NEW.note_id IS DISTINCT FROM OLD.note_id THEN
        RAISE EXCEPTION 'A Study Note body cannot move to another note.' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'INSERT' AND EXISTS (
        SELECT FROM public.core_studynoteact AS a WHERE a.note_id = target AND a.action = 'CREATE'
    ) THEN
        RAISE EXCEPTION 'A removed Study Note cannot be restored.' USING ERRCODE = '23514';
    END IF;
    IF NEW.grammar <> 'simple Markdown 1' OR NEW.words !~ '[^[:space:]]' THEN
        RAISE EXCEPTION 'Enter Study Note text in simple Markdown 1.' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

-- The narrowly privileged trigger writes the act in the same statement as the
-- body change. It accepts no parameters and never puts body text in the act.
CREATE FUNCTION public.library_record_note_act() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target uuid;
    operation text;
    actor_id bigint := public.library_private_actor();
    version_key bigint;
    act_id uuid := gen_random_uuid();
    moment timestamptz := public.intevia_clock_statement();
    canonical text;
BEGIN
    IF TG_RELID <> 'public.core_studynotebody'::regclass THEN
        RAISE EXCEPTION 'Study Note acts require a body change.' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'DELETE' THEN
        target := OLD.note_id;
        operation := 'REMOVE';
    ELSIF TG_OP = 'INSERT' THEN
        target := NEW.note_id;
        operation := 'CREATE';
    ELSE
        IF (NEW.words, NEW.grammar) IS NOT DISTINCT FROM (OLD.words, OLD.grammar) THEN RETURN NULL; END IF;
        target := NEW.note_id;
        operation := 'EDIT';
    END IF;
    SELECT n.source_version_id INTO STRICT version_key FROM public.core_studynote AS n
     WHERE n.note_key = target AND n.owner_id = actor_id;
    canonical := concat_ws('|', 'study-note-act-v1', act_id, operation, target, actor_id, version_key,
                           to_char(moment AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'));
    INSERT INTO public.core_studynoteact (act_key, note_id, actor_id, action, recorded_at, fingerprint)
    VALUES (act_id, target, actor_id, operation, moment, encode(sha256(convert_to(canonical,'UTF8')), 'hex'));
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION public.library_record_note_act() FROM PUBLIC;

-- This check also runs under the database owner during local rehearsals.
CREATE FUNCTION public.library_guard_note_act_insert() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF pg_trigger_depth() <> 2
       OR current_user <> (SELECT pg_get_userbyid(c.relowner) FROM pg_class AS c WHERE c.oid = TG_RELID)
       OR NEW.actor_id IS DISTINCT FROM public.library_private_actor()
       OR NEW.action NOT IN ('CREATE','EDIT','REMOVE')
       OR NOT EXISTS (SELECT FROM public.core_studynote AS n
                       WHERE n.note_key = NEW.note_id AND n.owner_id = NEW.actor_id) THEN
        RAISE EXCEPTION 'Study Note acts require the owner’s recorded body change.' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END
$$;

CREATE FUNCTION public.library_require_note_creation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM public.core_studynoteact AS a
                    WHERE a.note_id = NEW.note_key AND a.actor_id = NEW.owner_id AND a.action = 'CREATE') THEN
        RAISE EXCEPTION 'A Study Note must be saved with its writing and creation act.' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END
$$;

REVOKE ALL ON FUNCTION public.library_guard_reading_entry(), public.library_guard_note_anchor(),
    public.library_guard_note_body(), public.library_guard_note_act_insert(),
    public.library_require_note_creation() FROM PUBLIC;

CREATE TRIGGER reading_list_entry_owner BEFORE INSERT OR UPDATE OR DELETE ON public.core_readinglistentry
FOR EACH ROW EXECUTE FUNCTION public.library_guard_reading_entry();
CREATE TRIGGER study_note_anchor_owner BEFORE INSERT ON public.core_studynote
FOR EACH ROW EXECUTE FUNCTION public.library_guard_note_anchor();
CREATE TRIGGER study_note_anchor_immutable BEFORE UPDATE OR DELETE ON public.core_studynote
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE CONSTRAINT TRIGGER study_note_creation_required AFTER INSERT ON public.core_studynote
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.library_require_note_creation();
CREATE TRIGGER study_note_body_owner BEFORE INSERT OR UPDATE OR DELETE ON public.core_studynotebody
FOR EACH ROW EXECUTE FUNCTION public.library_guard_note_body();
CREATE TRIGGER study_note_record_body_act AFTER INSERT OR UPDATE OR DELETE ON public.core_studynotebody
FOR EACH ROW EXECUTE FUNCTION public.library_record_note_act();
CREATE TRIGGER study_note_act_from_change BEFORE INSERT ON public.core_studynoteact
FOR EACH ROW EXECUTE FUNCTION public.library_guard_note_act_insert();
CREATE TRIGGER study_note_act_immutable BEFORE UPDATE OR DELETE ON public.core_studynoteact
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();

REVOKE ALL ON public.core_readinglistentry, public.core_studynote, public.core_studynotebody,
              public.core_studynoteact FROM PUBLIC;

CREATE TRIGGER reading_list_keep_entries BEFORE TRUNCATE ON public.core_readinglistentry
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER study_note_keep_anchors BEFORE TRUNCATE ON public.core_studynote
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER study_note_keep_bodies BEFORE TRUNCATE ON public.core_studynotebody
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER study_note_keep_acts BEFORE TRUNCATE ON public.core_studynoteact
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0156_library_publication_numbers")]
    operations = [
        migrations.CreateModel(
            name="ReadingListEntry",
            fields=[
                ("entry_key", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("owner", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("document", models.ForeignKey("core.librarydocument", to_field="document_key", on_delete=models.PROTECT)),
                ("added_version", models.ForeignKey("core.librarydocumentversion", on_delete=models.PROTECT, related_name="+")),
                ("added_at", models.DateTimeField(editable=False, db_default=models.Func(function="intevia_clock_statement", output_field=models.DateTimeField()))),
                ("status", models.CharField(max_length=16, choices=(("NOT_STARTED", "Not started"), ("READING", "Reading"), ("FINISHED", "Finished")), default="NOT_STARTED")),
                ("status_source", models.CharField(max_length=16, default="PERSON")),
                ("status_set_by", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
            ],
            options={
                "default_permissions": (),
                "constraints": [models.UniqueConstraint(fields=("owner", "document"), name="reading_list_owner_document")],
            },
        ),
        migrations.CreateModel(
            name="StudyNote",
            fields=[
                ("note_key", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("owner", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("source_version", models.ForeignKey("core.librarydocumentversion", on_delete=models.PROTECT, related_name="+")),
                ("created_at", models.DateTimeField(editable=False, db_default=models.Func(function="intevia_clock_statement", output_field=models.DateTimeField()))),
            ],
            options={"default_permissions": ()},
        ),
        migrations.CreateModel(
            name="StudyNoteBody",
            fields=[
                ("note", models.OneToOneField("core.studynote", primary_key=True, serialize=False, on_delete=models.PROTECT, related_name="body")),
                ("words", models.TextField()),
                ("grammar", models.CharField(max_length=64, default="simple Markdown 1")),
            ],
            options={"default_permissions": ()},
        ),
        migrations.CreateModel(
            name="StudyNoteAct",
            fields=[
                ("act_key", models.UUIDField(primary_key=True, serialize=False, editable=False)),
                ("note", models.ForeignKey("core.studynote", on_delete=models.PROTECT, related_name="acts")),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("action", models.CharField(max_length=8)),
                ("recorded_at", models.DateTimeField(editable=False)),
                ("fingerprint", models.CharField(max_length=64, editable=False)),
            ],
            options={
                "default_permissions": (),
                "constraints": [models.UniqueConstraint(fields=("note", "action"), condition=Q(action__in=("CREATE", "REMOVE")), name="study_note_single_create_remove")],
            },
        ),
        migrations.RunSQL(GUARDS),
    ]
