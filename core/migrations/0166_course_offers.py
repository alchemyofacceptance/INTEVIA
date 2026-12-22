"""Expand Course offers for released availability, duration and one-run teaching interest and complete class calendars."""

import uuid
from typing import ClassVar

from django.db import migrations, models
from django.db.models import Q

# Existing guard, with narrow paths for publication in the release transaction
# and the released Educator. The locked writer verifies the grant and Circle place.
OFFER = r"""
CREATE OR REPLACE FUNCTION public.sc_d_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $sc$
DECLARE
    sc_review boolean;
    sc_top numeric := pg_current_xact_id()::text::numeric;
    sc_at timestamptz := public.intevia_clock_statement();
BEGIN
    -- The only mutable parent facts are the five calendar values. The
    -- controlled writer checks appointment, full item set and the final cut.
    IF TG_OP = 'UPDATE' THEN
        IF OLD.delivery_mode='EDUCATOR_LED' AND OLD.calendar_zone='UTC'
           AND OLD.opens_on IS NOT NULL AND OLD.starts_on IS NOT NULL AND OLD.ends_on IS NOT NULL
           AND OLD.class_zone IS NOT NULL AND OLD.reviewed_input IS NOT NULL
           AND sc_at < (OLD.opens_on::timestamp AT TIME ZONE 'UTC')
           AND NEW.opens_on <= NEW.ends_on AND NEW.starts_on <= NEW.ends_on
           AND NEW.starts_at = (NEW.starts_on::timestamp AT TIME ZONE 'UTC')
           AND NEW.ends_at = ((NEW.ends_on + 1)::timestamp AT TIME ZONE 'UTC')
           AND (to_jsonb(NEW) - ARRAY['opens_on','starts_on','ends_on','starts_at','ends_at'])
             = (to_jsonb(OLD) - ARRAY['opens_on','starts_on','ends_on','starts_at','ends_at'])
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
$sc$;
"""


TAKING_DATES = r"""
-- The caller must already have authorised these acceptances. This projection
-- grants no access, changes no rows and takes no row locks, including on lists.
CREATE FUNCTION public.sc_taking_state(taking public.core_courseenrolment, as_of timestamptz)
RETURNS TABLE (
    status text, phase text, expected_on date, final_on date, ends_at timestamptz,
    last_day date, cause text, boundary text, moves integer, earliest_on date, latest_on date,
    actual_start timestamptz, actual_end date
)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog AS $state$
DECLARE
    menu public.core_scheduledcourse;
    detail public.core_courseversiondetail;
    fixed public.core_personalfinaldate;
    last_move date;
    cut_day date;
    limit_day date;
    stop_at timestamptz;
    reason text;
    is_self boolean;
    began timestamptz;
BEGIN
    IF as_of IS NULL OR NOT isfinite(as_of) OR taking.occurred_at IS NULL
       OR as_of < taking.occurred_at OR as_of < taking.recorded_at THEN
        RAISE EXCEPTION 'sc_date_cut' USING ERRCODE='23514', CONSTRAINT='sc_date_cut';
    END IF;
    -- An old, explicit end remains history even without a recoverable plan.
    IF taking.recorded_at IS NULL AND taking.ended_at <= as_of
       AND taking.end_kind IN ('WITHDRAWN','COMPLETED') THEN
        status := CASE WHEN taking.end_kind='WITHDRAWN' THEN 'WITHDRAWN' ELSE 'ENDED' END;
        phase := 'HISTORY';
        cause := taking.end_kind;
        ends_at := taking.ended_at;
        boundary := 'INSTANT';
        RETURN NEXT;
        RETURN;
    END IF;
    SELECT d.* INTO menu FROM public.core_scheduledcourse d WHERE d.id=taking.delivery_id;
    SELECT v.* INTO detail FROM public.core_courserelease r
        JOIN public.core_courseversiondetail v ON v.version_id=r.definition_id AND v.placement_id=r.placement_id
        JOIN public.core_courserelease first_release ON first_release.id=menu.starting_release_id
        WHERE r.id=taking.accepted_release_id AND first_release.placement_id=r.placement_id;
    IF NOT FOUND OR taking.recorded_at IS NULL OR taking.recorded_at < taking.occurred_at
       OR taking.calendar_zone IS NULL OR taking.calendar_zone IS DISTINCT FROM menu.calendar_zone
       OR taking.accepted_on IS DISTINCT FROM (taking.occurred_at AT TIME ZONE taking.calendar_zone)::date
       OR menu.opens_on IS NULL OR taking.accepted_on < menu.opens_on
       OR taking.duration_days IS DISTINCT FROM detail.estimated_duration_days
       OR taking.duration_days <= 0 OR detail.delivery_mode IS DISTINCT FROM menu.delivery_mode THEN
        RAISE EXCEPTION 'sc_date_plan' USING ERRCODE='23514', CONSTRAINT='sc_date_plan';
    END IF;
    cut_day := (as_of AT TIME ZONE taking.calendar_zone)::date;
    is_self := menu.delivery_mode='SELF_DELIVERED';
    IF is_self THEN
        IF taking.duration_days IS NULL OR taking.multiplier IS NULL OR taking.multiplier < 1
           OR taking.policy_source IS NULL OR public.text_is_blank(taking.policy_source)
           OR (taking.policy_source='DEFAULT' AND taking.multiplier<>3)
           OR menu.available_until < menu.opens_on
           OR taking.duration_days >= date '9999-12-31' - coalesce(menu.available_until, menu.opens_on)
           OR taking.planned_start IS NOT NULL OR taking.scheduled_last IS NOT NULL
           OR (menu.available_until IS NOT NULL AND taking.accepted_on > menu.available_until)
           OR taking.original_expected IS DISTINCT FROM taking.accepted_on + taking.duration_days
           OR taking.outer_day IS DISTINCT FROM taking.accepted_on + taking.duration_days * taking.multiplier
           OR taking.outer_day > date '9999-12-31' - 28 THEN
            RAISE EXCEPTION 'sc_date_personal' USING ERRCODE='23514', CONSTRAINT='sc_date_personal';
        END IF;
        SELECT max(m.chosen_on), count(*)::int INTO last_move, moves
          FROM public.core_personalextension m WHERE m.taking_id=taking.id
            AND m.occurred_at<=as_of AND m.recorded_at<=as_of;
        expected_on := coalesce(last_move, taking.original_expected);
        SELECT f.* INTO fixed FROM public.core_personalfinaldate f WHERE f.taking_id=taking.id
            AND f.occurred_at<=as_of AND f.recorded_at<=as_of;
        IF FOUND THEN
            moves := moves+1;
            phase := 'FIXED';
            final_on := fixed.chosen_on;
            cause := 'FIXED';
        ELSE
            final_on := expected_on + 27;
            cause := 'NOTICE';
            IF cut_day <= expected_on THEN
                phase := 'EXPECTED';
                earliest_on := expected_on+1;
                latest_on := taking.outer_day;
            ELSE
                phase := 'NOTICE';
                earliest_on := cut_day;
                latest_on := least(cut_day + 27, taking.outer_day);
            END IF;
            IF earliest_on > latest_on THEN
                earliest_on := NULL;
                latest_on := NULL;
            END IF;
        END IF;
        limit_day := final_on;
        began := taking.occurred_at;
    ELSE
        IF menu.delivery_mode <> 'EDUCATOR_LED' OR taking.planned_start IS NULL
           OR taking.scheduled_last IS NULL OR taking.planned_start > taking.scheduled_last
           OR taking.scheduled_last >= date '9999-12-31' OR taking.accepted_on > taking.scheduled_last
           OR taking.planned_start IS DISTINCT FROM menu.starts_on
           OR taking.scheduled_last IS DISTINCT FROM menu.ends_on
           OR taking.original_expected IS DISTINCT FROM taking.planned_start + taking.duration_days
           OR taking.original_expected > date '9999-12-31'
           OR menu.starts_at IS DISTINCT FROM (taking.planned_start::timestamp AT TIME ZONE taking.calendar_zone)
           OR menu.ends_at IS DISTINCT FROM ((taking.scheduled_last+1)::timestamp AT TIME ZONE taking.calendar_zone)
           OR taking.multiplier IS NOT NULL OR taking.outer_day IS NOT NULL OR taking.policy_source IS NOT NULL THEN
            RAISE EXCEPTION 'sc_date_class' USING ERRCODE='23514', CONSTRAINT='sc_date_class';
        END IF;
        phase := 'CLASS';
        cause := 'SCHEDULED';
        limit_day := taking.scheduled_last;
        began := greatest(taking.occurred_at, menu.starts_at);
    END IF;
    ends_at := (limit_day+1)::timestamp AT TIME ZONE taking.calendar_zone;
    last_day := limit_day;
    boundary := 'DATED';
    SELECT event_at, why INTO stop_at, reason FROM (
        SELECT f.occurred_at, 'FINISHED'::text, 1
          FROM public.core_personalfinish f WHERE f.taking_id=taking.id
            AND f.occurred_at<=as_of AND f.recorded_at<=as_of
        UNION ALL
        SELECT w.occurred_at, w.cause, 0 FROM public.core_coursewithdrawal w WHERE w.taking_id=taking.id
            AND w.occurred_at<=as_of AND w.recorded_at<=as_of
        UNION ALL
        SELECT taking.ended_at, taking.end_kind, 0 WHERE taking.ended_at<=as_of
    ) AS acts(event_at, why, priority) ORDER BY event_at, priority LIMIT 1;
    IF stop_at < ends_at THEN
        ends_at := stop_at;
        last_day := (stop_at AT TIME ZONE taking.calendar_zone)::date;
        cause := reason;
        boundary := 'INSTANT';
    END IF;
    IF began <= as_of AND (is_self OR began < ends_at) THEN
        actual_start := began;
    END IF;
    IF as_of >= ends_at THEN
        status := CASE WHEN cause IN ('LEARNER','DEPARTURE','WITHDRAWN') THEN 'WITHDRAWN' ELSE 'ENDED' END;
        phase := status;
        earliest_on := NULL;
        latest_on := NULL;
        IF actual_start IS NOT NULL THEN actual_end := last_day; END IF;
    ELSE
        status := 'LIVE';
        cause := NULL;
    END IF;
    RETURN NEXT;
END;
$state$;

-- Same learner, membership and request domain across the four append-only acts.
CREATE FUNCTION public.sc_taking_act_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $guard$
DECLARE
    enrol public.core_courseenrolment;
    current_view record;
    checked_at timestamptz;
    prior date;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'sc_date_isolation' USING ERRCODE='23514', CONSTRAINT='sc_date_isolation';
    END IF;
    PERFORM 1 FROM public.core_identity i WHERE i.id=NEW.actor_id FOR NO KEY UPDATE;
    SELECT e.* INTO enrol FROM public.core_courseenrolment e WHERE e.id=NEW.taking_id FOR NO KEY UPDATE;
    checked_at := public.intevia_clock_instant();
    IF NOT FOUND OR NEW.actor_id IS DISTINCT FROM enrol.learner_id
       OR NEW.membership_id IS DISTINCT FROM enrol.membership_id
       OR enrol.ended_at IS NOT NULL OR checked_at < enrol.recorded_at THEN
        RAISE EXCEPTION 'sc_date_actor' USING ERRCODE='23514', CONSTRAINT='sc_date_actor';
    END IF;
    IF NEW.occurred_at IS NOT NULL OR NEW.recorded_at IS NOT NULL THEN
        RAISE EXCEPTION 'sc_date_clock' USING ERRCODE='23514', CONSTRAINT='sc_date_clock';
    END IF;
    NEW.occurred_at := checked_at;
    NEW.recorded_at := checked_at;
    IF NEW.decision_on IS DISTINCT FROM (checked_at AT TIME ZONE enrol.calendar_zone)::date THEN
        RAISE EXCEPTION 'sc_date_midnight' USING ERRCODE='23514', CONSTRAINT='sc_date_midnight';
    END IF;
    IF EXISTS (SELECT FROM public.core_personalextension WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_personalfinaldate WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_personalfinish WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_coursewithdrawal WHERE actor_id=NEW.actor_id AND request=NEW.request)
       OR EXISTS (SELECT FROM public.core_courseenrolment WHERE request=NEW.request
                  AND (learner_id=NEW.actor_id OR actor_id=NEW.actor_id))
       OR EXISTS (SELECT FROM public.core_courseenrolment WHERE end_actor_id=NEW.actor_id AND end_request=NEW.request)
       OR EXISTS (SELECT FROM public.core_personalextension WHERE taking_id=NEW.taking_id AND occurred_at>NEW.occurred_at)
       OR EXISTS (SELECT FROM public.core_personalfinaldate WHERE taking_id=NEW.taking_id AND occurred_at>NEW.occurred_at)
    THEN
        RAISE EXCEPTION 'sc_date_request' USING ERRCODE='23514', CONSTRAINT='sc_date_request';
    END IF;
    SELECT * INTO current_view FROM public.sc_taking_state(enrol, checked_at);
    prior := CASE current_view.phase WHEN 'FIXED' THEN current_view.final_on
             WHEN 'CLASS' THEN enrol.scheduled_last ELSE current_view.expected_on END;
    IF current_view.status<>'LIVE' OR current_view.phase IS DISTINCT FROM NEW.prior_phase
       OR prior IS DISTINCT FROM NEW.prior_day
       OR (current_view.phase='CLASS' AND TG_TABLE_NAME<>'core_coursewithdrawal') THEN
        RAISE EXCEPTION 'sc_date_stale' USING ERRCODE='23514', CONSTRAINT='sc_date_stale';
    END IF;
    IF TG_TABLE_NAME IN ('core_personalextension','core_personalfinaldate') THEN
        IF current_view.earliest_on IS NULL OR
           NEW.chosen_on NOT BETWEEN current_view.earliest_on AND current_view.latest_on
           OR (TG_TABLE_NAME='core_personalextension' AND current_view.phase<>'EXPECTED')
           OR (TG_TABLE_NAME='core_personalfinaldate' AND current_view.phase<>'NOTICE') THEN
            RAISE EXCEPTION 'sc_date_choice' USING ERRCODE='23514', CONSTRAINT='sc_date_choice';
        END IF;
        IF TG_TABLE_NAME='core_personalfinaldate' THEN
            IF NEW.earliest_on<>current_view.earliest_on OR NEW.latest_on<>current_view.latest_on
               OR (NEW.chosen_on<current_view.final_on AND NOT NEW.shortening_confirmed) THEN
                RAISE EXCEPTION 'sc_date_confirm' USING ERRCODE='23514', CONSTRAINT='sc_date_confirm';
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$guard$;

CREATE TRIGGER sc_pinned_acceptance BEFORE UPDATE ON public.core_courseenrolment
FOR EACH ROW WHEN (OLD.recorded_at IS NOT NULL) EXECUTE FUNCTION public.sc_keep_history();

CREATE TRIGGER sc_keep_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.core_personalextension
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_taking_act_guard BEFORE INSERT ON public.core_personalextension
FOR EACH ROW EXECUTE FUNCTION public.sc_taking_act_guard();

CREATE TRIGGER sc_keep_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.core_personalfinaldate
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_taking_act_guard BEFORE INSERT ON public.core_personalfinaldate
FOR EACH ROW EXECUTE FUNCTION public.sc_taking_act_guard();

CREATE TRIGGER sc_keep_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.core_personalfinish
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_taking_act_guard BEFORE INSERT ON public.core_personalfinish
FOR EACH ROW EXECUTE FUNCTION public.sc_taking_act_guard();

CREATE TRIGGER sc_keep_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.core_coursewithdrawal
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
CREATE TRIGGER sc_taking_act_guard BEFORE INSERT ON public.core_coursewithdrawal
FOR EACH ROW EXECUTE FUNCTION public.sc_taking_act_guard();

CREATE TRIGGER sc_keep_history BEFORE UPDATE OR DELETE OR TRUNCATE ON public.core_coursedateobservation
FOR EACH STATEMENT EXECUTE FUNCTION public.sc_keep_history();
"""


def _delivery_id():
    return models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)


class Migration(migrations.Migration):
    dependencies: ClassVar[list] = [("core", "0165_course_delivery_mode")]
    operations: ClassVar[list] = [
        migrations.AddField("scheduledcourse", "starts_on", models.DateField(null=True, blank=True)),
        migrations.AddField("scheduledcourse", "ends_on", models.DateField(null=True, blank=True)),
        migrations.AddField("scheduledcourse", "seat_cap", models.IntegerField(null=True, blank=True)),
        migrations.AddField("scheduledcourse", "class_zone", models.TextField(null=True, blank=True)),
        migrations.AlterField("deliveryzone", "fingerprint",
                              models.CharField(max_length=64, null=True, blank=True)),
        migrations.CreateModel(
            name="ScheduledClass",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("delivery", models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="classes")),
                ("item", models.ForeignKey("core.coursereleaseitem", on_delete=models.PROTECT, related_name="+")),
                ("starts_at", models.DateTimeField()),
                ("ends_at", models.DateTimeField()),
            ],
            options={"default_permissions": (), "constraints": [
                models.UniqueConstraint(fields=("delivery", "item"), name="scheduled_class_item"),
                models.CheckConstraint(condition=Q(ends_at__gt=models.F("starts_at")), name="scheduled_class_order"),
            ]},
        ),
        migrations.AddField("courseversiondetail", "estimated_duration_days",
                            models.IntegerField(null=True, blank=True)),
        migrations.AddField("scheduledcourse", "opens_on", models.DateField(null=True, blank=True)),
        migrations.AddField("scheduledcourse", "available_until", models.DateField(null=True, blank=True)),
        migrations.AddField("scheduledcourse", "calendar_zone", models.TextField(null=True, blank=True)),
        migrations.AddField("scheduledcourse", "reviewed_input", models.JSONField(null=True, blank=True)),
        # sc_d_proof and sc_a_proof still reject blank authority or a malformed
        # present digest. TRUE AND UNKNOWN passes CHECK when the digest is NULL.
        migrations.AlterField("scheduledcourse", "fingerprint",
                              models.CharField(max_length=64, null=True, blank=True)),
        migrations.AlterField("deliveryeducator", "fingerprint",
                              models.CharField(max_length=64, null=True, blank=True)),
        migrations.CreateModel(
            name="CourseTeachingInterest",
            fields=[
                ("class_zone", models.TextField(null=True, blank=True)),
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("release", models.ForeignKey("core.courserelease", on_delete=models.PROTECT, related_name="+")),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("membership", models.ForeignKey("core.organismmembership", on_delete=models.PROTECT, related_name="+")),
                ("participation", models.UUIDField()),
                ("grant", models.UUIDField()),
                ("offered_at", models.DateTimeField()),
                ("closed_at", models.DateTimeField(null=True, blank=True)),
                ("appointment", models.OneToOneField("core.deliveryeducator", on_delete=models.PROTECT,
                                                      related_name="+", null=True, blank=True)),
            ],
            options={"default_permissions": (), "constraints": [
                models.UniqueConstraint(fields=("release", "actor"), condition=Q(closed_at__isnull=True),
                                        name="teaching_interest_open"),
            ]},
        ),
        migrations.CreateModel(
            name="CourseTeachingRequest",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("actor", models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")),
                ("request", models.UUIDField()),
                ("interest", models.ForeignKey("core.courseteachinginterest", on_delete=models.PROTECT,
                                               related_name="+")),
            ],
            options={"default_permissions": (), "constraints": [
                models.UniqueConstraint(fields=("actor", "request"), name="teaching_interest_request"),
            ]},
        ),
        migrations.RunSQL(OFFER),
        migrations.AddField(
            model_name='courseenrolment',
            name='accepted_on',
            field=models.DateField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='calendar_zone',
            field=models.TextField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='duration_days',
            field=models.IntegerField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='multiplier',
            field=models.IntegerField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='original_expected',
            field=models.DateField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='outer_day',
            field=models.DateField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='planned_start',
            field=models.DateField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='policy_source',
            field=models.TextField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='recorded_at',
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name='courseenrolment',
            name='scheduled_last',
            field=models.DateField(null=True),
        ),
        migrations.CreateModel(
            name='CourseDateObservation',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('endpoint', models.TextField()),
                ('effective_at', models.DateTimeField()),
                ('effective_on', models.DateField()),
                ('recorded_at', models.DateTimeField()),
                ('boundary', models.TextField()),
                ('calendar_zone', models.TextField()),
                ('release_reference', models.UUIDField()),
                ('definition_reference', models.TextField()),
                ('planned_on', models.DateField(null=True)),
                ('actual_on', models.DateField(null=True)),
                ('variance_days', models.IntegerField(null=True)),
                ('absent_reason', models.TextField(null=True)),
                ('cause', models.TextField()),
                ('withdrawn', models.BooleanField()),
                ('teaching_started', models.BooleanField()),
                ('move_count', models.IntegerField(null=True)),
                ('taking', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.courseenrolment')),
            ],
            options={
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(fields=('taking', 'endpoint'), name='course_date_endpoint'), models.CheckConstraint(condition=models.Q(('endpoint__in', ('START', 'END'))), name='course_date_kind'), models.CheckConstraint(condition=models.Q(('recorded_at__gte', models.F('effective_at'))), name='course_date_order')],
            },
        ),
        migrations.CreateModel(
            name='CourseWithdrawal',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('request', models.UUIDField()),
                ('occurred_at', models.DateTimeField()),
                ('recorded_at', models.DateTimeField()),
                ('decision_on', models.DateField()),
                ('prior_phase', models.TextField()),
                ('prior_day', models.DateField()),
                ('cause', models.TextField()),
                ('actor', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.identity')),
                ('membership', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.organismmembership')),
                ('taking', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.courseenrolment')),
            ],
            options={
                'abstract': False,
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(fields=('actor', 'request'), name='coursewithdrawal_retry'), models.UniqueConstraint(fields=('taking',), name='course_withdrawal_once'), models.CheckConstraint(condition=models.Q(('cause__in', ('LEARNER', 'DEPARTURE'))), name='course_withdrawal_cause')],
            },
        ),
        migrations.CreateModel(
            name='PersonalExtension',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('request', models.UUIDField()),
                ('occurred_at', models.DateTimeField()),
                ('recorded_at', models.DateTimeField()),
                ('decision_on', models.DateField()),
                ('prior_phase', models.TextField()),
                ('prior_day', models.DateField()),
                ('chosen_on', models.DateField()),
                ('actor', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.identity')),
                ('membership', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.organismmembership')),
                ('taking', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.courseenrolment')),
            ],
            options={
                'abstract': False,
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(fields=('actor', 'request'), name='personalextension_retry'), models.UniqueConstraint(fields=('taking', 'chosen_on'), name='personal_extension_day')],
            },
        ),
        migrations.CreateModel(
            name='PersonalFinalDate',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('request', models.UUIDField()),
                ('occurred_at', models.DateTimeField()),
                ('recorded_at', models.DateTimeField()),
                ('decision_on', models.DateField()),
                ('prior_phase', models.TextField()),
                ('prior_day', models.DateField()),
                ('chosen_on', models.DateField()),
                ('earliest_on', models.DateField()),
                ('latest_on', models.DateField()),
                ('shortening_confirmed', models.BooleanField()),
                ('actor', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.identity')),
                ('membership', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.organismmembership')),
                ('taking', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.courseenrolment')),
            ],
            options={
                'abstract': False,
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(fields=('actor', 'request'), name='personalfinaldate_retry'), models.UniqueConstraint(fields=('taking',), name='personal_final_once')],
            },
        ),
        migrations.CreateModel(
            name='PersonalFinish',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('request', models.UUIDField()),
                ('occurred_at', models.DateTimeField()),
                ('recorded_at', models.DateTimeField()),
                ('decision_on', models.DateField()),
                ('prior_phase', models.TextField()),
                ('prior_day', models.DateField()),
                ('actor', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.identity')),
                ('membership', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.organismmembership')),
                ('taking', models.ForeignKey(on_delete=models.PROTECT, related_name='+', to='core.courseenrolment')),
            ],
            options={
                'abstract': False,
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(fields=('actor', 'request'), name='personalfinish_retry'), models.UniqueConstraint(fields=('taking',), name='personal_finish_once')],
            },
        ),
        migrations.RunSQL(TAKING_DATES),
        # Align 0163's field descriptions with Django's model state. No database operations.
        migrations.SeparateDatabaseAndState(state_operations=[
            migrations.AlterField("courseenrolment", "id", _delivery_id()),
            migrations.AlterField("deliveryeducator", "id", _delivery_id()),
            migrations.AlterField("deliveryreading", "id", _delivery_id()),
            migrations.AlterField("deliveryreadingitem", "id", _delivery_id()),
            migrations.AlterField("deliveryzone", "id", _delivery_id()),
            migrations.AlterField("scheduledcourse", "id", _delivery_id()),
            migrations.AlterField("deliveryreading", "predecessor", models.ForeignKey(
                "core.deliveryreading", on_delete=models.PROTECT, related_name="+", null=True, blank=True)),
        ]),
    ]
