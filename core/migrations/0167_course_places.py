"""Take a Course place once, preserve its terms and freeze a booked calendar."""

from django.db import migrations, models

PREFLIGHT = r"""
-- One maintenance transaction. The organisation is quiescent before taking these locks.
LOCK TABLE public.core_courseenrolment IN ACCESS EXCLUSIVE MODE;
LOCK TABLE public.core_personalextension, public.core_personalfinaldate, public.core_personalfinish,
           public.core_coursewithdrawal, public.core_coursedateobservation, public.core_scheduledcourse,
           public.core_scheduledclass IN SHARE ROW EXCLUSIVE MODE;

-- Do not assign a date to an old acceptance. A lawful explicit end can already be read.
DO $inventory$
DECLARE
    cut timestamptz := public.intevia_clock_instant();
    item record;
    view_at_cut record;
    previous_course bigint;
    previous_learner bigint;
    previous_id uuid;
    collision uuid;
BEGIN
    FOR item IN
        SELECT e AS taking, p.course_id AS course, origin.course_id AS scheduled_course
        FROM public.core_courseenrolment e
        LEFT JOIN public.core_courserelease r ON r.id=e.accepted_release_id
        LEFT JOIN public.core_courseplacement p ON p.id=r.placement_id
        LEFT JOIN public.core_scheduledcourse d ON d.id=e.delivery_id
        LEFT JOIN public.core_courserelease initial ON initial.id=d.starting_release_id
        LEFT JOIN public.core_courseplacement origin ON origin.id=initial.placement_id
        ORDER BY p.course_id, e.learner_id, e.id
    LOOP
        BEGIN
            SELECT * INTO STRICT view_at_cut FROM public.sc_taking_state(item.taking, cut);
            IF item.course IS NULL OR item.scheduled_course IS DISTINCT FROM item.course
               OR (view_at_cut.status IN ('LIVE','WITHDRAWN','ENDED')) IS NOT TRUE
               OR EXISTS (SELECT FROM public.core_coursedateobservation o
                          WHERE o.taking_id=(item.taking).id AND o.endpoint='END'
                          AND (view_at_cut.status='LIVE' OR o.move_count IS DISTINCT FROM view_at_cut.moves)) THEN
                RAISE EXCEPTION 'unclear Course history';
            END IF;
        EXCEPTION WHEN OTHERS THEN
            RAISE EXCEPTION 'Course taking % needs Human Governor review. No dates inferred.', (item.taking).id
                USING ERRCODE='23514', CONSTRAINT='sc_history_review', DETAIL=SQLSTATE || ': ' || SQLERRM;
        END;
        IF view_at_cut.status='LIVE' THEN
            IF (previous_course, previous_learner)=(item.course, (item.taking).learner_id) THEN
                RAISE EXCEPTION 'Overlapping Course takings % and % need Human Governor review.',
                    previous_id, (item.taking).id USING ERRCODE='23514', CONSTRAINT='sc_live';
            END IF;
            previous_course := item.course;
            previous_learner := (item.taking).learner_id;
            previous_id := (item.taking).id;
        END IF;
    END LOOP;
    -- Earlier receipts and all four date actions share the learner's request domain.
    SELECT (array_agg(taking_id ORDER BY taking_id))[1] INTO collision FROM (
        SELECT learner_id AS person, request, id AS taking_id FROM public.core_courseenrolment
        UNION ALL SELECT end_actor_id, end_request, id FROM public.core_courseenrolment WHERE end_request IS NOT NULL
        UNION ALL SELECT actor_id, request, taking_id FROM public.core_personalextension
        UNION ALL SELECT actor_id, request, taking_id FROM public.core_personalfinaldate
        UNION ALL SELECT actor_id, request, taking_id FROM public.core_personalfinish
        UNION ALL SELECT actor_id, request, taking_id FROM public.core_coursewithdrawal
    ) receipts GROUP BY person, request HAVING count(*)>1 LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'Conflicting requests involving Course taking % need Human Governor review.', collision
            USING ERRCODE='23514', CONSTRAINT='sc_history_review';
    END IF;
END;
$inventory$;
"""

PROTECT = r"""
-- Visible uncommitted rows are ours. Account for released savepoints and xid wrap.
CREATE FUNCTION public.sc_pending_row(stamp xid) RETURNS boolean
LANGUAGE sql VOLATILE SET search_path = pg_catalog AS $pending$
    SELECT CASE WHEN stamp::text::bigint<3 OR delta>=2147483648 THEN false
                ELSE pg_xact_status((top_id+delta)::text::xid8)='in progress' END
    FROM (SELECT pg_current_xact_id()::text::numeric AS top_id) t
    CROSS JOIN LATERAL (SELECT mod(stamp::text::bigint-mod(top_id,4294967296)+4294967296,4294967296) AS delta) d
$pending$;

CREATE OR REPLACE FUNCTION public.sc_e_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $booking$
DECLARE
    sc_at timestamptz;
    sc_delivery public.core_scheduledcourse;
    host public.core_livingorganism;
    selected public.core_courserelease;
    target public.core_courseplacement;
    revision public.core_deliveryreading;
    course_key bigint;
    owner_key bigint;
    prior_taking public.core_courseenrolment;
    lifecycle record;
    occupied bigint;
BEGIN
    IF TG_OP='UPDATE' THEN
        -- Keep the named diagnostics for attempts to rewrite an acceptance or its end.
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
        RAISE EXCEPTION 'sc_keep_history' USING ERRCODE='23514', CONSTRAINT='sc_keep_history';
    END IF;
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'sc_date_isolation' USING ERRCODE='23514', CONSTRAINT='sc_date_isolation';
    END IF;
    IF NEW.occurred_at IS NOT NULL OR NEW.recorded_at IS NOT NULL THEN
        RAISE EXCEPTION 'sc_date_clock' USING ERRCODE='23514', CONSTRAINT='sc_date_clock';
    END IF;
    IF NEW.actor_id IS DISTINCT FROM NEW.learner_id OR NEW.enterer_id IS DISTINCT FROM NEW.learner_id THEN
        RAISE EXCEPTION 'sc_self' USING ERRCODE='23514', CONSTRAINT='sc_self';
    END IF;
    IF public.text_is_blank(NEW.authority) OR NEW.fingerprint IS NOT NULL THEN
        RAISE EXCEPTION 'sc_e_proof' USING ERRCODE='23514', CONSTRAINT='sc_e_proof';
    END IF;
    IF num_nonnulls(NEW.ended_at, NEW.end_kind, NEW.end_actor_id, NEW.end_request,
                    NEW.end_authority, NEW.end_fingerprint)<>0
       OR public.text_is_blank(NEW.consent_text) THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;

    -- Derive the host and Course from the scheduled run, never from the submitted release.
    PERFORM 1 FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
      WHERE i.id=NEW.learner_id AND i.access_state='active' AND u.is_active FOR NO KEY UPDATE OF i,u;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    SELECT lo.* INTO host FROM public.core_scheduledcourse d
      JOIN public.core_courserelease r ON r.id=d.starting_release_id
      JOIN public.core_courseplacement p ON p.id=r.placement_id
      JOIN public.core_curriculumversion cv ON cv.id=p.introduced_in_id
      JOIN public.core_curriculum cu ON cu.id=cv.curriculum_id
      JOIN public.core_livingorganism lo ON lo.id=cu.organisation_id
      WHERE d.id=NEW.delivery_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    PERFORM public.s015_lock_organisms(ARRAY[host.organism_id]);
    PERFORM 1 FROM public.core_livingorganism WHERE id=host.id FOR UPDATE;
    PERFORM 1 FROM public.core_educationauthority WHERE organisation_id=host.id FOR UPDATE;
    SELECT p.course_id, hd.owner_id INTO course_key, owner_key
      FROM public.core_scheduledcourse d
      JOIN public.core_courserelease r ON r.id=d.starting_release_id
      JOIN public.core_courseplacement p ON p.id=r.placement_id
      JOIN public.core_curriculumversion cv ON cv.id=p.introduced_in_id
      JOIN LATERAL (SELECT v.owner_id FROM public.core_curriculumversion v
                    WHERE v.curriculum_id=cv.curriculum_id ORDER BY v.number DESC LIMIT 1) hd ON true
      WHERE d.id=NEW.delivery_id;
    PERFORM 1 FROM public.core_circle
      WHERE id=owner_key AND parent_organism_id=host.id FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    SELECT * INTO target FROM public.core_courseplacement WHERE course_id=course_key FOR NO KEY UPDATE;
    PERFORM 1 FROM public.core_course WHERE id=course_key FOR NO KEY UPDATE;
    SELECT r.* INTO selected FROM public.core_courserelease r
      WHERE r.id=NEW.accepted_release_id AND r.placement_id=target.id
        AND NOT public.sc_pending_row(r.xmin) FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    PERFORM 1 FROM public.core_coursecollectionrevision src WHERE src.id=selected.collection_id
      AND src.placement_id=target.id AND NOT public.sc_pending_row(src.xmin) FOR NO KEY UPDATE;
    IF NOT FOUND OR selected.size<=0 OR selected.delivery_grant IS NULL OR
       (SELECT count(*) FROM public.core_coursereleaseitem WHERE release_id=selected.id)<>selected.size THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    SELECT d.* INTO sc_delivery FROM public.core_scheduledcourse d
      WHERE d.id=NEW.delivery_id AND NOT public.sc_pending_row(d.xmin) FOR UPDATE;
    IF NOT FOUND OR sc_delivery.starting_release_id<>selected.id OR sc_delivery.release_policy<>'PINNED'
       OR sc_delivery.audience<>'ORGANISATION_MEMBERS' OR sc_delivery.release_setting<>'ALL_AT_ENROLMENT'
       OR sc_delivery.calendar_zone IS DISTINCT FROM 'UTC' OR sc_delivery.opens_on IS NULL
       OR (sc_delivery.delivery_mode='SELF_DELIVERED' AND (
           sc_delivery.seat_cap IS NOT NULL OR sc_delivery.starts_at IS NOT NULL OR sc_delivery.ends_at IS NOT NULL
           OR sc_delivery.starts_on IS NOT NULL OR sc_delivery.ends_on IS NOT NULL OR sc_delivery.class_zone IS NOT NULL
           OR EXISTS (SELECT FROM public.core_courserelease r WHERE r.placement_id=target.id AND r.number>selected.number)
           OR EXISTS (SELECT FROM public.core_scheduledcourse d WHERE d.starting_release_id=selected.id
                      AND d.delivery_mode='SELF_DELIVERED' AND d.id<>sc_delivery.id)))
       OR (sc_delivery.delivery_mode='EDUCATOR_LED' AND
           (sc_delivery.available_until IS NOT NULL OR sc_delivery.class_zone IS NULL
            OR (SELECT count(*) FROM public.core_scheduledclass sc WHERE sc.delivery_id=NEW.delivery_id)<>selected.size
            OR NOT EXISTS (SELECT FROM public.core_deliveryeducator a WHERE a.delivery_id=NEW.delivery_id)
            OR EXISTS (SELECT FROM public.core_coursereleaseitem i
                       WHERE i.release_id=selected.id AND NOT EXISTS (
                         SELECT FROM public.core_scheduledclass sc WHERE sc.delivery_id=NEW.delivery_id
                           AND sc.item_id=i.id AND sc.starts_at>=sc_delivery.starts_at
                           AND sc.ends_at<=sc_delivery.ends_at)))) THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    PERFORM e.id FROM public.core_courseenrolment e
      JOIN public.core_courserelease r ON r.id=e.accepted_release_id
      WHERE e.learner_id=NEW.learner_id AND r.placement_id=target.id
      ORDER BY e.id FOR NO KEY UPDATE OF e;
    SELECT * INTO revision FROM public.core_deliveryreading WHERE id=NEW.reading_revision_id;
    PERFORM res.id FROM public.core_libraryresource res
      JOIN public.core_librarydocument doc ON doc.resource_id=res.id
      WHERE doc.document_key IN (
         SELECT i.document_id FROM public.core_deliveryreadingitem i WHERE i.revision_id=revision.id)
      ORDER BY res.id FOR UPDATE OF res;

    sc_at := public.intevia_clock_instant();
    NEW.occurred_at := sc_at;
    NEW.recorded_at := sc_at;
    IF sc_at < sc_delivery.occurred_at OR sc_at < selected.occurred_at OR sc_at < revision.occurred_at
       OR sc_at < (sc_delivery.opens_on::timestamp AT TIME ZONE 'UTC') THEN
        RAISE EXCEPTION 'sc_opening' USING ERRCODE='23514', CONSTRAINT='sc_opening';
    END IF;
    IF sc_at >= sc_delivery.ends_at OR (sc_at AT TIME ZONE 'UTC')::date>sc_delivery.available_until THEN
        RAISE EXCEPTION 'sc_closed' USING ERRCODE='23514', CONSTRAINT='sc_closed';
    END IF;
    IF (sc_delivery.delivery_mode='SELF_DELIVERED' AND
        (NEW.multiplier IS DISTINCT FROM 3 OR NEW.policy_source IS DISTINCT FROM 'DEFAULT'))
       OR NEW.accepted_on IS NULL THEN
        RAISE EXCEPTION 'sc_date_plan' USING ERRCODE='23514', CONSTRAINT='sc_date_plan';
    END IF;
    IF NEW.accepted_on <> (sc_at AT TIME ZONE 'UTC')::date THEN
        RAISE EXCEPTION 'sc_date_midnight' USING ERRCODE='23514', CONSTRAINT='sc_date_midnight';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM public.core_courserelease rel
        JOIN public.core_courseplacement plc ON plc.id=rel.placement_id
        JOIN public.core_curriculumversion origin ON origin.id=plc.introduced_in_id
        JOIN public.core_curriculum cur ON cur.id=origin.curriculum_id
        JOIN LATERAL (SELECT cv.id,cv.owner_id,cv.xmin AS creating FROM public.core_curriculumversion cv
                       WHERE cv.curriculum_id=cur.id ORDER BY cv.number DESC LIMIT 1) hd ON true
        JOIN public.core_curriculumcourse link ON link.revision_id=hd.id AND link.placement_id=plc.id
        JOIN public.core_circle own ON own.id=hd.owner_id AND own.parent_organism_id=cur.organisation_id
        JOIN public.core_courseversiondetail det ON det.version_id=rel.definition_id AND det.placement_id=plc.id
        JOIN public.core_courseversiondisposition pin ON pin.id=rel.retention_id AND pin.kind='RETAIN'
          AND pin.version_id=det.version_id AND pin.detail_fingerprint=det.payload_fingerprint
        WHERE rel.id=NEW.accepted_release_id AND det.evaluation_purpose=NEW.evaluation_purpose
          AND det.grammar='simple Markdown 1' AND det.delivery_mode=sc_delivery.delivery_mode AND cur.organisation_id=host.id
          AND NOT public.sc_pending_row(hd.creating) AND NOT public.sc_pending_row(link.xmin)
          AND public.s015_fold_effective_state('core_livingorganism',cur.organisation_id,sc_at,sc_at)='ACTIVE'
          AND public.s015_fold_effective_state('core_circle',own.id,sc_at,sc_at)='ACTIVE'
          AND NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=plc.id)
          AND own.id=NEW.outcome_circle_id AND own.id=owner_key
          AND EXISTS (SELECT FROM public.core_organismmembership mem
                WHERE mem.id=NEW.membership_id AND mem.identity_id=NEW.learner_id
                  AND mem.living_organism_id=cur.organisation_id AND mem.state='ACTIVE'
                  AND public.s015_fold_effective_state('core_organismmembership',mem.id,sc_at,sc_at)='ACTIVE')
          AND num_nonnulls(NEW.explanation_document_id, NEW.explanation_publication)=0
          AND EXISTS (
              SELECT FROM public.core_deliveryreading rev
              WHERE rev.delivery_id=NEW.delivery_id AND rev.id=NEW.reading_revision_id
                AND CASE WHEN sc_delivery.delivery_mode='SELF_DELIVERED'
                    THEN rev.personal AND rev.actor_id=NEW.learner_id
                         AND NOT EXISTS (SELECT FROM public.core_courseenrolment used
                                         WHERE used.reading_revision_id=rev.id)
                         AND rev.source_revision_id=rel.collection_id AND public.sc_pending_row(rev.xmin)
                    ELSE NOT rev.personal AND NOT public.sc_pending_row(rev.xmin)
                         AND rev.source_revision_id=rel.collection_id AND NOT EXISTS (
                        SELECT FROM public.core_deliveryreading nxt WHERE nxt.predecessor_id=rev.id)
                END)
    ) THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    -- Check the entire private root before accepting it.
    IF revision.size<>(SELECT count(*) FROM public.core_deliveryreadingitem i WHERE i.revision_id=revision.id)
       OR (revision.personal AND EXISTS (
            SELECT FROM public.core_coursecollectionitem src
            WHERE src.revision_id=selected.collection_id AND NOT EXISTS (
               SELECT FROM public.core_deliveryreadingitem i WHERE i.revision_id=revision.id
                 AND i.position=src.position AND i.document_id=src.document_id
                 AND i.session_id IS NOT DISTINCT FROM src.session_id AND i.level=src.level
                 AND i.declarations=src.declarations))) THEN
        RAISE EXCEPTION 'sc_e_guard' USING ERRCODE='23514', CONSTRAINT='sc_e_guard';
    END IF;
    IF EXISTS (SELECT FROM public.core_personalextension WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_personalfinaldate WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_personalfinish WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_coursewithdrawal WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_courseenrolment WHERE end_actor_id=NEW.actor_id AND end_request=NEW.request)
       OR EXISTS (SELECT FROM public.core_courseenrolment WHERE request=NEW.request
                   AND (actor_id=NEW.actor_id OR learner_id=NEW.learner_id)) THEN
        RAISE EXCEPTION 'sc_e_retry' USING ERRCODE='23514', CONSTRAINT='sc_e_retry';
    END IF;

    -- Validate the supplied calendar exactly using the same fold as the reader.
    SELECT * INTO STRICT lifecycle FROM public.sc_taking_state(NEW,sc_at);
    IF lifecycle.status IS DISTINCT FROM 'LIVE' THEN
        RAISE EXCEPTION 'sc_date_plan' USING ERRCODE='23514', CONSTRAINT='sc_date_plan';
    END IF;
    -- Only this learner's history is folded. Visible earlier inserts in this transaction count.
    FOR prior_taking IN SELECT e.* FROM public.core_courseenrolment e
      JOIN public.core_courserelease r ON r.id=e.accepted_release_id
      WHERE e.learner_id=NEW.learner_id AND r.placement_id=target.id ORDER BY e.id
    LOOP
        SELECT * INTO STRICT lifecycle FROM public.sc_taking_state(prior_taking,sc_at);
        IF lifecycle.status='LIVE' THEN
            RAISE EXCEPTION 'sc_live' USING ERRCODE='23505', CONSTRAINT='sc_live';
        END IF;
    END LOOP;
    IF sc_delivery.seat_cap IS NOT NULL THEN
        SELECT count(*) INTO occupied FROM public.core_courseenrolment e
        WHERE e.delivery_id=sc_delivery.id
          AND (e.ended_at IS NULL OR e.ended_at>sc_at)
          AND NOT EXISTS (SELECT FROM public.core_coursewithdrawal w WHERE w.taking_id=e.id
                          AND w.occurred_at<=sc_at AND w.recorded_at<=sc_at);
        IF occupied>=sc_delivery.seat_cap THEN
            RAISE EXCEPTION 'sc_full' USING ERRCODE='23514', CONSTRAINT='sc_full';
        END IF;
    END IF;
    IF (public.intevia_clock_instant() AT TIME ZONE 'UTC')::date<>NEW.accepted_on THEN
        RAISE EXCEPTION 'sc_date_midnight' USING ERRCODE='23514', CONSTRAINT='sc_date_midnight';
    END IF;
    RETURN NEW;
END;
$booking$;

-- Keep the original parent shape guard. Serialize all child edits with the same run.
CREATE FUNCTION public.sc_booked_calendar() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $freeze$
DECLARE
    run public.core_scheduledcourse;
BEGIN
    IF TG_TABLE_NAME='core_scheduledcourse' THEN
        run := OLD;
    ELSE
        IF TG_OP='UPDATE' AND NEW.delivery_id<>OLD.delivery_id THEN
            RAISE EXCEPTION 'sc_d_guard' USING ERRCODE='23514', CONSTRAINT='sc_d_guard';
        END IF;
        SELECT * INTO run FROM public.core_scheduledcourse
          WHERE id=CASE WHEN TG_OP='INSERT' THEN NEW.delivery_id ELSE OLD.delivery_id END FOR UPDATE;
    END IF;
    IF run.id IS NULL OR EXISTS (SELECT FROM public.core_courseenrolment WHERE delivery_id=run.id)
       OR (TG_OP<>'INSERT' AND public.intevia_clock_instant()>=(run.opens_on::timestamp AT TIME ZONE 'UTC')) THEN
        RAISE EXCEPTION 'sc_d_guard' USING ERRCODE='23514', CONSTRAINT='sc_d_guard';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$freeze$;
CREATE TRIGGER sc_booked_calendar BEFORE UPDATE ON public.core_scheduledcourse
FOR EACH ROW EXECUTE FUNCTION public.sc_booked_calendar();
CREATE TRIGGER sc_booked_calendar BEFORE INSERT OR UPDATE OR DELETE ON public.core_scheduledclass
FOR EACH ROW EXECUTE FUNCTION public.sc_booked_calendar();
CREATE TRIGGER sc_keep_history BEFORE TRUNCATE ON public.core_scheduledclass
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();

-- Use the existing named enrolment roles, never invent a deployment role or grant to PUBLIC.
DO $access$
DECLARE
    permission record;
BEGIN
    FOR permission IN
        SELECT DISTINCT g.grantee, g.privilege_type
        FROM information_schema.role_table_grants g
        WHERE g.table_schema='public' AND g.table_name='core_courseenrolment'
          AND g.privilege_type IN ('SELECT','INSERT') AND g.grantee<>'PUBLIC'
          -- The owner holds these rights already, and Fly Managed Postgres refuses any GRANT to its own schema_admin.
          AND g.grantee::text <> (SELECT t.tableowner::text FROM pg_catalog.pg_tables t
                                  WHERE t.schemaname='public' AND t.tablename='core_courseenrolment')
    LOOP
        EXECUTE format('GRANT %s ON TABLE public.core_personalextension, public.core_personalfinaldate,
                       public.core_personalfinish, public.core_coursewithdrawal, public.core_coursedateobservation TO %I',
                       permission.privilege_type,permission.grantee);
        EXECUTE format('GRANT EXECUTE ON FUNCTION public.sc_pending_row(xid) TO %I',permission.grantee);
        IF permission.privilege_type='SELECT' THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION public.sc_taking_state(public.core_courseenrolment,timestamptz)
                            TO %I', permission.grantee);
        END IF;
    END LOOP;
END;
$access$;
"""


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("core", "0166_course_offers")]
    operations = [
        migrations.RunSQL(PREFLIGHT),
        migrations.AlterField("courseenrolment", "fingerprint",
                              models.CharField(max_length=64, null=True, blank=True)),
        migrations.AlterField("deliveryreading", "fingerprint",
                              models.CharField(max_length=64, null=True, blank=True)),
        migrations.AddConstraint("deliveryreading", models.CheckConstraint(
            condition=models.Q(personal=True) | models.Q(fingerprint__isnull=False), name="sc_shared_reading_proof")),
        migrations.AddIndex("courseenrolment", models.Index(fields=["learner", "delivery"], name="sc_learner_run")),
        migrations.AddIndex("courseenrolment", models.Index(fields=["learner", "occurred_at"], name="sc_learner_time")),
        migrations.RunSQL(PROTECT),
        migrations.RemoveConstraint("courseenrolment", "sc_live"),
    ]
