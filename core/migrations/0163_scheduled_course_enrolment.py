"""Bind deliveries, teaching lists and learner receipts to retained Course releases."""

import uuid

from django.db import migrations, models
from django.db.models import Q

GUARDS = r"""
-- The visible in-progress xmin check follows education_release_reads._committed.
-- Expand subtransaction IDs relative to our top-level xid within the live half-range.
-- Reject pending seals. Accept personal roots and item headers only while ours is pending.

CREATE FUNCTION public.sc_d_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
DECLARE
    sc_top numeric := pg_current_xact_id()::text::numeric;
    sc_at timestamptz := public.intevia_clock_statement();
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_d_guard' USING ERRCODE='23514', CONSTRAINT='sc_d_guard';
    END IF;
    IF public.text_is_blank(NEW.authority) THEN
        RAISE EXCEPTION 'sc_d_proof' USING ERRCODE='23514', CONSTRAINT='sc_d_proof';
    END IF;
    PERFORM 1 FROM public.core_course co
      JOIN public.core_courseplacement plc ON plc.course_id=co.id
      JOIN public.core_courserelease rel ON rel.placement_id=plc.id
     WHERE rel.id=NEW.starting_release_id FOR UPDATE OF co;
    IF NEW.cohort_ref IS NOT NULL AND public.text_is_blank(NEW.cohort_ref) THEN
        RAISE EXCEPTION 'sc_cohort' USING ERRCODE='23514', CONSTRAINT='sc_cohort';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.core_courserelease rel
        JOIN public.core_courseplacement plc ON plc.id=rel.placement_id
        JOIN public.core_curriculumversion origin ON origin.id=plc.introduced_in_id
        JOIN public.core_curriculum cur ON cur.id=origin.curriculum_id
        JOIN LATERAL (SELECT cv.id,cv.owner_id FROM public.core_curriculumversion cv
                       WHERE cv.curriculum_id=cur.id ORDER BY cv.number DESC LIMIT 1) hd ON true
        JOIN public.core_curriculumcourse link ON link.revision_id=hd.id AND link.placement_id=plc.id
        JOIN public.core_circle own ON own.id=hd.owner_id AND own.parent_organism_id=cur.organisation_id
        JOIN public.core_courseversiondetail det ON det.version_id=rel.definition_id AND det.placement_id=plc.id
        JOIN public.core_courseversiondisposition pin ON pin.id=rel.retention_id AND pin.kind='RETAIN'
          AND pin.version_id=det.version_id AND pin.detail_fingerprint=det.payload_fingerprint
        WHERE rel.id=NEW.starting_release_id AND det.evaluation_purpose=NEW.evaluation_purpose
          AND NOT (CASE WHEN rel.xmin::text::bigint < 3 OR mod(rel.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296) >= 2147483648 THEN false
                 ELSE pg_xact_status((sc_top + mod(rel.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296))::text::xid8) = 'in progress' END)
          AND public.s015_fold_effective_state('core_livingorganism',cur.organisation_id,sc_at,sc_at)='ACTIVE'
          AND public.s015_fold_effective_state('core_circle',own.id,sc_at,sc_at)='ACTIVE'
          AND NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=plc.id)
          AND NOT EXISTS (SELECT FROM public.core_courserelease newer
                          WHERE newer.placement_id=plc.id AND newer.number>rel.number) AND public.edu_clear_office(plc.id,NEW.actor_id,sc_at)=own.circle_uuid
    ) THEN
        RAISE EXCEPTION 'sc_d_guard' USING ERRCODE='23514', CONSTRAINT='sc_d_guard';
    END IF;
    RETURN NEW;
END;
$sc$;
CREATE TRIGGER sc_d_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_scheduledcourse
FOR EACH ROW EXECUTE FUNCTION public.sc_d_guard();

CREATE FUNCTION public.sc_a_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
DECLARE
    sc_delivery public.core_scheduledcourse;
    sc_at timestamptz := public.intevia_clock_statement();
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_a_guard' USING ERRCODE='23514', CONSTRAINT='sc_a_guard';
    END IF;
    IF public.text_is_blank(NEW.authority) THEN
        RAISE EXCEPTION 'sc_a_proof' USING ERRCODE='23514', CONSTRAINT='sc_a_proof';
    END IF;
    SELECT * INTO sc_delivery FROM public.core_scheduledcourse WHERE id=NEW.delivery_id FOR UPDATE;
    IF NOT FOUND OR NEW.occurred_at<sc_delivery.occurred_at OR sc_delivery.delivery_mode<>'EDUCATOR_LED'
       OR sc_delivery.actor_id<>NEW.actor_id OR NOT EXISTS (
        SELECT FROM public.core_courserelease rel
        JOIN public.core_courseplacement plc ON plc.id=rel.placement_id
        JOIN public.core_curriculumversion origin ON origin.id=plc.introduced_in_id
        JOIN public.core_curriculum cur ON cur.id=origin.curriculum_id
        WHERE rel.id=sc_delivery.starting_release_id
          AND EXISTS (SELECT FROM public.core_organismmembership mem
                WHERE mem.id=NEW.membership_id AND mem.identity_id=NEW.educator_id
                  AND mem.living_organism_id=cur.organisation_id AND mem.state='ACTIVE'
                  AND public.s015_fold_effective_state('core_organismmembership',mem.id,sc_at,sc_at)='ACTIVE')
    ) THEN
        RAISE EXCEPTION 'sc_a_guard' USING ERRCODE='23514', CONSTRAINT='sc_a_guard';
    END IF;
    RETURN NEW;
END;
$sc$;
CREATE TRIGGER sc_a_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_deliveryeducator
FOR EACH ROW EXECUTE FUNCTION public.sc_a_guard();

CREATE FUNCTION public.sc_utc_alias(p_name text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS $zone$
    -- A missing catalogue row returns NULL. A zero winter offset alone cannot establish an alias.
    SELECT CASE WHEN tz.name='UTC' OR tz.utc_offset<>interval '0' OR tz.is_dst THEN false
        ELSE NOT EXISTS (
            SELECT FROM generate_series(timestamp '1800-01-01', timestamp '2200-01-01',
                                        interval '1 month') AS probe(wall_time)
            WHERE timezone(tz.name, timezone('UTC', probe.wall_time)) <> probe.wall_time
        ) END
    FROM pg_catalog.pg_timezone_names tz WHERE tz.name=p_name
$zone$;

CREATE FUNCTION public.sc_z_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
DECLARE
    sc_alias boolean;
    sc_at timestamptz := public.intevia_clock_statement();
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_z_guard' USING ERRCODE='23514', CONSTRAINT='sc_z_guard';
    END IF;
    IF public.text_is_blank(NEW.authority) THEN
        RAISE EXCEPTION 'sc_z_proof' USING ERRCODE='23514', CONSTRAINT='sc_z_proof';
    END IF;
    PERFORM 1 FROM public.core_scheduledcourse d
      JOIN public.core_deliveryeducator app ON app.delivery_id=d.id
      JOIN public.core_courserelease rel ON rel.id=d.starting_release_id
     WHERE app.id=NEW.appointment_id AND NEW.occurred_at>=d.occurred_at
       AND NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=rel.placement_id)
     FOR UPDATE OF d;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'sc_z_guard' USING ERRCODE='23514', CONSTRAINT='sc_z_guard';
    END IF;
    IF NOT EXISTS (SELECT FROM public.core_deliveryeducator app
                    JOIN public.core_organismmembership mem ON mem.id=app.membership_id
                   WHERE app.id=NEW.appointment_id AND app.educator_id=NEW.actor_id
                     AND mem.state='ACTIVE'
                     AND public.s015_fold_effective_state('core_organismmembership',mem.id,sc_at,sc_at)='ACTIVE')
    THEN
        RAISE EXCEPTION 'sc_z_guard' USING ERRCODE='23514', CONSTRAINT='sc_z_guard';
    END IF;
    sc_alias := public.sc_utc_alias(NEW.zone);
    IF sc_alias THEN
        RAISE EXCEPTION 'That is UTC. Choose UTC.' USING ERRCODE='23514', CONSTRAINT='sc_zone_name';
    END IF;
    IF (NEW.zone <> 'UTC' AND NEW.zone !~ '^[A-Z][A-Za-z_]+(/[A-Za-z0-9_+-]+)+$')
       OR sc_alias IS NULL THEN
        RAISE EXCEPTION 'sc_zone_name' USING ERRCODE='23514', CONSTRAINT='sc_zone_name';
    END IF;
    RETURN NEW;
END;
$sc$;
CREATE TRIGGER sc_z_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_deliveryzone
FOR EACH ROW EXECUTE FUNCTION public.sc_z_guard();

CREATE FUNCTION public.sc_r_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
DECLARE
    sc_delivery public.core_scheduledcourse;
    sc_at timestamptz := public.intevia_clock_statement();
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_r_guard' USING ERRCODE='23514', CONSTRAINT='sc_r_guard';
    END IF;
    IF public.text_is_blank(NEW.authority) THEN
        RAISE EXCEPTION 'sc_r_proof' USING ERRCODE='23514', CONSTRAINT='sc_r_proof';
    END IF;
    SELECT * INTO sc_delivery FROM public.core_scheduledcourse WHERE id=NEW.delivery_id FOR UPDATE;
    IF NOT FOUND OR NEW.occurred_at<sc_delivery.occurred_at OR NOT EXISTS (
        SELECT FROM public.core_courserelease origin
        JOIN public.core_coursecollectionrevision src ON src.placement_id=origin.placement_id
        WHERE origin.id=sc_delivery.starting_release_id AND src.id=NEW.source_revision_id
          AND NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=origin.placement_id)
          AND (NEW.predecessor_id IS NOT NULL OR src.size=NEW.size)
          AND (sc_delivery.delivery_mode='SELF_DELIVERED' OR src.id=origin.collection_id)
    ) THEN
        RAISE EXCEPTION 'sc_r_guard' USING ERRCODE='23514', CONSTRAINT='sc_r_guard';
    END IF;
    IF sc_delivery.delivery_mode='SELF_DELIVERED' THEN
        IF NOT NEW.personal OR NEW.predecessor_id IS NOT NULL
           OR NEW.actor_id<>NEW.enterer_id OR NEW.composer_id IS NOT NULL THEN
            RAISE EXCEPTION 'sc_read_shape' USING ERRCODE='23514', CONSTRAINT='sc_read_shape';
        END IF;
    ELSIF NEW.personal OR
          (NEW.predecessor_id IS NULL AND NEW.actor_id<>sc_delivery.actor_id) OR
          (NEW.predecessor_id IS NOT NULL AND NOT EXISTS (
              SELECT FROM public.core_deliveryreading prev
              JOIN public.core_deliveryeducator app ON app.delivery_id=prev.delivery_id
              JOIN public.core_organismmembership mem ON mem.id=app.membership_id
              WHERE prev.id=NEW.predecessor_id AND prev.delivery_id=NEW.delivery_id
                AND prev.source_revision_id=NEW.source_revision_id AND prev.occurred_at<=NEW.occurred_at
                AND app.educator_id=NEW.actor_id AND mem.state='ACTIVE'
                AND public.s015_fold_effective_state('core_organismmembership',mem.id,sc_at,sc_at)='ACTIVE'
                AND NOT EXISTS (SELECT FROM public.core_deliveryreading nxt WHERE nxt.predecessor_id=prev.id)
          )) THEN
        RAISE EXCEPTION 'sc_r_guard' USING ERRCODE='23514', CONSTRAINT='sc_r_guard';
    END IF;
    RETURN NEW;
END;
$sc$;
CREATE TRIGGER sc_r_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_deliveryreading
FOR EACH ROW EXECUTE FUNCTION public.sc_r_guard();

CREATE FUNCTION public.sc_i_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
DECLARE
    sc_top numeric := pg_current_xact_id()::text::numeric;
    sc_at timestamptz := public.intevia_clock_statement();
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_i_guard' USING ERRCODE='23514', CONSTRAINT='sc_i_guard';
    END IF;
    IF NOT EXISTS (
        SELECT FROM public.core_deliveryreading rev
        JOIN public.core_coursecollectionrevision src ON src.id=rev.source_revision_id
        JOIN public.core_courseplacement plc ON plc.id=src.placement_id
        JOIN public.core_curriculumversion origin ON origin.id=plc.introduced_in_id
        JOIN public.core_curriculum cur ON cur.id=origin.curriculum_id
        WHERE rev.id=NEW.revision_id AND NEW.position BETWEEN 1 AND rev.size
          AND (CASE WHEN rev.xmin::text::bigint < 3 OR mod(rev.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296) >= 2147483648 THEN false
                 ELSE pg_xact_status((sc_top + mod(rev.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296))::text::xid8) = 'in progress' END)
          AND (NEW.session_id IS NULL OR EXISTS (SELECT FROM public.core_coursesession ses
                WHERE ses.id=NEW.session_id AND ses.placement_id=plc.id
                  AND (rev.personal OR EXISTS (
                      SELECT FROM public.core_scheduledcourse delivery
                      JOIN public.core_coursereleaseitem pinned ON pinned.release_id=delivery.starting_release_id
                      WHERE delivery.id=rev.delivery_id AND pinned.session_id=ses.id
                  ))))
          AND CASE WHEN NOT rev.personal AND EXISTS (
            SELECT FROM public.core_deliveryreadingitem kept
            WHERE kept.revision_id=rev.predecessor_id AND kept.document_id=NEW.document_id
              AND kept.publication_number=NEW.publication_number
              AND kept.session_id IS NOT DISTINCT FROM NEW.session_id
              AND kept.level=NEW.level AND kept.declarations=NEW.declarations
          ) THEN true ELSE EXISTS (
            SELECT FROM public.core_librarydocument doc
            JOIN public.core_livingorganism org ON org.id=doc.organisation_id
            JOIN public.core_libraryresource res ON res.id=doc.resource_id
            JOIN public.core_libraryresourcetransition tr ON tr.resource_id=res.id
            JOIN public.core_libdocumentpublicationfact fact ON fact.transition_id=tr.id
            WHERE doc.document_key=NEW.document_id AND (org.id=cur.organisation_id OR org.platform_root)
              AND res.state IN ('draft','published') AND res.archived_at IS NULL
              AND fact.kind='PUBLICATION' AND fact.received_at<=sc_at
              AND fact.effective_at<=sc_at AND fact.recorded_at<=sc_at
              AND (NOT org.platform_root OR (fact.authority_source->>'route'='ROOT_EXCEPTION'
                   AND fact.root_declaration_id IS NOT NULL))
              AND public.lib_document_publication_complete(tr)
              AND public.lib_document_publication_number(tr.version_id)=NEW.publication_number) END
    ) THEN
        RAISE EXCEPTION 'sc_i_guard' USING ERRCODE='23514', CONSTRAINT='sc_i_guard';
    END IF;
    IF jsonb_typeof(NEW.declarations) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'sc_read_declarations' USING ERRCODE='23514', CONSTRAINT='sc_read_declarations';
    END IF;
    IF EXISTS (
        SELECT FROM jsonb_each(NEW.declarations) mark
        WHERE mark.key !~ '^[a-f0-9]{8}-([a-f0-9]{4}-){3}[a-f0-9]{12}$'
           OR mark.value IS DISTINCT FROM jsonb_build_object('kind','AUTHOR','revision',mark.value->>'revision')
           OR NOT EXISTS (SELECT FROM public.core_coursecollectionrevision declared
               JOIN public.core_deliveryreading rev ON rev.id=NEW.revision_id
               JOIN public.core_coursecollectionrevision src ON src.id=rev.source_revision_id
               JOIN public.core_identity who ON who.id=declared.actor_id
               WHERE declared.placement_id=src.placement_id AND declared.reference::text=mark.value->>'revision'
                 AND who.identity_id::text=mark.key)
    ) THEN
        RAISE EXCEPTION 'sc_read_declarations' USING ERRCODE='23514', CONSTRAINT='sc_read_declarations';
    END IF;
    RETURN NEW;
END;
$sc$;
CREATE TRIGGER sc_i_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_deliveryreadingitem
FOR EACH ROW EXECUTE FUNCTION public.sc_i_guard();

CREATE FUNCTION public.sc_e_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
DECLARE
    sc_top numeric := pg_current_xact_id()::text::numeric;
    sc_at timestamptz := public.intevia_clock_statement();
    sc_delivery public.core_scheduledcourse;
BEGIN
    IF TG_OP='UPDATE' THEN
        IF OLD.ended_at IS NOT NULL OR NEW.ended_at IS NULL
           OR NEW.end_actor_id IS DISTINCT FROM OLD.learner_id
           OR public.text_is_blank(NEW.end_authority)
           OR (to_jsonb(NEW) - ARRAY['ended_at','end_kind','end_actor_id','end_authority',
                                     'end_request','end_fingerprint'])
              IS DISTINCT FROM
              (to_jsonb(OLD) - ARRAY['ended_at','end_kind','end_actor_id','end_authority',
                                     'end_request','end_fingerprint']) THEN
            RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    IF public.text_is_blank(NEW.authority) THEN
        RAISE EXCEPTION 'sc_e_proof' USING ERRCODE='23514', CONSTRAINT='sc_e_proof';
    END IF;
    PERFORM 1 FROM public.core_course co
      JOIN public.core_courseplacement plc ON plc.course_id=co.id
      JOIN public.core_courserelease rel ON rel.placement_id=plc.id
     WHERE rel.id=NEW.accepted_release_id FOR UPDATE OF co;
    SELECT * INTO sc_delivery FROM public.core_scheduledcourse WHERE id=NEW.delivery_id FOR UPDATE;
    IF NOT FOUND OR NEW.ended_at IS NOT NULL
       OR public.text_is_blank(NEW.consent_text)
       OR NEW.occurred_at<sc_delivery.occurred_at
       OR sc_at<sc_delivery.starts_at OR sc_at>=sc_delivery.ends_at
       OR NEW.occurred_at<sc_delivery.starts_at OR NEW.occurred_at>=sc_delivery.ends_at THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.core_courserelease rel
        JOIN public.core_courseplacement plc ON plc.id=rel.placement_id
        JOIN public.core_curriculumversion origin ON origin.id=plc.introduced_in_id
        JOIN public.core_curriculum cur ON cur.id=origin.curriculum_id
        JOIN LATERAL (SELECT cv.id,cv.owner_id FROM public.core_curriculumversion cv
                       WHERE cv.curriculum_id=cur.id ORDER BY cv.number DESC LIMIT 1) hd ON true
        JOIN public.core_curriculumcourse link ON link.revision_id=hd.id AND link.placement_id=plc.id
        JOIN public.core_circle own ON own.id=hd.owner_id AND own.parent_organism_id=cur.organisation_id
        JOIN public.core_courseversiondetail det ON det.version_id=rel.definition_id AND det.placement_id=plc.id
        JOIN public.core_courseversiondisposition pin ON pin.id=rel.retention_id AND pin.kind='RETAIN'
          AND pin.version_id=det.version_id AND pin.detail_fingerprint=det.payload_fingerprint
        WHERE rel.id=NEW.accepted_release_id AND det.evaluation_purpose=NEW.evaluation_purpose
          AND NOT (CASE WHEN rel.xmin::text::bigint < 3 OR mod(rel.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296) >= 2147483648 THEN false
                 ELSE pg_xact_status((sc_top + mod(rel.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296))::text::xid8) = 'in progress' END)
          AND public.s015_fold_effective_state('core_livingorganism',cur.organisation_id,sc_at,sc_at)='ACTIVE'
          AND public.s015_fold_effective_state('core_circle',own.id,sc_at,sc_at)='ACTIVE'
          AND NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=plc.id)
          AND own.id=NEW.outcome_circle_id
          AND EXISTS (SELECT FROM public.core_organismmembership mem
                WHERE mem.id=NEW.membership_id AND mem.identity_id=NEW.learner_id
                  AND mem.living_organism_id=cur.organisation_id AND mem.state='ACTIVE'
                  AND public.s015_fold_effective_state('core_organismmembership',mem.id,sc_at,sc_at)='ACTIVE')
          AND EXISTS (SELECT FROM public.core_courserelease initial_rel
              WHERE initial_rel.id=sc_delivery.starting_release_id AND initial_rel.placement_id=plc.id)
          AND CASE WHEN sc_delivery.release_policy='PINNED'
                   THEN rel.id=sc_delivery.starting_release_id ELSE NOT EXISTS (SELECT FROM public.core_courserelease newer
                          WHERE newer.placement_id=plc.id AND newer.number>rel.number) END
          AND (NEW.explanation_document_id IS NULL OR
               EXISTS (
            SELECT FROM public.core_librarydocument doc
            JOIN public.core_livingorganism org ON org.id=doc.organisation_id
            JOIN public.core_libraryresource res ON res.id=doc.resource_id
            JOIN public.core_libraryresourcetransition tr ON tr.resource_id=res.id
            JOIN public.core_libdocumentpublicationfact fact ON fact.transition_id=tr.id
            WHERE doc.document_key=NEW.explanation_document_id AND (org.id=cur.organisation_id OR org.platform_root)
              AND res.state IN ('draft','published') AND res.archived_at IS NULL
              AND fact.kind='PUBLICATION' AND fact.received_at<=sc_at
              AND fact.effective_at<=sc_at AND fact.recorded_at<=sc_at
              AND (NOT org.platform_root OR (fact.authority_source->>'route'='ROOT_EXCEPTION'
                   AND fact.root_declaration_id IS NOT NULL))
              AND public.lib_document_publication_complete(tr)
              AND public.lib_document_publication_number(tr.version_id)=NEW.explanation_publication))
          AND EXISTS (
              SELECT FROM public.core_deliveryreading rev
              WHERE rev.delivery_id=NEW.delivery_id AND rev.id=NEW.reading_revision_id
                AND CASE WHEN sc_delivery.delivery_mode='SELF_DELIVERED'
                    THEN rev.personal AND rev.actor_id=NEW.learner_id
                         AND NOT EXISTS (SELECT FROM public.core_courseenrolment used
                                         WHERE used.reading_revision_id=rev.id)
                         AND rev.source_revision_id=rel.collection_id AND (CASE WHEN rev.xmin::text::bigint < 3 OR mod(rev.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296) >= 2147483648 THEN false
                 ELSE pg_xact_status((sc_top + mod(rev.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296))::text::xid8) = 'in progress' END)
                    ELSE NOT rev.personal AND NOT EXISTS (
                        SELECT FROM public.core_deliveryreading nxt WHERE nxt.predecessor_id=rev.id)
                END)
    ) THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    RETURN NEW;
END;
$sc$;
CREATE TRIGGER sc_e_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_courseenrolment
FOR EACH ROW EXECUTE FUNCTION public.sc_e_guard();

CREATE FUNCTION public.sc_delivery_complete() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
BEGIN
    IF (NEW.delivery_mode='EDUCATOR_LED') IS DISTINCT FROM
          EXISTS (SELECT FROM public.core_deliveryeducator app WHERE app.delivery_id=NEW.id)
       OR (NEW.delivery_mode='EDUCATOR_LED') IS DISTINCT FROM
          EXISTS (SELECT FROM public.core_deliveryreading rev WHERE rev.delivery_id=NEW.id
                    AND rev.predecessor_id IS NULL AND NOT rev.personal) THEN
        RAISE EXCEPTION 'sc_delivery_complete' USING ERRCODE='23514', CONSTRAINT='sc_delivery_complete';
    END IF;
    RETURN NULL;
END;
$sc$;
CREATE CONSTRAINT TRIGGER sc_delivery_complete AFTER INSERT ON public.core_scheduledcourse
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.sc_delivery_complete();

CREATE FUNCTION public.sc_read_complete() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
BEGIN
    IF NEW.size<>(SELECT count(*) FROM public.core_deliveryreadingitem itm WHERE itm.revision_id=NEW.id)
       OR (NEW.personal AND 1<>(SELECT count(*) FROM public.core_courseenrolment enr
          JOIN public.core_courserelease rel ON rel.id=enr.accepted_release_id
          WHERE enr.learner_id=NEW.actor_id AND enr.delivery_id=NEW.delivery_id
            AND enr.reading_revision_id=NEW.id AND rel.collection_id=NEW.source_revision_id
       )) THEN
        RAISE EXCEPTION 'sc_read_complete' USING ERRCODE='23514', CONSTRAINT='sc_read_complete';
    END IF;
    RETURN NULL;
END;
$sc$;
CREATE CONSTRAINT TRIGGER sc_read_complete AFTER INSERT ON public.core_deliveryreading
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.sc_read_complete();

CREATE FUNCTION public.sc_keep_history() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
BEGIN
    RAISE EXCEPTION 'sc_keep_history' USING ERRCODE='23514', CONSTRAINT='sc_keep_history';
END;
$sc$;
CREATE TRIGGER sc_keep_history BEFORE TRUNCATE ON public.core_scheduledcourse
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_keep_history BEFORE TRUNCATE ON public.core_deliveryeducator
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_keep_history BEFORE TRUNCATE ON public.core_deliveryzone
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_keep_history BEFORE TRUNCATE ON public.core_deliveryreading
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_keep_history BEFORE TRUNCATE ON public.core_deliveryreadingitem
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_keep_history BEFORE TRUNCATE ON public.core_courseenrolment
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0162_education_questions")]
    operations = [
        migrations.CreateModel(
            name="ScheduledCourse",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                (
                    "composer",
                    models.ForeignKey(
                        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
                    ),
                ),
                (
                    "starting_release",
                    models.ForeignKey("core.courserelease", on_delete=models.PROTECT, related_name="+"),
                ),
                ("delivery_mode", models.TextField()),
                ("release_setting", models.TextField()),
                ("release_policy", models.TextField()),
                ("audience", models.TextField()),
                ("starts_at", models.DateTimeField(null=True, blank=True)),
                ("ends_at", models.DateTimeField(null=True, blank=True)),
                ("cohort_ref", models.TextField(null=True, blank=True)),
                ("evaluation_purpose", models.TextField()),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("actor", "request"), name="sc_d_retry"),
                    models.CheckConstraint(
                        condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"),
                        name="sc_d_proof",
                    ),
                    models.CheckConstraint(
                        condition=Q(delivery_mode__in=("EDUCATOR_LED", "SELF_DELIVERED")), name="sc_mode"
                    ),
                    models.CheckConstraint(condition=Q(release_setting="ALL_AT_ENROLMENT"), name="sc_setting"),
                    models.CheckConstraint(
                        condition=Q(release_policy="PINNED")
                        | Q(delivery_mode="SELF_DELIVERED", release_policy="CURRENT_APPROVED"),
                        name="sc_policy",
                    ),
                    models.CheckConstraint(condition=Q(audience="ORGANISATION_MEMBERS"), name="sc_audience"),
                    models.CheckConstraint(condition=Q(evaluation_purpose="Feedback"), name="sc_feedback"),
                    models.CheckConstraint(
                        condition=Q(starts_at__isnull=True)
                        | Q(ends_at__isnull=True)
                        | Q(ends_at__gt=models.F("starts_at")),
                        name="sc_bounds",
                    ),
                    models.CheckConstraint(
                        condition=Q(cohort_ref__isnull=True) | Q(cohort_ref__regex=r"\S"), name="sc_cohort"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="DeliveryEducator",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                (
                    "composer",
                    models.ForeignKey(
                        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
                    ),
                ),
                (
                    "delivery",
                    models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="+"),
                ),
                ("educator", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                (
                    "membership",
                    models.ForeignKey("core.organismmembership", on_delete=models.PROTECT, related_name="+"),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("actor", "request"), name="sc_a_retry"),
                    models.CheckConstraint(
                        condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"),
                        name="sc_a_proof",
                    ),
                    models.UniqueConstraint(fields=("delivery",), name="sc_one_educator"),
                ],
            },
        ),
        migrations.CreateModel(
            name="DeliveryZone",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                (
                    "composer",
                    models.ForeignKey(
                        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
                    ),
                ),
                (
                    "appointment",
                    models.ForeignKey("core.deliveryeducator", on_delete=models.PROTECT, related_name="+"),
                ),
                ("zone", models.TextField()),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("actor", "request"), name="sc_z_retry"),
                    models.CheckConstraint(
                        condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"),
                        name="sc_z_proof",
                    ),
                    models.UniqueConstraint(fields=("appointment",), name="sc_zone_once"),
                    models.CheckConstraint(condition=Q(zone__regex=r"^[A-Za-z0-9_+/-]+$"), name="sc_zone_name"),
                ],
            },
        ),
        migrations.CreateModel(
            name="DeliveryReading",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                (
                    "composer",
                    models.ForeignKey(
                        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
                    ),
                ),
                (
                    "delivery",
                    models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="+"),
                ),
                (
                    "source_revision",
                    models.ForeignKey(
                        "core.coursecollectionrevision", on_delete=models.PROTECT, related_name="+"
                    ),
                ),
                (
                    "predecessor",
                    models.ForeignKey(
                        "self", on_delete=models.PROTECT, related_name="+", null=True, blank=True
                    ),
                ),
                ("size", models.IntegerField()),
                ("personal", models.BooleanField()),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("actor", "request"), name="sc_r_retry"),
                    models.CheckConstraint(
                        condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"),
                        name="sc_r_proof",
                    ),
                    models.UniqueConstraint(
                        fields=("delivery",),
                        condition=Q(predecessor__isnull=True, personal=False),
                        name="sc_read_root",
                    ),
                    models.UniqueConstraint(
                        fields=("predecessor",), condition=Q(predecessor__isnull=False), name="sc_read_next"
                    ),
                    models.CheckConstraint(
                        condition=Q(personal=False) | Q(predecessor__isnull=True), name="sc_read_shape"
                    ),
                    models.CheckConstraint(condition=Q(size__gte=0), name="sc_read_size"),
                ],
            },
        ),
        migrations.CreateModel(
            name="DeliveryReadingItem",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)),
                (
                    "revision",
                    models.ForeignKey("core.deliveryreading", on_delete=models.PROTECT, related_name="+"),
                ),
                ("position", models.IntegerField()),
                (
                    "document",
                    models.ForeignKey(
                        "core.librarydocument",
                        on_delete=models.PROTECT,
                        related_name="+",
                        to_field="document_key",
                    ),
                ),
                ("publication_number", models.IntegerField()),
                ("level", models.TextField()),
                (
                    "session",
                    models.ForeignKey(
                        "core.coursesession", on_delete=models.PROTECT, related_name="+", null=True, blank=True
                    ),
                ),
                ("declarations", models.JSONField(default=dict, blank=True)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("revision", "position"), name="sc_read_position"),
                    models.UniqueConstraint(fields=("revision", "document"), name="sc_read_document"),
                    models.CheckConstraint(
                        condition=Q(position__gt=0, publication_number__gt=0), name="sc_read_positive"
                    ),
                    models.CheckConstraint(
                        condition=Q(level__in=("REQUIRED", "RECOMMENDED")), name="sc_read_level"
                    ),
                    models.CheckConstraint(condition=Q(declarations__contains={}), name="sc_read_declarations"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseEnrolment",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("enterer", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("authority", models.TextField()),
                ("occurred_at", models.DateTimeField()),
                ("request", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                (
                    "delivery",
                    models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="+"),
                ),
                ("learner", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                (
                    "membership",
                    models.ForeignKey("core.organismmembership", on_delete=models.PROTECT, related_name="+"),
                ),
                (
                    "accepted_release",
                    models.ForeignKey("core.courserelease", on_delete=models.PROTECT, related_name="+"),
                ),
                (
                    "reading_revision",
                    models.ForeignKey("core.deliveryreading", on_delete=models.PROTECT, related_name="+"),
                ),
                ("consent_text", models.TextField()),
                (
                    "explanation_document",
                    models.ForeignKey(
                        "core.librarydocument",
                        on_delete=models.PROTECT,
                        related_name="+",
                        null=True,
                        blank=True,
                        to_field="document_key",
                    ),
                ),
                ("explanation_publication", models.IntegerField(null=True, blank=True)),
                (
                    "outcome_circle",
                    models.ForeignKey("core.circle", on_delete=models.PROTECT, related_name="+"),
                ),
                ("evaluation_purpose", models.TextField()),
                ("ended_at", models.DateTimeField(null=True, blank=True)),
                ("end_kind", models.TextField(null=True, blank=True)),
                (
                    "end_actor",
                    models.ForeignKey(
                        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
                    ),
                ),
                ("end_authority", models.TextField(null=True, blank=True)),
                ("end_request", models.UUIDField(null=True, blank=True)),
                ("end_fingerprint", models.CharField(null=True, blank=True, max_length=64)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("actor", "request"), name="sc_e_retry"),
                    models.CheckConstraint(
                        condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"),
                        name="sc_e_proof",
                    ),
                    models.UniqueConstraint(
                        fields=("delivery", "learner"), condition=Q(ended_at__isnull=True), name="sc_live"
                    ),
                    models.CheckConstraint(
                        condition=Q(
                            ended_at__isnull=True,
                            end_kind__isnull=True,
                            end_actor__isnull=True,
                            end_authority__isnull=True,
                            end_request__isnull=True,
                            end_fingerprint__isnull=True,
                        )
                        | Q(
                            ended_at__isnull=False,
                            end_kind__isnull=False,
                            end_actor__isnull=False,
                            end_authority__isnull=False,
                            end_request__isnull=False,
                            end_fingerprint__isnull=False,
                        ),
                        name="sc_end_complete",
                    ),
                    models.CheckConstraint(
                        condition=Q(ended_at__isnull=True) | Q(ended_at__gte=models.F("occurred_at")),
                        name="sc_end_order",
                    ),
                    models.CheckConstraint(
                        condition=Q(end_kind__isnull=True) | Q(end_kind__in=("WITHDRAWN", "COMPLETED")),
                        name="sc_end_kind",
                    ),
                    models.UniqueConstraint(
                        fields=("end_actor", "end_request"),
                        condition=Q(end_request__isnull=False),
                        name="sc_end_retry",
                    ),
                    models.CheckConstraint(
                        condition=Q(ended_at__isnull=True)
                        | Q(end_authority__regex=r"\S", end_fingerprint__regex=r"^[0-9a-f]{64}$"),
                        name="sc_end_proof",
                    ),
                    models.CheckConstraint(condition=Q(consent_text__regex=r"\S"), name="sc_consent"),
                    models.CheckConstraint(
                        condition=Q(explanation_document__isnull=True, explanation_publication__isnull=True)
                        | Q(
                            explanation_document__isnull=False,
                            explanation_publication__isnull=False,
                            explanation_publication__gt=0,
                        ),
                        name="sc_explanation_positive",
                    ),
                    models.CheckConstraint(
                        condition=Q(evaluation_purpose="Feedback"), name="sc_enrol_feedback"
                    ),
                    models.CheckConstraint(
                        condition=Q(actor=models.F("learner"), enterer=models.F("learner")), name="sc_self"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="CourseFeedback",
            fields=[
                (
                    "enrolment",
                    models.OneToOneField(
                        "core.courseenrolment", primary_key=True, serialize=False,
                        on_delete=models.PROTECT, related_name="+",
                    ),
                ),
                ("answer", models.TextField()),
                ("saved_at", models.DateTimeField()),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(GUARDS),
    ]
