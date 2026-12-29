from django.db import migrations, models


INSTALL = """
CREATE OR REPLACE FUNCTION public.application_notice_visible(candidate_key bigint, moment timestamptz)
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
        RETURN item.kind IN ('OUTCOME', 'WITHDRAWAL', 'SUBMITTED');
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

-- Only submissions recorded after this migration receive the new marker.
-- There is no backfill, including for already pending or answered applications.
CREATE FUNCTION public.record_application_submission_notice() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $record$
BEGIN
    INSERT INTO public.core_applicationnoticerecipient (event_id, kind, identity_id)
    SELECT NEW.id, 'SUBMITTED', app.applicant_id
    FROM public.core_applicationlineage chain
    JOIN public.core_application app ON app.id = chain.application_id
    WHERE chain.id = NEW.application_lineage_id;
    RETURN NEW;
END;
$record$;

CREATE TRIGGER record_application_submission_notice
AFTER INSERT ON public.core_applicationlineageevent FOR EACH ROW
WHEN (NEW.action = 'SUBMIT_APPLICATION')
EXECUTE FUNCTION public.record_application_submission_notice();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0357_meeting_count")]
    operations = [
        migrations.RemoveConstraint("applicationnoticerecipient", "application_notice_kind_ck"),
        migrations.AddConstraint(
            "applicationnoticerecipient",
            models.CheckConstraint(
                condition=models.Q(kind__in=("NEW_APPLICATION", "OUTCOME", "WITHDRAWAL", "WELCOME", "SUBMITTED")),
                name="application_notice_kind_ck",
            ),
        ),
        migrations.RunSQL(INSTALL),
    ]
