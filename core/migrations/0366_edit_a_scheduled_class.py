"""A scheduled class can be edited, and who it concerns is told (direction 242, capture YZ).

Two guard functions are replaced. The dates of a class used to stand fixed from the moment its enrolment opened.
They stand fixed from the first enrolment, by the Human Governor's word of 25 December 2026. Its name and its
number of places may change after that too. Nothing else in a scheduled class becomes writable, and a class with
an enrolment refuses new dates here as before.

One ordinary table of plain data says who changed a class, when and what (house rule KQ: no guard, no trigger).
Forward-only (practice item 340)."""

import uuid

import django.db.models.deletion
from django.db import migrations, models

GUARDS = r"""
CREATE OR REPLACE FUNCTION public.sc_d_guard()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
DECLARE
    sc_review boolean;
    sc_top numeric := pg_current_xact_id()::text::numeric;
    sc_at timestamptz := public.intevia_clock_statement();
BEGIN
    -- What an edit of a class may change: the five calendar values, its time zone, its name and its number
    -- of places. sc_booked_calendar allows the first two only until somebody enrols. The controlled writer
    -- checks who edits, the full item set and the places already taken, with this row locked.
    IF TG_OP = 'UPDATE' THEN
        IF OLD.delivery_mode='EDUCATOR_LED' AND OLD.calendar_zone='UTC'
           AND OLD.opens_on IS NOT NULL AND OLD.starts_on IS NOT NULL AND OLD.ends_on IS NOT NULL
           AND OLD.class_zone IS NOT NULL AND OLD.reviewed_input IS NOT NULL
           AND NEW.class_zone IS NOT NULL AND (NEW.seat_cap IS NULL OR NEW.seat_cap > 0)
           AND NEW.opens_on <= NEW.ends_on AND NEW.starts_on <= NEW.ends_on
           AND NEW.starts_at = (NEW.starts_on::timestamp AT TIME ZONE 'UTC')
           AND NEW.ends_at = ((NEW.ends_on + 1)::timestamp AT TIME ZONE 'UTC')
           AND (to_jsonb(NEW) - ARRAY['opens_on','starts_on','ends_on','starts_at','ends_at',
                                  'class_zone','cohort_ref','seat_cap'])
             = (to_jsonb(OLD) - ARRAY['opens_on','starts_on','ends_on','starts_at','ends_at',
                                  'class_zone','cohort_ref','seat_cap'])
        THEN
            RETURN NEW;
        END IF;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'sc_d_guard' USING ERRCODE='23514', CONSTRAINT='sc_d_guard';
    END IF;
    -- A legacy digest is proof only on the office branch below.
    sc_review := (
        jsonb_typeof(NEW.reviewed_input) = 'object'
        AND jsonb_typeof(NEW.reviewed_input->'plan') = 'object'
        AND jsonb_typeof(NEW.reviewed_input->'reviewed') = 'array'
        AND NEW.reviewed_input->'reviewed' <> '[]'::jsonb
        AND NEW.reviewed_input->'plan'->>'delivery_mode' = 'EDUCATOR_LED'
    ) IS TRUE;
    IF public.text_is_blank(NEW.authority) OR (
        NEW.delivery_mode='EDUCATOR_LED' AND NEW.fingerprint IS NULL AND NOT sc_review
    ) THEN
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
        CROSS JOIN LATERAL (SELECT CASE WHEN rel.xmin::text::bigint < 3 OR mod(rel.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296) >= 2147483648 THEN false
                 ELSE pg_xact_status((sc_top + mod(rel.xmin::text::bigint - mod(sc_top, 4294967296) + 4294967296, 4294967296))::text::xid8) = 'in progress' END AS pending) seal
        WHERE rel.id=NEW.starting_release_id AND det.evaluation_purpose=NEW.evaluation_purpose
          AND (NEW.delivery_mode<>'EDUCATOR_LED' OR NEW.fingerprint IS NOT NULL
               OR NEW.reviewed_input->>'release'=rel.reference::text)
          -- A committed legacy menu must carry its original digest. Only the
          -- matching self publication in the release transaction can omit it.
          AND ((NOT seal.pending AND (NEW.delivery_mode='EDUCATOR_LED' OR NEW.fingerprint IS NOT NULL))
               OR (seal.pending AND NEW.delivery_mode='SELF_DELIVERED' AND det.delivery_mode=NEW.delivery_mode
                   AND rel.actor_id=NEW.actor_id AND rel.request=NEW.request
                   AND NEW.enterer_id=rel.enterer_id AND NEW.occurred_at=rel.occurred_at
                   AND rel.delivery_grant IS NOT NULL AND NEW.opens_on IS NOT NULL
                   AND det.estimated_duration_days>0 AND NEW.calendar_zone='UTC'
                   AND NEW.starts_at IS NULL AND NEW.ends_at IS NULL
                   AND NEW.release_policy='PINNED'))
          AND public.s015_fold_effective_state('core_livingorganism',cur.organisation_id,sc_at,sc_at)='ACTIVE'
          AND public.s015_fold_effective_state('core_circle',own.id,sc_at,sc_at)='ACTIVE'
          AND NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=plc.id)
          AND NOT EXISTS (SELECT FROM public.core_courserelease newer
                          WHERE newer.placement_id=plc.id AND newer.number>rel.number) AND (public.edu_clear_office(plc.id,NEW.actor_id,sc_at)=own.circle_uuid
               OR (NEW.delivery_mode='EDUCATOR_LED' AND det.delivery_mode=NEW.delivery_mode
                   AND sc_review AND NEW.reviewed_input->>'release'=rel.reference::text
                   AND NEW.actor_id=NEW.enterer_id
                   AND det.educator_id=NEW.actor_id AND rel.delivery_grant IS NOT NULL
                   AND EXISTS (SELECT FROM public.core_organismmembership m
                     JOIN public.core_circleparticipation cp ON cp.membership_id=m.id AND cp.circle_id=own.id
                     WHERE cp.effective_at<=sc_at AND cp.received_at<=sc_at AND cp.recorded_at<=sc_at
                       AND NOT EXISTS (SELECT FROM public.core_circleparticipationend ce
                                       WHERE ce.participation_id=cp.id AND ce.effective_at<=sc_at
                                         AND ce.received_at<=sc_at AND ce.recorded_at<=sc_at)
                       AND m.identity_id=NEW.actor_id AND m.living_organism_id=cur.organisation_id
                       AND m.state='ACTIVE'
                       AND public.s015_fold_effective_state('core_organismmembership',m.id,sc_at,sc_at)='ACTIVE')))
    ) THEN
        RAISE EXCEPTION 'sc_d_guard' USING ERRCODE='23514', CONSTRAINT='sc_d_guard';
    END IF;
    RETURN NEW;
END;
$function$;

CREATE OR REPLACE FUNCTION public.sc_booked_calendar()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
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
    -- Once somebody has enrolled, only the name and the number of places of the class may change.
    IF TG_TABLE_NAME='core_scheduledcourse' AND TG_OP='UPDATE'
       AND (to_jsonb(NEW) - ARRAY['cohort_ref','seat_cap']) = (to_jsonb(OLD) - ARRAY['cohort_ref','seat_cap']) THEN
        RETURN NEW;
    END IF;
    IF run.id IS NULL OR EXISTS (SELECT FROM public.core_courseenrolment WHERE delivery_id=run.id)
       OR (TG_OP='DELETE' AND public.intevia_clock_instant()>=(run.opens_on::timestamp AT TIME ZONE 'UTC')) THEN
        RAISE EXCEPTION 'sc_d_guard' USING ERRCODE='23514', CONSTRAINT='sc_d_guard';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$function$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0365_an_ended_nomination_appoints_nobody"),
    ]

    operations = [
        migrations.RunSQL(GUARDS, elidable=False),
        migrations.CreateModel(
            name="ScheduledClassChange",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("delivery", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                               to="core.scheduledcourse")),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                            to="core.identity")),
                ("changed_at", models.DateTimeField()),
                ("what", models.CharField(max_length=200)),
            ],
            options={"default_permissions": ()},
        ),
    ]
