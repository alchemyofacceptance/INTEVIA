"""Record application notice candidates inside the lineage event transaction."""
from django.db import migrations, models


INSTALL = """
CREATE FUNCTION public.guard_application_notice_recipient() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $guard$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_IMMUTABLE' USING ERRCODE='23514';
    END IF;
    IF pg_trigger_depth() <> 2 THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_EVENT_REQUIRED' USING ERRCODE='23514';
    END IF;
    IF NEW.delivered_at IS NOT NULL THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_DELIVERY_SUPPLIED' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$guard$;

CREATE TRIGGER guard_application_notice_recipient
BEFORE INSERT OR UPDATE OR DELETE ON public.core_applicationnoticerecipient
FOR EACH ROW EXECUTE FUNCTION public.guard_application_notice_recipient();

CREATE FUNCTION public.record_application_notice_recipients() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $record$
DECLARE
    case_key bigint;
    owner_key bigint;
    applicant_key bigint;
    automatic boolean;
    processing text;
    moment timestamptz := NEW.recorded_at;
BEGIN
    SELECT app.id, app.living_organism_id, app.applicant_id,
           settings.automatic_acceptance, settings.processing_responsibility
      INTO case_key, owner_key, applicant_key, automatic, processing
      FROM public.core_applicationlineage chain
      JOIN public.core_application app ON app.id = chain.application_id
      JOIN public.core_loapplicationsettingsversion settings ON settings.id = app.settings_version_id
     WHERE chain.id = NEW.application_lineage_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPLICATION_NOTICE_CASE_MISSING' USING ERRCODE='23514';
    END IF;

    IF NEW.action = 'DECIDE_APPLICATION' THEN
        INSERT INTO public.core_applicationnoticerecipient (event_id, kind, identity_id)
        VALUES (NEW.id, 'OUTCOME', applicant_key);
        IF NEW.resulting_state = 'ACCEPTED' THEN
            IF NOT EXISTS (
                SELECT FROM public.core_applicationdecision decision
                JOIN public.core_applicationdecisioneffect effect ON effect.decision_id = decision.id
                JOIN public.core_organismmembershiptransition admission ON admission.id = effect.transition_id
                JOIN public.core_organismmembership member_row ON member_row.id = admission.membership_id
                WHERE decision.application_id = case_key AND decision.outcome = 'ACCEPT'
                  AND NEW.evidence_reference = 'application-decision:' || decision.decision_uuid::text
                  AND admission.resulting_state = 'ACTIVE'
                  AND member_row.identity_id = applicant_key AND member_row.living_organism_id = owner_key
            ) THEN
                RAISE EXCEPTION 'APPLICATION_NOTICE_ADMISSION_MISSING' USING ERRCODE='23514';
            END IF;
            INSERT INTO public.core_applicationnoticerecipient (event_id, kind, identity_id)
            VALUES (NEW.id, 'WELCOME', applicant_key);
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.action = 'SUBMIT_APPLICATION' THEN
        -- An automatic decision leaves no work for a Coordinator to claim.
        IF automatic IS NOT FALSE OR processing IS DISTINCT FROM 'LO' THEN
            RETURN NEW;
        END IF;
    ELSE
        INSERT INTO public.core_applicationnoticerecipient (event_id, kind, identity_id)
        VALUES (NEW.id, 'WITHDRAWAL', applicant_key);
    END IF;

    -- Count the whole electorate before checking who can sign in.
    WITH seats AS (
        SELECT seat.membership_id, count(*) OVER () AS electorate
        FROM public.c2_occupants(owner_key, moment, moment) seat
        WHERE seat.role_scope = 'LIVING_ORGANISM' AND seat.role_code = 'COORDINATOR'
    ), eligible AS (
        SELECT DISTINCT person.id AS person_key, seats.electorate
        FROM seats
        JOIN public.core_organismmembership member_row ON member_row.id = seats.membership_id
        JOIN public.core_identity person ON person.id = member_row.identity_id
        JOIN public.auth_user account ON account.id = person.credential_id
        WHERE person.id <> applicant_key AND member_row.living_organism_id = owner_key
          AND person.access_state = 'active' AND account.is_active
          AND (SELECT access_change.resulting_state FROM public.core_identitytransition access_change
               WHERE access_change.identity_id = person.id AND access_change.occurred_at <= moment
               ORDER BY access_change.occurred_at DESC, access_change.id DESC LIMIT 1) = 'active'
    )
    INSERT INTO public.core_applicationnoticerecipient (event_id, kind, identity_id)
    SELECT NEW.id, CASE WHEN NEW.action = 'SUBMIT_APPLICATION' THEN 'NEW_APPLICATION' ELSE 'WITHDRAWAL' END,
           eligible.person_key
    FROM eligible
    WHERE CASE WHEN NEW.action = 'SUBMIT_APPLICATION' THEN
        CASE (public.cq_settings_values_at(owner_key, moment, moment)->>'enabled')::boolean
            WHEN true THEN eligible.electorate = 1 WHEN false THEN true ELSE false END
    ELSE
        EXISTS (
            SELECT FROM public.core_csaassignment claim
            JOIN public.core_organismmembership holder ON holder.id = claim.assignee_membership_id
            WHERE claim.application_id = case_key AND holder.identity_id = eligible.person_key
              AND claim.effective_at <= moment AND claim.recorded_at <= moment
              AND NOT EXISTS (
                  SELECT FROM public.core_csaassignmentend ending WHERE ending.assignment_id = claim.id
                    AND ending.effective_at <= moment AND ending.recorded_at <= moment)
        ) OR EXISTS (
            SELECT FROM public.core_applicationlineageevent submission
            JOIN public.core_applicationnoticerecipient notice ON notice.event_id = submission.id
            WHERE submission.application_lineage_id = NEW.application_lineage_id
              AND submission.action = 'SUBMIT_APPLICATION' AND notice.kind = 'NEW_APPLICATION'
              AND notice.identity_id = eligible.person_key AND notice.delivered_at IS NOT NULL
              AND notice.delivered_at <= moment
        )
    END;
    RETURN NEW;
END;
$record$;

CREATE TRIGGER record_application_notice_recipients
AFTER INSERT ON public.core_applicationlineageevent FOR EACH ROW
WHEN (NEW.action IN ('SUBMIT_APPLICATION', 'DECIDE_APPLICATION', 'WITHDRAW_APPLICATION'))
EXECUTE FUNCTION public.record_application_notice_recipients();
"""

REMOVE = """
DROP TRIGGER record_application_notice_recipients ON public.core_applicationlineageevent;
DROP FUNCTION public.record_application_notice_recipients();
DROP TRIGGER guard_application_notice_recipient ON public.core_applicationnoticerecipient;
DROP FUNCTION public.guard_application_notice_recipient();
"""


def protect_recipients(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("LOCK TABLE public.core_applicationnoticerecipient IN ACCESS EXCLUSIVE MODE")
        cursor.execute("SELECT EXISTS (SELECT FROM public.core_applicationnoticerecipient)")
        if cursor.fetchone()[0]:
            raise RuntimeError("Reversal would discard application notice recipients. Correct forward.")


class Migration(migrations.Migration):
    dependencies = [("core", "0148_application_claim_period")]
    operations = [
        migrations.CreateModel(
            name="ApplicationNoticeRecipient",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("event", models.ForeignKey(on_delete=models.PROTECT, related_name="+",
                                            to="core.applicationlineageevent")),
                ("kind", models.CharField(max_length=16)),
                ("identity", models.ForeignKey(on_delete=models.PROTECT, related_name="+", to="core.identity")),
                ("delivered_at", models.DateTimeField(editable=False, null=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("event", "kind", "identity"),
                                            name="application_notice_recipient_uniq"),
                    models.CheckConstraint(
                        condition=models.Q(kind__in=("NEW_APPLICATION", "OUTCOME", "WITHDRAWAL", "WELCOME")),
                        name="application_notice_kind_ck"),
                ],
            },
        ),
        migrations.RunSQL(INSTALL, REMOVE),
        migrations.RunPython(migrations.RunPython.noop, protect_recipients),
    ]
