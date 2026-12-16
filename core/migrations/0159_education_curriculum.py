"""Bind Courses to ordered, Circle-owned Curriculum revisions with exact draft erasure receipts."""

import uuid

from django.db import migrations, models


GUARDS = """
CREATE FUNCTION public.edu_check_curriculum_revision() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    free_anchor boolean;
    previous_owner bigint;
BEGIN
    SELECT c.free_slot INTO free_anchor
      FROM public.core_curriculum c JOIN public.core_circle o ON o.parent_organism_id = c.organisation_id
     WHERE c.id = NEW.curriculum_id AND o.id = NEW.owner_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Curriculum owner must belong to its organisation'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_owner_scope';
    END IF;
    IF NEW.number = 1 THEN
        IF NEW.predecessor_id IS NOT NULL OR (free_anchor AND NEW.course_count = 0) THEN
            RAISE EXCEPTION 'Invalid initial Curriculum revision'
                USING ERRCODE = '23514', CONSTRAINT = 'edu_initial_revision';
        END IF;
        previous_owner := NEW.owner_id;
    ELSE
        SELECT v.owner_id INTO previous_owner FROM public.core_curriculumversion v
         WHERE v.id = NEW.predecessor_id AND v.curriculum_id = NEW.curriculum_id
           AND v.number = NEW.number - 1;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Wrong Curriculum predecessor'
                USING ERRCODE = '23514', CONSTRAINT = 'edu_revision_chain';
        END IF;
    END IF;
    IF (previous_owner <> NEW.owner_id AND
            (public.text_is_blank(NEW.succession_reference) OR public.text_is_blank(NEW.reason)))
       OR (previous_owner = NEW.owner_id AND NEW.succession_reference <> '') THEN
        RAISE EXCEPTION 'A change of Circle requires a settings decision and reason'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_owner_succession';
    END IF;
    IF public.text_is_blank(NEW.authority_reference) OR NEW.request_reference !~ '[^[:space:]]'
       OR NEW.idempotency_key !~ '[^[:space:]]' OR NEW.lineage_reference !~ '[^[:space:]]' THEN
        RAISE EXCEPTION 'Missing Curriculum evidence'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_revision_evidence';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER edu_revision_input BEFORE INSERT ON public.core_curriculumversion
FOR EACH ROW EXECUTE FUNCTION public.edu_check_curriculum_revision();

CREATE FUNCTION public.edu_check_course_position() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.core_curriculumversion target
        JOIN public.core_courseplacement placement ON placement.id = NEW.placement_id
        JOIN public.core_curriculumversion origin ON origin.id = placement.introduced_in_id
        WHERE target.id = NEW.revision_id AND target.curriculum_id = origin.curriculum_id
          AND NEW.position <= target.course_count
          AND (origin.id = target.id OR EXISTS (
              SELECT 1 FROM public.core_curriculumcourse prev
              WHERE prev.revision_id = target.predecessor_id AND prev.placement_id = placement.id
          ))
          AND NOT EXISTS (SELECT 1 FROM public.core_courseremoval r
                          WHERE r.placement_id = placement.id AND r.revision_id = target.id)
    ) THEN
        RAISE EXCEPTION 'Course outside this Curriculum revision'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_course_position_scope';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER edu_position_input BEFORE INSERT ON public.core_curriculumcourse
FOR EACH ROW EXECUTE FUNCTION public.edu_check_course_position();

CREATE FUNCTION public.edu_check_version_detail() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    -- Course row first, then its version: the one lock order (Gemini G2-1, capture AJ).
    PERFORM 1 FROM public.core_course c JOIN public.core_courseversion v ON v.course_id = c.id
     WHERE v.id = NEW.version_id FOR UPDATE OF c;
    PERFORM 1 FROM public.core_courseversion WHERE id = NEW.version_id FOR UPDATE;
    IF NOT EXISTS (
        SELECT 1 FROM public.core_courseversion v
        JOIN public.core_courseplacement p ON p.course_id = v.course_id
        WHERE v.id = NEW.version_id AND p.id = NEW.placement_id
          AND NOT EXISTS (SELECT 1 FROM public.core_courseversiondisposition d WHERE d.version_id = v.id)
    ) THEN
        RAISE EXCEPTION 'Course detail belongs to another placement'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_detail_scope';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER edu_detail_input BEFORE INSERT ON public.core_courseversiondetail
FOR EACH ROW EXECUTE FUNCTION public.edu_check_version_detail();

CREATE FUNCTION public.edu_check_curriculum_commit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    prior_count integer;
BEGIN
    IF TG_TABLE_NAME = 'core_curriculum' THEN
        IF NOT EXISTS (SELECT 1 FROM public.core_curriculumversion v
                       WHERE v.curriculum_id = NEW.id AND v.number = 1) THEN
            RAISE EXCEPTION 'Curriculum must start with an owned revision'
                USING ERRCODE = '23514', CONSTRAINT = 'edu_anchor_complete';
        END IF;
    ELSIF TG_TABLE_NAME = 'core_courseplacement' THEN
        -- Lock the Course row so a concurrent first version 2 serialises with this check (Gemini G2-3 (b), capture AJ).
        PERFORM 1 FROM public.core_course WHERE id = NEW.course_id FOR UPDATE;
        IF NOT EXISTS (
            SELECT 1 FROM public.core_curriculumcourse e
            JOIN public.core_curriculumversion r ON r.id = e.revision_id
            JOIN public.core_courseversion v ON v.course_id = NEW.course_id AND v.version_number = 1
            JOIN public.core_courseversiondetail d ON d.version_id = v.id AND d.placement_id = NEW.id
            WHERE e.placement_id = NEW.id AND e.revision_id = NEW.introduced_in_id
              AND r.actor_id = v.actor_id AND r.request_reference = v.request_reference
        ) THEN
            RAISE EXCEPTION 'Placement needs its founding revision, entry and Course definition'
                USING ERRCODE = '23514', CONSTRAINT = 'edu_placement_complete';
        END IF;
        -- A Course is placed at its first save only (ruling N1; Gemini U6, capture AI): an existing
        -- Course with a later version cannot be placed, so no placed version escapes its detail check.
        IF EXISTS (SELECT 1 FROM public.core_courseversion v
                   WHERE v.course_id = NEW.course_id AND v.version_number > 1) THEN
            RAISE EXCEPTION 'Only a Course at its first version can be placed'
                USING ERRCODE = '23514', CONSTRAINT = 'edu_placement_complete';
        END IF;
    ELSE
        SELECT v.course_count INTO prior_count FROM public.core_curriculumversion v
         WHERE v.id = NEW.predecessor_id;
        IF NEW.course_count <> (SELECT count(*) FROM public.core_curriculumcourse e
                                 WHERE e.revision_id = NEW.id)
           OR NEW.course_count <> coalesce(prior_count, 0) +
                (SELECT count(*) FROM public.core_courseplacement p WHERE p.introduced_in_id = NEW.id)
                - (SELECT count(*) FROM public.core_courseremoval r WHERE r.revision_id = NEW.id) THEN
            RAISE EXCEPTION 'Incomplete Curriculum order'
                USING ERRCODE = '23514', CONSTRAINT = 'edu_order_complete';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER edu_anchor_complete AFTER INSERT ON public.core_curriculum
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.edu_check_curriculum_commit();
CREATE CONSTRAINT TRIGGER edu_order_complete AFTER INSERT ON public.core_curriculumversion
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.edu_check_curriculum_commit();
CREATE CONSTRAINT TRIGGER edu_placement_complete AFTER INSERT ON public.core_courseplacement
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.edu_check_curriculum_commit();

-- The original version keeps its immutable chain fields. The one-to-one decision
-- is the exclusion point even for two concurrent first inserts.
CREATE FUNCTION public.edu_lock_disposition() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    PERFORM 1 FROM public.core_course c JOIN public.core_courseversion v ON v.course_id = c.id
     JOIN public.core_courseplacement p ON p.course_id = c.id
     WHERE v.id = NEW.version_id FOR UPDATE OF c;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Only placed versions take a decision'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_disposition_placed';
    END IF;
    PERFORM 1 FROM public.core_courseversion WHERE id = NEW.version_id FOR UPDATE;
    IF EXISTS (SELECT 1 FROM public.core_courseversiondisposition WHERE version_id = NEW.version_id) THEN
        RAISE EXCEPTION 'Version already retained or erased'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_disposition_final';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.core_courseversiondetail d
                   WHERE d.version_id = NEW.version_id AND d.payload_fingerprint = NEW.detail_fingerprint) THEN
        RAISE EXCEPTION 'Version detail commitment does not match'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_disposition_detail';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER edu_lock_decision BEFORE INSERT ON public.core_courseversiondisposition
FOR EACH ROW EXECUTE FUNCTION public.edu_lock_disposition();

CREATE FUNCTION public.edu_guard_definition() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM 1 FROM public.core_course c JOIN public.core_courseplacement p ON p.course_id = c.id
         WHERE c.id = NEW.course_id FOR UPDATE OF c;
        IF FOUND AND EXISTS (SELECT 1 FROM public.core_courseplacement p
                JOIN public.core_courseremoval r ON r.placement_id = p.id WHERE p.course_id = NEW.course_id) THEN
            RAISE EXCEPTION 'This Course has left the Curriculum'
                USING ERRCODE = '23514', CONSTRAINT = 'edu_course_removed';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.course_id IS DISTINCT FROM OLD.course_id AND EXISTS (
        SELECT 1 FROM public.core_courseplacement WHERE course_id = NEW.course_id
    ) THEN
        RAISE EXCEPTION 'Cannot move an existing definition into a placed Course'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_definition_fixed';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.core_courseplacement WHERE course_id = OLD.course_id) THEN
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.course_name = '' AND NEW.course_description = ''
       AND NEW.course_learning_objectives = '' AND NEW.definition_basis_reference = ''
       AND to_jsonb(NEW) = (to_jsonb(OLD) || jsonb_build_object(
           'course_name', '', 'course_description', '', 'course_learning_objectives', '',
           'definition_basis_reference', ''))
       AND EXISTS (SELECT 1 FROM public.core_courseversiondisposition
                   WHERE version_id = OLD.id AND kind = 'ERASE') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Placed definitions change only by recorded erasure'
        USING ERRCODE = '23514', CONSTRAINT = 'edu_definition_fixed';
END;
$$;
CREATE TRIGGER edu_definition_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_courseversion
FOR EACH ROW EXECUTE FUNCTION public.edu_guard_definition();

CREATE FUNCTION public.edu_guard_detail_delete() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.core_courseversiondisposition
                   WHERE version_id = OLD.version_id AND kind = 'ERASE') THEN
        RAISE EXCEPTION 'Detail requires an erasure receipt'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_detail_fixed';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER edu_detail_delete BEFORE DELETE ON public.core_courseversiondetail
FOR EACH ROW EXECUTE FUNCTION public.edu_guard_detail_delete();

CREATE FUNCTION public.edu_erase_definition() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    UPDATE public.core_courseversion SET course_name = '', course_description = '',
           course_learning_objectives = '', definition_basis_reference = '' WHERE id = NEW.version_id;
    DELETE FROM public.core_courseversiondetail WHERE version_id = NEW.version_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Missing detail at erasure'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_disposition_detail';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER edu_erase AFTER INSERT ON public.core_courseversiondisposition
FOR EACH ROW WHEN (NEW.kind = 'ERASE') EXECUTE FUNCTION public.edu_erase_definition();

CREATE FUNCTION public.edu_check_removal() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    target bigint;
BEGIN
    SELECT c.id INTO target FROM public.core_courseplacement p
      JOIN public.core_course c ON c.id = p.course_id
      JOIN public.core_curriculumcourse old_entry ON old_entry.placement_id = p.id
      JOIN public.core_curriculumversion r ON r.predecessor_id = old_entry.revision_id
     WHERE p.id = NEW.placement_id AND r.id = NEW.revision_id FOR UPDATE OF c;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM public.core_curriculumcourse
                             WHERE revision_id = NEW.revision_id AND placement_id = NEW.placement_id) THEN
        RAISE EXCEPTION 'Removal must leave the preceding order at its next revision'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_removal_scope';
    END IF;
    PERFORM 1 FROM public.core_courseversion WHERE course_id = target ORDER BY id FOR UPDATE;
    IF EXISTS (SELECT 1 FROM public.core_courseversion v
               JOIN public.core_courseversiondisposition d ON d.version_id = v.id
               WHERE v.course_id = target AND d.kind = 'RETAIN') THEN
        RAISE EXCEPTION 'Retained version prevents removal'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_removal_retained';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER edu_removal_input BEFORE INSERT ON public.core_courseremoval
FOR EACH ROW EXECUTE FUNCTION public.edu_check_removal();

CREATE FUNCTION public.edu_remove_drafts() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    INSERT INTO public.core_courseversiondisposition
        (version_id, kind, actor_id, occurred_at, reference, detail_fingerprint)
    SELECT v.id, 'ERASE', r.actor_id, r.occurred_at, gen_random_uuid(), detail.payload_fingerprint
      FROM public.core_courseplacement p JOIN public.core_courseversion v ON v.course_id = p.course_id
      JOIN public.core_courseversiondetail detail ON detail.version_id = v.id
      JOIN public.core_curriculumversion r ON r.id = NEW.revision_id
     WHERE p.id = NEW.placement_id ORDER BY v.id;
    IF EXISTS (SELECT 1 FROM public.core_courseplacement p
               JOIN public.core_courseversion v ON v.course_id = p.course_id
               WHERE p.id = NEW.placement_id AND NOT EXISTS (
                    SELECT 1 FROM public.core_courseversiondisposition d
                    WHERE d.version_id = v.id AND d.kind = 'ERASE')) THEN
        RAISE EXCEPTION 'Every removed definition must have an erasure receipt'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_removal_incomplete';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER edu_remove_drafts AFTER INSERT ON public.core_courseremoval
FOR EACH ROW EXECUTE FUNCTION public.edu_remove_drafts();

-- A later placed Course version commits with its detail or its erasure receipt, so every placed
-- version can be retained or erased (Fable P3a v1.3 S1, capture AE). The founding version 1 is
-- held by edu_placement_complete, which names that case.
CREATE FUNCTION public.edu_check_placed_version_detail() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    -- Lock the Course row so this check and a concurrent placement serialise (Gemini G2-3 (b), capture AJ).
    PERFORM 1 FROM public.core_course WHERE id = NEW.course_id FOR UPDATE;
    IF NEW.version_number > 1
       AND EXISTS (SELECT 1 FROM public.core_courseplacement p WHERE p.course_id = NEW.course_id)
       AND NOT EXISTS (SELECT 1 FROM public.core_courseversiondetail d WHERE d.version_id = NEW.id)
       AND NOT EXISTS (SELECT 1 FROM public.core_courseversiondisposition d
                       WHERE d.version_id = NEW.id AND d.kind = 'ERASE') THEN
        RAISE EXCEPTION 'A placed Course version needs its detail'
            USING ERRCODE = '23514', CONSTRAINT = 'edu_version_detail_complete';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER edu_version_detail_complete AFTER INSERT ON public.core_courseversion
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.edu_check_placed_version_detail();

CREATE TRIGGER edu_keep_rows BEFORE UPDATE OR DELETE ON public.core_curriculum
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER edu_keep_history BEFORE TRUNCATE ON public.core_curriculum
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER edu_keep_rows BEFORE UPDATE OR DELETE ON public.core_curriculumversion
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER edu_keep_history BEFORE TRUNCATE ON public.core_curriculumversion
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER edu_keep_rows BEFORE UPDATE OR DELETE ON public.core_courseplacement
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER edu_keep_history BEFORE TRUNCATE ON public.core_courseplacement
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER edu_keep_rows BEFORE UPDATE OR DELETE ON public.core_curriculumcourse
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER edu_keep_history BEFORE TRUNCATE ON public.core_curriculumcourse
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER edu_keep_rows BEFORE UPDATE ON public.core_courseversiondetail
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER edu_keep_history BEFORE TRUNCATE ON public.core_courseversiondetail
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER edu_keep_rows BEFORE UPDATE OR DELETE ON public.core_courseversiondisposition
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER edu_keep_history BEFORE TRUNCATE ON public.core_courseversiondisposition
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER edu_keep_rows BEFORE UPDATE OR DELETE ON public.core_courseremoval
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER edu_keep_history BEFORE TRUNCATE ON public.core_courseremoval
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0158_se_entitlement_election_shape")]
    operations = [
        migrations.CreateModel(
            name="Curriculum",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("curriculum_uuid", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("organisation", models.ForeignKey("core.livingorganism", on_delete=models.PROTECT, related_name="+")),
                ("free_slot", models.BooleanField()),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("organisation",), condition=models.Q(free_slot=True), name="edu_free_anchor_uniq"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CurriculumVersion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("curriculum", models.ForeignKey("core.curriculum", on_delete=models.PROTECT, related_name="versions")),
                ("number", models.PositiveIntegerField()),
                ("predecessor", models.ForeignKey("core.curriculumversion", on_delete=models.PROTECT, related_name="+", null=True, blank=True)),
                ("owner", models.ForeignKey("core.circle", on_delete=models.PROTECT, related_name="+")),
                ("name", models.TextField()),
                ("description", models.TextField(blank=True)),
                ("course_count", models.PositiveIntegerField()),
                ("succession_reference", models.TextField(blank=True, default="")),
                ("reason", models.TextField(blank=True, default="")),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("composer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True)),
                ("actor_access_epoch", models.PositiveBigIntegerField()),
                ("authority_reference", models.TextField()),
                ("request_reference", models.CharField(max_length=128)),
                ("idempotency_key", models.CharField(max_length=120)),
                ("payload_fingerprint", models.CharField(max_length=64)),
                ("lineage_reference", models.TextField(unique=True)),
                ("occurred_at", models.DateTimeField()),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("curriculum", "number"), name="edu_revision_uniq"),
                    models.UniqueConstraint(fields=("actor", "idempotency_key"), name="edu_revision_retry_uniq"),
                    models.CheckConstraint(condition=models.Q(number__gte=1), name="edu_revision_positive"),
                    models.CheckConstraint(condition=models.Q(name__regex=r"\S"), name="edu_revision_name"),
                    models.CheckConstraint(condition=models.Q(payload_fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_revision_digest"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CoursePlacement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("course", models.ForeignKey("core.course", on_delete=models.PROTECT, related_name="+", db_index=False)),
                ("introduced_in", models.ForeignKey("core.curriculumversion", on_delete=models.PROTECT, related_name="additions")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("course",), name="edu_placement_course_uniq"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CurriculumCourse",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.ForeignKey("core.curriculumversion", on_delete=models.PROTECT, related_name="entries")),
                ("placement", models.ForeignKey("core.courseplacement", on_delete=models.PROTECT, related_name="+")),
                ("position", models.PositiveIntegerField()),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(condition=models.Q(position__gte=1), name="edu_position_positive"),
                    models.UniqueConstraint(fields=("revision", "position"), name="edu_position_uniq"),
                    models.UniqueConstraint(fields=("revision", "placement"), name="edu_member_uniq"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseVersionDetail",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.OneToOneField("core.courseversion", on_delete=models.PROTECT, related_name="detail")),
                ("placement", models.ForeignKey("core.courseplacement", on_delete=models.PROTECT, related_name="details")),
                ("educator", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True)),
                ("audience", models.TextField(blank=True)),
                ("grammar", models.CharField(max_length=64, default="simple Markdown 1")),
                ("evaluation_purpose", models.CharField(max_length=8, default="Feedback")),
                ("payload_fingerprint", models.CharField(max_length=64)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(condition=models.Q(grammar="simple Markdown 1"), name="edu_detail_grammar"),
                    models.CheckConstraint(condition=models.Q(evaluation_purpose="Feedback"), name="edu_detail_feedback"),
                    models.CheckConstraint(condition=models.Q(payload_fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_detail_digest"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseVersionDisposition",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.OneToOneField("core.courseversion", on_delete=models.PROTECT, related_name="disposition")),
                ("kind", models.CharField(max_length=8)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("occurred_at", models.DateTimeField()),
                ("reference", models.UUIDField(default=uuid.uuid4, unique=True, editable=False)),
                ("detail_fingerprint", models.CharField(max_length=64)),
                ("erasure_key", models.CharField(max_length=120, null=True)),
                ("erasure_digest", models.CharField(max_length=64, null=True)),
                ("erasure_authority", models.TextField(null=True)),
                ("erasure_reason", models.TextField(null=True)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(condition=models.Q(kind__in=("RETAIN", "ERASE")), name="edu_disposition_kind"),
                    models.UniqueConstraint(fields=("actor", "erasure_key"), name="edu_erasure_retry"),
                    models.CheckConstraint(
                        condition=models.Q(erasure_key__isnull=True, erasure_digest__isnull=True,
                                    erasure_authority__isnull=True, erasure_reason__isnull=True)
                        | models.Q(kind="ERASE", erasure_key__isnull=False, erasure_digest__isnull=False,
                            erasure_reason__isnull=False, erasure_authority__isnull=False,
                            erasure_key__regex=r"\S", erasure_digest__regex=r"^[0-9a-f]{64}$")
                              & ~models.Func("erasure_reason", function="public.text_is_blank",
                                             output_field=models.BooleanField())
                              & ~models.Func("erasure_authority", function="public.text_is_blank",
                                             output_field=models.BooleanField()),
                        name="edu_erasure_evidence",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseRemoval",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("placement", models.OneToOneField("core.courseplacement", on_delete=models.PROTECT, related_name="removal")),
                ("revision", models.ForeignKey("core.curriculumversion", on_delete=models.PROTECT, related_name="removals")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                ],
            },
        ),
        migrations.RunSQL(GUARDS),
    ]
