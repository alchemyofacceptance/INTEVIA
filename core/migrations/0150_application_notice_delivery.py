"""Settle each committed application notice once against live authority."""

from django.db import migrations, models

INSTALL = """
CREATE FUNCTION public.application_notice_visible(candidate_key bigint, moment timestamptz)
RETURNS boolean LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $visible$
DECLARE
    item record;
    electorate bigint;
    current_holder bigint;
BEGIN
    SELECT r.kind, r.identity_id, app.id AS case_key, app.applicant_id,
           app.living_organism_id AS owner_key, ev.evidence_reference
      INTO item
      FROM public.core_applicationnoticerecipient r
      JOIN public.core_applicationlineageevent ev ON ev.id = r.event_id
      JOIN public.core_applicationlineage chain ON chain.id = ev.application_lineage_id
      JOIN public.core_application app ON app.id = chain.application_id
      JOIN public.core_identity person ON person.id = r.identity_id
      JOIN public.auth_user account ON account.id = person.credential_id
     WHERE r.id = candidate_key AND person.access_state = 'active' AND account.is_active
       AND (SELECT change_row.resulting_state FROM public.core_identitytransition change_row
             WHERE change_row.identity_id = person.id AND change_row.occurred_at <= moment
             ORDER BY change_row.occurred_at DESC, change_row.id DESC LIMIT 1) = 'active';
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    IF item.identity_id = item.applicant_id THEN
        IF item.kind = 'WELCOME' THEN
            -- A later admission cannot revive the previous period's welcome.
            RETURN EXISTS (
                SELECT FROM public.core_applicationdecision decision
                JOIN public.core_applicationdecisioneffect effect ON effect.decision_id = decision.id
                JOIN public.core_organismmembershiptransition admission ON admission.id = effect.transition_id
                JOIN public.core_organismmembership member_row ON member_row.id = admission.membership_id
                WHERE decision.application_id = item.case_key AND decision.outcome = 'ACCEPT'
                  AND item.evidence_reference = 'application-decision:' || decision.decision_uuid::text
                  AND member_row.identity_id = item.applicant_id AND member_row.living_organism_id = item.owner_key
                  AND admission.resulting_state = 'ACTIVE' AND member_row.state = 'ACTIVE'
                  AND NOT EXISTS (
                      SELECT FROM public.core_organismmembershiptransition later
                       WHERE later.membership_id = member_row.id AND later.sequence > admission.sequence
                         AND later.resulting_state IN ('ENDED', 'PRIVACY_TRANSFORMED'))
            );
        END IF;
        RETURN item.kind IN ('OUTCOME', 'WITHDRAWAL');
    END IF;
    IF item.kind NOT IN ('NEW_APPLICATION', 'WITHDRAWAL') THEN
        RETURN false;
    END IF;
    WITH seats AS (
        SELECT seat.membership_id, count(*) OVER () AS total
          FROM public.c2_occupants(item.owner_key, moment, moment) seat
         WHERE seat.role_scope = 'LIVING_ORGANISM' AND seat.role_code = 'COORDINATOR'
    )
    SELECT seats.total INTO electorate FROM seats
      JOIN public.core_organismmembership member_row ON member_row.id = seats.membership_id
     WHERE member_row.living_organism_id = item.owner_key AND member_row.identity_id = item.identity_id;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    -- 0149 pins the holder and previously told peers at withdrawal.
    IF item.kind = 'WITHDRAWAL' THEN
        RETURN true;
    END IF;
    IF EXISTS (SELECT FROM public.core_applicationwithdrawal w WHERE w.application_id = item.case_key)
       OR EXISTS (SELECT FROM public.core_applicationdecision d WHERE d.application_id = item.case_key) THEN
        RETURN false;
    END IF;
    SELECT holder.identity_id INTO current_holder
      FROM public.core_csaassignment claim
      JOIN public.core_organismmembership holder ON holder.id = claim.assignee_membership_id
     WHERE claim.application_id = item.case_key AND claim.effective_at <= moment AND claim.recorded_at <= moment
       AND NOT EXISTS (SELECT FROM public.core_csaassignmentend ending
                        WHERE ending.assignment_id = claim.id
                          AND ending.effective_at <= moment AND ending.recorded_at <= moment)
     ORDER BY claim.recorded_at DESC, claim.id DESC LIMIT 1;
    IF FOUND THEN
        RETURN current_holder = item.identity_id;
    END IF;
    RETURN CASE (public.cq_settings_values_at(item.owner_key, moment, moment)->>'enabled')::boolean
        WHEN true THEN electorate = 1 WHEN false THEN true ELSE false END;
END;
$visible$;

CREATE OR REPLACE FUNCTION public.guard_application_notice_recipient() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $guard$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF pg_trigger_depth() = 2 AND OLD.delivered_at IS NULL AND NEW.delivered_at IS NOT NULL
           AND (NEW.id, NEW.identity_id, NEW.kind, NEW.event_id, NEW.recording_xid)
               IS NOT DISTINCT FROM (OLD.id, OLD.identity_id, OLD.kind, OLD.event_id, OLD.recording_xid)
           AND EXISTS (SELECT FROM public.core_applicationnoticedispatch receipt
                        WHERE receipt.recipient_id = OLD.id AND receipt.disposition = 'DELIVERED'
                          AND receipt.recorded_at = NEW.delivered_at) THEN
            RETURN NEW;
        END IF;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_IMMUTABLE' USING ERRCODE='23514';
    END IF;
    IF pg_trigger_depth() <> 2 THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_EVENT_REQUIRED' USING ERRCODE='23514';
    END IF;
    IF NEW.delivered_at IS NOT NULL THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_DELIVERY_SUPPLIED' USING ERRCODE='23514';
    END IF;
    IF NEW.recording_xid IS NOT NULL THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_XID_SUPPLIED' USING ERRCODE='23514';
    END IF;
    NEW.recording_xid := pg_current_xact_id()::text::bigint;
    RETURN NEW;
END;
$guard$;

CREATE FUNCTION public.guard_application_notice_dispatch() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $dispatch$
DECLARE
    target record;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'APPLICATION_DISPATCH_IMMUTABLE' USING ERRCODE='23514';
    END IF;
    IF NEW.disposition IS NOT NULL OR NEW.recorded_at IS NOT NULL THEN
        RAISE EXCEPTION 'APPLICATION_DISPATCH_RESULT_SUPPLIED' USING ERRCODE='23514';
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'APPLICATION_DISPATCH_REQUIRES_READ_COMMITTED' USING ERRCODE='23514';
    END IF;
    SELECT r.identity_id, r.recording_xid, app.id AS case_key, lo.organism_id AS owner_uuid
      INTO target
      FROM public.core_applicationnoticerecipient r
      JOIN public.core_applicationlineageevent ev ON ev.id = r.event_id
      JOIN public.core_applicationlineage chain ON chain.id = ev.application_lineage_id
      JOIN public.core_application app ON app.id = chain.application_id
      JOIN public.core_livingorganism lo ON lo.id = app.living_organism_id
     WHERE r.id = NEW.recipient_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPLICATION_DISPATCH_UNKNOWN_CANDIDATE' USING ERRCODE='23514';
    END IF;
    IF target.recording_xid = pg_current_xact_id()::text::bigint THEN
        RAISE EXCEPTION 'APPLICATION_DISPATCH_BEFORE_COMMIT' USING ERRCODE='23514';
    END IF;
    PERFORM person.id FROM public.core_identity person
      JOIN public.auth_user account ON account.id = person.credential_id
     WHERE person.id = target.identity_id FOR NO KEY UPDATE OF person, account;
    PERFORM public.s015_lock_organisms(ARRAY[target.owner_uuid]::uuid[]);
    PERFORM app.id FROM public.core_application app WHERE app.id = target.case_key FOR UPDATE;
    PERFORM r.id FROM public.core_applicationnoticerecipient r WHERE r.id = NEW.recipient_id FOR UPDATE;
    -- Fresh statement snapshot after any writer we waited for. Never restamp a retry.
    IF EXISTS (SELECT FROM public.core_applicationnoticedispatch receipt
                WHERE receipt.recipient_id = NEW.recipient_id) THEN
        RETURN NULL;
    END IF;
    NEW.recorded_at := public.intevia_clock_instant();
    NEW.disposition := CASE WHEN public.application_notice_visible(NEW.recipient_id, NEW.recorded_at)
                            THEN 'DELIVERED' ELSE 'RECALLED' END;
    RETURN NEW;
END;
$dispatch$;

CREATE FUNCTION public.publish_application_notice_delivery() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $publish$
BEGIN
    UPDATE public.core_applicationnoticerecipient SET delivered_at = NEW.recorded_at
     WHERE id = NEW.recipient_id AND delivered_at IS NULL;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPLICATION_DISPATCH_MARKER_CONFLICT' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$publish$;

CREATE TRIGGER guard_application_notice_dispatch
BEFORE INSERT OR UPDATE OR DELETE ON public.core_applicationnoticedispatch
FOR EACH ROW EXECUTE FUNCTION public.guard_application_notice_dispatch();

CREATE TRIGGER publish_application_notice_delivery
AFTER INSERT ON public.core_applicationnoticedispatch FOR EACH ROW
WHEN (NEW.disposition = 'DELIVERED')
EXECUTE FUNCTION public.publish_application_notice_delivery();
"""


class Migration(migrations.Migration):
    dependencies = (("core", "0149_application_notice_recipients"),)
    operations = (
        migrations.AddField(
            model_name="applicationnoticerecipient", name="recording_xid",
            field=models.BigIntegerField(editable=False, null=True),
        ),
        migrations.CreateModel(
            name="ApplicationNoticeDispatch",
            fields=[
                ("recipient", models.OneToOneField(on_delete=models.PROTECT, primary_key=True,
                                                   related_name="dispatch", serialize=False,
                                                   to="core.applicationnoticerecipient")),
                ("disposition", models.CharField(editable=False, max_length=9)),
                ("recorded_at", models.DateTimeField(editable=False)),
            ],
        ),
        migrations.RunSQL(INSTALL),
    )
