"""Protect Session history, Collection revisions and complete releases with exact retention."""

import uuid

from django.db import migrations, models


GUARDS = """
CREATE FUNCTION public.ses_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    last_act public.core_sessionact%ROWTYPE;
    bound public.core_sessionact%ROWTYPE;
    removal_id bigint;
BEGIN
    PERFORM 1 FROM public.core_course c JOIN public.core_courseplacement p ON c.id=p.course_id
      JOIN public.core_coursesession s ON s.placement_id=p.id WHERE s.id=NEW.session_id FOR UPDATE OF c;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unknown placed Session' USING ERRCODE='23514', CONSTRAINT='ses_placed';
    END IF;
    PERFORM 1 FROM public.core_coursesession WHERE id=NEW.session_id FOR UPDATE;
    SELECT r.id INTO removal_id FROM public.core_coursesession s
      JOIN public.core_courseremoval r ON s.placement_id=r.placement_id WHERE s.id=NEW.session_id;
    IF removal_id IS NOT NULL AND NEW.kind <> 'ERASE' THEN
        RAISE EXCEPTION 'Course removed' USING ERRCODE='23514', CONSTRAINT='ses_removed';
    END IF;
    SELECT * INTO last_act FROM public.core_sessionact WHERE session_id=NEW.session_id
     ORDER BY sequence DESC LIMIT 1;
    IF NEW.sequence <> coalesce(last_act.sequence,0)+1 OR NEW.previous_id IS DISTINCT FROM last_act.id
       OR NEW.occurred_at < last_act.occurred_at OR public.text_is_blank(NEW.authority)
       OR public.text_is_blank(NEW.reason) THEN
        RAISE EXCEPTION 'Stale or incomplete Session act' USING ERRCODE='23514', CONSTRAINT='ses_head';
    END IF;
    IF NEW.kind='SAVE' THEN
        SELECT * INTO bound FROM public.core_sessionact WHERE session_id=NEW.session_id AND kind='SAVE'
         ORDER BY version_number DESC LIMIT 1;
        IF NEW.version_number<>coalesce(bound.version_number,0)+1 OR NEW.target_id IS DISTINCT FROM bound.id
           OR NEW.grammar<>'simple Markdown 1' OR NEW.credit_count=0
           OR (NEW.source_release IS NULL) <> (NEW.permission_reference='')
           OR (NEW.source_release IS NOT NULL AND public.text_is_blank(NEW.permission_reference)) THEN
            RAISE EXCEPTION 'Wrong Session version' USING ERRCODE='23514', CONSTRAINT='ses_version';
        END IF;
    ELSE
        SELECT * INTO bound FROM public.core_sessionact WHERE id=NEW.target_id AND session_id=NEW.session_id
          AND kind='SAVE' AND version_number=NEW.version_number FOR UPDATE;
        IF NOT FOUND OR NEW.kind NOT IN ('RETAIN','ERASE')
           OR NEW.credit_count<>0 OR NEW.source_bytes<>0 OR NEW.grammar<>''
           OR NEW.source_release IS NOT NULL OR NEW.permission_reference<>'' THEN
            RAISE EXCEPTION 'Invalid exact target' USING ERRCODE='23514', CONSTRAINT='ses_target';
        END IF;
        IF NEW.kind IN ('RETAIN','ERASE') AND EXISTS (
            SELECT 1 FROM public.core_sessionact WHERE target_id=bound.id AND kind IN ('RETAIN','ERASE')
        ) THEN
            RAISE EXCEPTION 'Already retained or erased' USING ERRCODE='23514', CONSTRAINT='ses_final';
        END IF;
        IF NEW.kind IN ('RETAIN','ERASE') AND NOT EXISTS (
            SELECT 1 FROM public.core_sessionbody WHERE version_id=bound.id
        ) THEN
            RAISE EXCEPTION 'No Session body' USING ERRCODE='23514', CONSTRAINT='ses_missing_body';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER ses_input BEFORE INSERT ON public.core_sessionact
FOR EACH ROW EXECUTE FUNCTION public.ses_input();

CREATE FUNCTION public.ses_content() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    ver public.core_sessionact%ROWTYPE;
BEGIN
    IF TG_OP='DELETE' THEN
        IF EXISTS (SELECT 1 FROM public.core_sessionact WHERE target_id=OLD.version_id AND kind='ERASE') THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Receipt required' USING ERRCODE='23514', CONSTRAINT='ses_body_fixed';
    END IF;
    SELECT * INTO ver FROM public.core_sessionact WHERE id=NEW.version_id AND kind='SAVE' FOR UPDATE;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM public.core_sessionact WHERE target_id=NEW.version_id AND kind='ERASE') THEN
        RAISE EXCEPTION 'Content needs a live version' USING ERRCODE='23514', CONSTRAINT='ses_live';
    END IF;
    IF EXISTS (SELECT 1 FROM public.core_coursesession s
                 JOIN public.core_courseremoval r ON r.placement_id=s.placement_id
                WHERE s.id=ver.session_id) THEN
        RAISE EXCEPTION 'Course removed' USING ERRCODE='23514', CONSTRAINT='ses_removed';
    END IF;
    IF TG_TABLE_NAME='core_sessionbody' THEN
        IF NEW.title !~ '[^[:space:]]' OR NEW.objective !~ '[^[:space:]]'
           OR NEW.teaching_text !~ '[^[:space:]]' OR NEW.evidence_expected !~ '[^[:space:]]'
           OR ver.source_bytes <> octet_length(convert_to(NEW.title || NEW.objective || NEW.teaching_text
               || NEW.sequence_context || NEW.materials || NEW.source_references || NEW.evidence_expected,'UTF8')) THEN
            RAISE EXCEPTION 'Incomplete source or wrong byte count' USING ERRCODE='23514', CONSTRAINT='ses_source';
        END IF;
    ELSE
        IF (SELECT count(*) FROM public.core_sessioncredit WHERE version_id=ver.id)>=ver.credit_count
           OR (NEW.survives AND NEW.evidence<>'') OR (NOT NEW.survives AND public.text_is_blank(NEW.evidence)) THEN
            RAISE EXCEPTION 'Invalid contribution record' USING ERRCODE='23514', CONSTRAINT='ses_credit';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER ses_body BEFORE INSERT OR DELETE ON public.core_sessionbody
FOR EACH ROW EXECUTE FUNCTION public.ses_content();
CREATE TRIGGER ses_credit BEFORE INSERT ON public.core_sessioncredit
FOR EACH ROW EXECUTE FUNCTION public.ses_content();

CREATE FUNCTION public.ses_complete() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='core_coursesession' THEN
        IF NOT EXISTS (SELECT 1 FROM public.core_sessionact WHERE session_id=NEW.id AND kind='SAVE') THEN
            RAISE EXCEPTION 'Session has no version' USING ERRCODE='23514', CONSTRAINT='ses_empty';
        END IF;
    ELSIF NEW.kind='SAVE' THEN
        IF NOT EXISTS (SELECT 1 FROM public.core_sessionbody WHERE version_id=NEW.id)
           AND NOT EXISTS (SELECT 1 FROM public.core_sessionact WHERE target_id=NEW.id AND kind='ERASE') THEN
            RAISE EXCEPTION 'Missing Session content' USING ERRCODE='23514', CONSTRAINT='ses_incomplete';
        END IF;
        IF (SELECT count(*) FROM public.core_sessioncredit WHERE version_id=NEW.id)<>NEW.credit_count
           OR NOT EXISTS (SELECT 1 FROM public.core_sessioncredit WHERE version_id=NEW.id AND survives) THEN
            RAISE EXCEPTION 'Incomplete author set' USING ERRCODE='23514', CONSTRAINT='ses_authors';
        END IF;
        IF EXISTS (
            WITH prior_people AS (
                SELECT c.person_id FROM public.core_sessioncredit c
                 WHERE c.version_id=NEW.target_id AND c.survives
            )
            SELECT 1 FROM prior_people p WHERE NOT EXISTS (
                SELECT 1 FROM public.core_sessioncredit c WHERE c.version_id=NEW.id AND c.person_id=p.person_id)
            UNION ALL
            SELECT 1 FROM public.core_sessioncredit c WHERE c.version_id=NEW.id AND NOT c.survives
              AND NOT EXISTS (SELECT 1 FROM prior_people p WHERE p.person_id=c.person_id)
        ) THEN
            RAISE EXCEPTION 'Missing credit or unsupported none-survives statement'
                USING ERRCODE='23514', CONSTRAINT='ses_continuity';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER ses_anchor AFTER INSERT ON public.core_coursesession
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.ses_complete();
CREATE CONSTRAINT TRIGGER ses_complete AFTER INSERT ON public.core_sessionact
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.ses_complete();

CREATE FUNCTION public.ses_erase() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    DELETE FROM public.core_sessionbody WHERE version_id=NEW.target_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Missing draft' USING ERRCODE='23514', CONSTRAINT='ses_missing_body';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER ses_erase AFTER INSERT ON public.core_sessionact
FOR EACH ROW WHEN (NEW.kind='ERASE') EXECUTE FUNCTION public.ses_erase();

-- 0159 already locks the Course before recording removal.
CREATE FUNCTION public.ses_remove_course() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    item record;
    head_row public.core_sessionact%ROWTYPE;
    rev public.core_curriculumversion%ROWTYPE;
BEGIN
    SELECT * INTO STRICT rev FROM public.core_curriculumversion WHERE id=NEW.revision_id;
    IF EXISTS (SELECT 1 FROM public.core_coursesession s JOIN public.core_sessionact a ON a.session_id=s.id
                WHERE s.placement_id=NEW.placement_id AND a.kind='RETAIN') THEN
        RAISE EXCEPTION 'Retained Session' USING ERRCODE='23514', CONSTRAINT='ses_retained_course';
    END IF;
    FOR item IN SELECT a.* FROM public.core_coursesession s JOIN public.core_sessionact a ON a.session_id=s.id
        JOIN public.core_sessionbody b ON b.version_id=a.id
        WHERE s.placement_id=NEW.placement_id ORDER BY s.id,a.version_number
    LOOP
        SELECT * INTO STRICT head_row FROM public.core_sessionact WHERE session_id=item.session_id
         ORDER BY sequence DESC LIMIT 1;
        INSERT INTO public.core_sessionact
            (session_id,sequence,previous_id,kind,version_number,target_id,reference,request,
             fingerprint,actor_id,composer_id,enterer_id,authority,reason,occurred_at,credit_count,
             source_bytes,grammar,permission_reference)
        VALUES (item.session_id,head_row.sequence+1,head_row.id,'ERASE',item.version_number,item.id,
                gen_random_uuid(),gen_random_uuid(),
                encode(sha256(convert_to(rev.payload_fingerprint || ':' || item.reference::text,'UTF8')),'hex'),
                rev.actor_id,rev.composer_id,rev.enterer_id,rev.authority_reference,
                'Course removal ' || NEW.id::text,rev.occurred_at,0,0,'','');
    END LOOP;
    RETURN NULL;
END;
$$;
CREATE TRIGGER ses_remove_course AFTER INSERT ON public.core_courseremoval
FOR EACH ROW EXECUTE FUNCTION public.ses_remove_course();

CREATE FUNCTION public.edu_clear_office(p_placement bigint,p_actor bigint,p_cut timestamptz)
RETURNS uuid LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    WITH owner_place AS (
        SELECT c.id, c.circle_uuid, c.parent_organism_id AS lo
        FROM public.core_courseplacement p
        JOIN public.core_curriculumversion origin ON origin.id=p.introduced_in_id
        JOIN LATERAL (
            SELECT v.id, v.owner_id FROM public.core_curriculumversion v
            WHERE v.curriculum_id=origin.curriculum_id ORDER BY v.number DESC LIMIT 1
        ) current_head ON true
        JOIN public.core_curriculumcourse e ON e.revision_id=current_head.id AND e.placement_id=p.id
        JOIN public.core_circle c ON c.id=current_head.owner_id
        WHERE p.id=p_placement
    )
    SELECT o.circle_uuid FROM owner_place o
    CROSS JOIN LATERAL (SELECT public.disc_office(o.lo,o.id,p_actor,p_cut) AS proof) office
    WHERE public.disc_member_state(o.lo,p_actor,p_cut)='ACTIVE'
      AND public.disc_audience(o.lo,o.id,p_actor,'MEMBERS',p_cut)
      AND office.proof->>'route'='CIRCLE_COORDINATOR'
      AND office.proof->>'circle'=o.circle_uuid::text
$$;

CREATE FUNCTION public.edu_bundle_head() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    prev_row record;
    course_pk bigint;
    collection_head bigint;
BEGIN
    SELECT c.id INTO course_pk FROM public.core_course c
      JOIN public.core_courseplacement p ON p.course_id=c.id
     WHERE p.id=NEW.placement_id FOR UPDATE OF c;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM public.core_courseremoval WHERE placement_id=NEW.placement_id) THEN
        RAISE EXCEPTION 'No live placement' USING ERRCODE='23514', CONSTRAINT='edu_bundle_placement';
    END IF;
    IF TG_TABLE_NAME='core_courserelease' THEN
        IF NEW.size=0 OR NOT EXISTS (SELECT 1 FROM public.core_coursecollectionrevision
                                      WHERE id=NEW.collection_id AND placement_id=NEW.placement_id) THEN
            RAISE EXCEPTION 'A release needs Sessions and its own Collection'
                USING ERRCODE='23514', CONSTRAINT='edu_rel_scope';
        END IF;
        SELECT id INTO collection_head FROM public.core_coursecollectionrevision
         WHERE placement_id=NEW.placement_id ORDER BY number DESC LIMIT 1 FOR UPDATE;
        IF collection_head IS DISTINCT FROM NEW.collection_id THEN
            RAISE EXCEPTION 'Release requires the latest Collection revision'
                USING ERRCODE='23514', CONSTRAINT='edu_rel_latest';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM public.core_courseversion v
            JOIN public.core_courseversiondisposition d ON d.version_id=v.id
            JOIN public.core_courseversiondetail x ON x.version_id=v.id AND x.placement_id=NEW.placement_id
            WHERE v.id=NEW.definition_id AND v.course_id=course_pk AND d.id=NEW.retention_id
              AND d.kind='RETAIN' AND d.detail_fingerprint=x.payload_fingerprint FOR UPDATE OF v
        ) THEN
            RAISE EXCEPTION 'Release requires this exact retained Course definition'
                USING ERRCODE='23514', CONSTRAINT='edu_rel_definition';
        END IF;
        SELECT id, number, occurred_at INTO prev_row FROM public.core_courserelease
         WHERE placement_id=NEW.placement_id ORDER BY number DESC LIMIT 1;
    ELSE
        SELECT id, number, occurred_at INTO prev_row FROM public.core_coursecollectionrevision
         WHERE placement_id=NEW.placement_id ORDER BY number DESC LIMIT 1;
        IF NEW.clearance IS NOT NULL THEN
            -- Consume the transaction-local command marker. It confers no authority.
            IF current_setting('intevia.clear_request',true) IS DISTINCT FROM NEW.request::text
               OR NEW.actor_id IS DISTINCT FROM NEW.enterer_id
               OR NEW.actor_id IS DISTINCT FROM NEW.composer_id
               OR char_length(NEW.reason)>999 OR public.text_is_blank(NEW.reason)
               OR NOT EXISTS (
                   SELECT FROM public.core_coursecollectionrevision r
                   JOIN public.core_coursecollectionitem i ON i.revision_id=r.id
                   JOIN public.core_identity person ON person.id=NEW.actor_id
                   CROSS JOIN LATERAL (
                       SELECT public.edu_clear_office(NEW.placement_id,NEW.actor_id,
                                                       public.intevia_clock_statement()) AS circle_id
                   ) checked
                   WHERE r.id=prev_row.id AND NEW.size=r.size
                     AND checked.circle_id IS NOT NULL
                     AND i.document_id::text=NEW.clearance->>'document'
                     AND person.identity_id::text<>NEW.clearance->>'declarer'
                     AND i.declarations ? (NEW.clearance->>'declarer')
                     AND NEW.clearance=jsonb_build_object(
                         'route','CIRCLE_COORDINATOR','circle',checked.circle_id,'document',i.document_id,
                         'declarer',NEW.clearance->>'declarer',
                         'origin',i.declarations->(NEW.clearance->>'declarer')->>'revision')
               )
            THEN
                RAISE EXCEPTION 'Invalid declaration clearance'
                    USING ERRCODE='23514', CONSTRAINT='edu_col_clear';
            END IF;
            PERFORM set_config('intevia.clear_request','',true);
        END IF;
    END IF;
    IF NEW.number<>coalesce(prev_row.number,0)+1 OR NEW.predecessor_id IS DISTINCT FROM prev_row.id
       OR NEW.occurred_at < prev_row.occurred_at OR public.text_is_blank(NEW.authority)
       OR public.text_is_blank(NEW.reason) THEN
        RAISE EXCEPTION 'Stale or incomplete change' USING ERRCODE='23514', CONSTRAINT='edu_bundle_chain';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER edu_col_input BEFORE INSERT ON public.core_coursecollectionrevision
FOR EACH ROW EXECUTE FUNCTION public.edu_bundle_head();
CREATE TRIGGER edu_rel_input BEFORE INSERT ON public.core_courserelease
FOR EACH ROW EXECUTE FUNCTION public.edu_bundle_head();

CREATE FUNCTION public.edu_bundle_item() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    header_row public.core_coursecollectionrevision;
    prior_marks jsonb;
    declarer text;
BEGIN
    IF TG_TABLE_NAME='core_coursecollectionitem' THEN
        -- The header already holds the Course until commit. Recheck after a
        -- possible removal later in this same transaction.
        IF EXISTS (SELECT 1 FROM public.core_coursecollectionrevision r
                     JOIN public.core_courseremoval gone ON gone.placement_id=r.placement_id
                    WHERE r.id=NEW.revision_id) THEN
            RAISE EXCEPTION 'Course removed' USING ERRCODE='23514', CONSTRAINT='edu_col_removed';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM public.core_coursecollectionrevision r
            WHERE r.id=NEW.revision_id AND NEW.position BETWEEN 1 AND r.size
              AND (NEW.session_id IS NULL OR EXISTS (SELECT 1 FROM public.core_coursesession s
                   WHERE s.id=NEW.session_id AND s.placement_id=r.placement_id))
        ) THEN
            RAISE EXCEPTION 'Invalid reading position or Session'
                USING ERRCODE='23514', CONSTRAINT='edu_col_scope';
        END IF;

        -- One document per revision. Restore its last marks even across a gap.
        SELECT * INTO STRICT header_row FROM public.core_coursecollectionrevision WHERE id=NEW.revision_id;
        -- Two pending headers must not allow the same document to be filled backwards.
        IF EXISTS (SELECT FROM public.core_coursecollectionitem i
                    JOIN public.core_coursecollectionrevision r ON r.id=i.revision_id
                   WHERE r.placement_id=header_row.placement_id AND r.number>header_row.number
                     AND i.document_id=NEW.document_id) THEN
            RAISE EXCEPTION 'Later assignment already recorded'
                USING ERRCODE='23514', CONSTRAINT='edu_col_interest';
        END IF;
        IF header_row.clearance IS NOT NULL THEN
            -- A clearance must reproduce the complete preceding list, apart from one key.
            IF NOT EXISTS (
                SELECT FROM public.core_coursecollectionitem i
                WHERE i.revision_id=header_row.predecessor_id AND i.position=NEW.position
                  AND i.document_id=NEW.document_id AND i.level=NEW.level
                  AND i.session_id IS NOT DISTINCT FROM NEW.session_id
                  AND NEW.declarations=(CASE WHEN i.document_id::text=header_row.clearance->>'document'
                      THEN i.declarations - (header_row.clearance->>'declarer')
                      ELSE i.declarations END)
            ) THEN
                RAISE EXCEPTION 'Clearance changed other readings'
                    USING ERRCODE='23514', CONSTRAINT='edu_col_clear';
            END IF;
            RETURN NEW;
        END IF;
        SELECT i.declarations INTO prior_marks
          FROM public.core_coursecollectionitem i
          JOIN public.core_coursecollectionrevision r ON r.id=i.revision_id
         WHERE r.placement_id=header_row.placement_id AND r.number<header_row.number
           AND i.document_id=NEW.document_id
         ORDER BY r.number DESC LIMIT 1;
        prior_marks:=coalesce(prior_marks,'{}'::jsonb);
        IF NEW.declarations IS DISTINCT FROM prior_marks THEN
            SELECT identity_id::text INTO STRICT declarer FROM public.core_identity WHERE id=header_row.actor_id;
            IF header_row.actor_id IS DISTINCT FROM header_row.enterer_id
               OR header_row.actor_id IS DISTINCT FROM header_row.composer_id
               OR NEW.declarations IS DISTINCT FROM (CASE WHEN prior_marks ? declarer
                   THEN prior_marks - declarer
                   ELSE prior_marks || jsonb_build_object(declarer,
                       jsonb_build_object('kind','AUTHOR','revision',header_row.reference)) END)
            THEN
                RAISE EXCEPTION 'Invalid declaration change'
                    USING ERRCODE='23514', CONSTRAINT='edu_col_interest';
            END IF;
        END IF;
    ELSE
        IF NOT EXISTS (
            SELECT 1 FROM public.core_courserelease r
            JOIN public.core_coursesession s ON s.placement_id=r.placement_id
            JOIN public.core_sessionact v ON v.session_id=s.id AND v.kind='SAVE'
            JOIN public.core_sessionbody b ON b.version_id=v.id
            JOIN public.core_sessionact pin ON pin.target_id=v.id AND pin.session_id=s.id AND pin.kind='RETAIN'
            WHERE r.id=NEW.release_id AND NEW.position BETWEEN 1 AND r.size AND s.id=NEW.session_id
              AND v.id=NEW.version_id AND pin.id=NEW.retention_id AND pin.version_number=v.version_number
        ) THEN
            RAISE EXCEPTION 'Invalid Session position, body, ownership or retention'
                USING ERRCODE='23514', CONSTRAINT='edu_rel_item';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER edu_col_item BEFORE INSERT ON public.core_coursecollectionitem
FOR EACH ROW EXECUTE FUNCTION public.edu_bundle_item();
CREATE TRIGGER edu_rel_item BEFORE INSERT ON public.core_coursereleaseitem
FOR EACH ROW EXECUTE FUNCTION public.edu_bundle_item();

CREATE FUNCTION public.edu_bundle_complete() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='core_coursecollectionrevision' THEN
        IF NEW.size<>(SELECT count(*) FROM public.core_coursecollectionitem WHERE revision_id=NEW.id) THEN
            RAISE EXCEPTION 'Incomplete Collection' USING ERRCODE='23514', CONSTRAINT='edu_col_complete';
        END IF;
    ELSIF NEW.size<>(SELECT count(*) FROM public.core_coursereleaseitem WHERE release_id=NEW.id) THEN
        RAISE EXCEPTION 'Incomplete release' USING ERRCODE='23514', CONSTRAINT='edu_rel_complete';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER edu_col_complete AFTER INSERT ON public.core_coursecollectionrevision
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.edu_bundle_complete();
CREATE CONSTRAINT TRIGGER edu_rel_complete AFTER INSERT ON public.core_courserelease
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.edu_bundle_complete();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE OR DELETE ON public.core_coursesession
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_coursesession
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE OR DELETE ON public.core_sessionact
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_sessionact
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE ON public.core_sessionbody
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_sessionbody
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE OR DELETE ON public.core_sessioncredit
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_sessioncredit
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE OR DELETE ON public.core_coursecollectionrevision
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_coursecollectionrevision
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE OR DELETE ON public.core_courserelease
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_courserelease
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE OR DELETE ON public.core_coursecollectionitem
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_coursecollectionitem
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE TRIGGER ses_keep_rows BEFORE UPDATE OR DELETE ON public.core_coursereleaseitem
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER ses_keep_history BEFORE TRUNCATE ON public.core_coursereleaseitem
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0159_education_curriculum")]
    operations = [
        migrations.CreateModel(
            name="CourseSession",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("session_uuid", models.UUIDField(unique=True, editable=False)),
                ("placement", models.ForeignKey("core.courseplacement", on_delete=models.PROTECT, related_name="sessions")),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SessionAct",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("session", models.ForeignKey("core.coursesession", on_delete=models.PROTECT, related_name="acts")),
                ("sequence", models.PositiveBigIntegerField()),
                ("previous", models.ForeignKey("core.sessionact", on_delete=models.PROTECT, null=True, related_name="+")),
                ("kind", models.CharField(max_length=12)),
                ("version_number", models.PositiveIntegerField()),
                ("target", models.ForeignKey("core.sessionact", on_delete=models.PROTECT, null=True, related_name="targeting_acts")),
                ("reference", models.UUIDField(default=uuid.uuid4, unique=True, editable=False)),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("composer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+", null=True)),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("reason", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("credit_count", models.PositiveIntegerField(default=0)),
                ("source_bytes", models.PositiveBigIntegerField(default=0)),
                ("grammar", models.CharField(max_length=64, default="")),
                ("source_release", models.UUIDField(null=True)),
                ("permission_reference", models.TextField(default="")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("actor", "request"), name="ses_request"),
                    models.UniqueConstraint(fields=("session", "sequence"), name="ses_chain"),
                    models.UniqueConstraint(fields=("session", "version_number"), condition=models.Q(kind="SAVE"), name="ses_number"),
                    models.UniqueConstraint(fields=("target",), condition=models.Q(kind__in=("RETAIN", "ERASE")), name="ses_decision"),
                    models.CheckConstraint(condition=models.Q(fingerprint__regex=r"^[0-9a-f]{64}$"), name="ses_digest"),
                ],
            },
        ),
        migrations.CreateModel(
            name="SessionBody",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.OneToOneField("core.sessionact", on_delete=models.PROTECT, related_name="body")),
                ("title", models.TextField()),
                ("objective", models.TextField()),
                ("teaching_text", models.TextField()),
                ("sequence_context", models.TextField()),
                ("materials", models.TextField()),
                ("source_references", models.TextField()),
                ("evidence_expected", models.TextField()),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SessionCredit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.ForeignKey("core.sessionact", on_delete=models.PROTECT, related_name="credits")),
                ("person", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("survives", models.BooleanField()),
                ("evidence", models.TextField(default="")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("version", "person"), name="ses_credit_once"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseCollectionRevision",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("placement", models.ForeignKey("core.courseplacement", on_delete=models.PROTECT, related_name="+")),
                ("number", models.PositiveIntegerField()),
                ("predecessor", models.ForeignKey("core.coursecollectionrevision", on_delete=models.PROTECT, null=True, related_name="+")),
                ("reference", models.UUIDField(default=uuid.uuid4, unique=True, editable=False)),
                ("size", models.PositiveIntegerField()),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("composer", models.ForeignKey("core.identity", on_delete=models.PROTECT, null=True, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("clearance", models.JSONField(null=True, blank=True)),
                ("reason", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("placement", "number"), name="edu_col_number"),
                    models.UniqueConstraint(fields=("actor", "request"), name="edu_col_request"),
                    models.CheckConstraint(condition=models.Q(fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_col_digest"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseRelease",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("placement", models.ForeignKey("core.courseplacement", on_delete=models.PROTECT, related_name="+")),
                ("number", models.PositiveIntegerField()),
                ("predecessor", models.ForeignKey("core.courserelease", on_delete=models.PROTECT, null=True, related_name="+")),
                ("reference", models.UUIDField(default=uuid.uuid4, unique=True, editable=False)),
                ("size", models.PositiveIntegerField()),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("composer", models.ForeignKey("core.identity", on_delete=models.PROTECT, null=True, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("reason", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                ("definition", models.ForeignKey("core.courseversion", on_delete=models.PROTECT, related_name="+")),
                ("retention", models.ForeignKey("core.courseversiondisposition", on_delete=models.PROTECT, related_name="+")),
                ("collection", models.ForeignKey("core.coursecollectionrevision", on_delete=models.PROTECT, related_name="releases")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("placement", "number"), name="edu_rel_number"),
                    models.UniqueConstraint(fields=("actor", "request"), name="edu_rel_request"),
                    models.CheckConstraint(condition=models.Q(fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_rel_digest"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseCollectionItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.ForeignKey("core.coursecollectionrevision", on_delete=models.PROTECT, related_name="items")),
                ("position", models.PositiveIntegerField()),
                ("document", models.ForeignKey("core.librarydocument", to_field="document_key", on_delete=models.PROTECT, related_name="+")),
                ("level", models.CharField(max_length=11)),
                ("declarations", models.JSONField(default=dict, blank=True)),
                ("session", models.ForeignKey("core.coursesession", on_delete=models.PROTECT, null=True, related_name="+")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("revision", "position"), name="edu_col_position"),
                    models.UniqueConstraint(fields=("revision", "document"), name="edu_col_document"),
                    models.CheckConstraint(condition=models.Q(level__in=("REQUIRED", "RECOMMENDED")), name="edu_col_level"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseReleaseItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("release", models.ForeignKey("core.courserelease", on_delete=models.PROTECT, related_name="items")),
                ("position", models.PositiveIntegerField()),
                ("session", models.ForeignKey("core.coursesession", on_delete=models.PROTECT, related_name="+")),
                ("version", models.ForeignKey("core.sessionact", on_delete=models.PROTECT, related_name="+")),
                ("retention", models.ForeignKey("core.sessionact", on_delete=models.PROTECT, related_name="+")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("release", "position"), name="edu_rel_position"),
                    models.UniqueConstraint(fields=("release", "session"), name="edu_rel_session"),
                ],
            },
        ),
        migrations.RunSQL(GUARDS),
    ]
