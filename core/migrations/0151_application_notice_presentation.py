"""Record a delivered decision or office withdrawal once for its addressed reader."""

from django.db import migrations, models


INSTALL = """
CREATE FUNCTION public.application_notice_presentable(candidate_key bigint, moment timestamptz)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $eligible$
    SELECT EXISTS (
        SELECT FROM public.core_applicationnoticerecipient r
        JOIN public.core_applicationnoticedispatch d ON d.recipient_id = r.id
        JOIN public.core_applicationlineageevent ev ON ev.id = r.event_id
        JOIN public.core_applicationlineage chain ON chain.id = ev.application_lineage_id
        JOIN public.core_application app ON app.id = chain.application_id
        WHERE r.id = candidate_key AND d.disposition = 'DELIVERED'
          AND r.delivered_at = d.recorded_at AND r.delivered_at <= moment
          AND public.application_notice_visible(r.id, moment)
          AND (
              (r.kind = 'WITHDRAWAL' AND r.identity_id <> app.applicant_id AND ev.resulting_state = 'WITHDRAWN')
              OR
              (r.kind = 'OUTCOME' AND r.identity_id = app.applicant_id
               AND ev.id = (
                   SELECT latest.id FROM public.core_application a
                   JOIN public.core_applicationlineage l ON l.application_id = a.id
                   JOIN public.core_applicationlineageevent latest ON latest.application_lineage_id = l.id
                   WHERE a.applicant_id = r.identity_id AND latest.recorded_at <= moment
                     AND latest.effective_at <= moment
                   ORDER BY latest.recorded_at DESC, latest.id DESC LIMIT 1
               )
               AND (ev.resulting_state = 'DECLINED' OR (ev.resulting_state = 'ACCEPTED' AND EXISTS (
                   SELECT FROM public.core_applicationnoticerecipient w
                   JOIN public.core_applicationnoticedispatch wd ON wd.recipient_id = w.id
                   WHERE w.identity_id = r.identity_id AND w.event_id = r.event_id AND w.kind = 'WELCOME'
                     AND wd.disposition = 'DELIVERED' AND w.delivered_at = wd.recorded_at
                     AND w.delivered_at <= moment AND public.application_notice_visible(w.id, moment)
               ))))
          )
    )
$eligible$;

CREATE FUNCTION public.guard_application_notice_presentation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $guard$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'APPLICATION_PRESENTATION_IMMUTABLE' USING ERRCODE='23514';
    END IF;
    IF NEW.shown_at IS NOT NULL THEN
        RAISE EXCEPTION 'APPLICATION_PRESENTATION_TIME_SUPPLIED' USING ERRCODE='23514';
    END IF;
    NEW.shown_at := public.intevia_clock_statement();
    IF public.application_notice_presentable(NEW.recipient_id, NEW.shown_at) IS NOT TRUE THEN
        RAISE EXCEPTION 'APPLICATION_PRESENTATION_UNAVAILABLE' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$guard$;

CREATE TRIGGER guard_application_notice_presentation
BEFORE INSERT OR UPDATE OR DELETE ON public.core_applicationnoticepresentation
FOR EACH ROW EXECUTE FUNCTION public.guard_application_notice_presentation();
"""


class Migration(migrations.Migration):
    dependencies = (("core", "0150_application_notice_delivery"),)
    operations = (
        migrations.CreateModel(
            name="ApplicationNoticePresentation",
            fields=[
                ("recipient", models.OneToOneField(on_delete=models.PROTECT, primary_key=True,
                                                   related_name="presentation", serialize=False,
                                                   to="core.applicationnoticerecipient")),
                ("shown_at", models.DateTimeField(editable=False)),
            ],
        ),
        migrations.RunSQL(INSTALL),
    )
