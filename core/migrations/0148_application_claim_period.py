"""Govern the application claim period on successive organisation settings."""
from importlib import import_module

from django.db import migrations, models

committee = import_module("core.migrations.0084_committee_mandates")
CAPABILITY = "APPLICATION_CLAIM_PERIOD"


def definitions():
    names = {"s015_guard_organismentitlement", "s015_entitlement_effective"}
    marker = "'COMMITTEE_CHAIR_RULE','COMMITTEE_PARENT_FORMATION'"
    pairs = {}
    for _, _, prior in committee.edits():
        for name in sorted(names):
            if prior.startswith("CREATE OR REPLACE FUNCTION public." + name + "("):
                if name in pairs or prior.count(marker) != 1:
                    raise RuntimeError("Ambiguous subscriber definition for " + name)
                pairs[name] = (prior, prior.replace(marker, marker + ",'" + CAPABILITY + "'"))
    if set(pairs) != names:
        raise RuntimeError("Missing subscriber definitions for " + ", ".join(sorted(names - pairs.keys())))
    return pairs.values()


def install(editor, reverse):
    changes = [(after, before) if reverse else (before, after) for before, after in definitions()]
    with editor.connection.cursor() as cursor:
        for old, _ in changes:
            signature = committee.sig(old)
            if committee.hard.installed(cursor, signature) != committee.hard.body(old):
                raise RuntimeError("Application claim period found an unexpected definition for " + signature)
        if reverse:
            cursor.execute("""
                SELECT EXISTS (SELECT FROM public.core_loapplicationsettingsversion
                               WHERE claim_period_days IS NOT NULL OR claim_period_decision IS NOT NULL)
                    OR EXISTS (SELECT FROM public.core_organismentitlement
                               WHERE capabilities ? 'APPLICATION_CLAIM_PERIOD')
            """)
            if cursor.fetchone()[0]:
                raise RuntimeError("Reversal would discard application claim period evidence.")
    for _, replacement in changes:
        editor.execute(replacement, params=None)


def forward(apps, editor):
    install(editor, False)


def backward(apps, editor):
    install(editor, True)


GUARDS = r"""
CREATE FUNCTION public.application_claim_period_at(owner_key bigint, moment timestamptz)
RETURNS TABLE(settings_uuid uuid, days smallint, due_source text, eligible boolean)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $resolve$
DECLARE
    ref text;
    selected_days smallint;
    owner_uuid uuid;
BEGIN
    IF owner_key IS NULL OR moment IS NULL THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_TIME_MISSING' USING ERRCODE='23514';
    END IF;
    SELECT lo.organism_id INTO owner_uuid FROM public.core_livingorganism lo WHERE lo.id=owner_key;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_OWNER_MISSING' USING ERRCODE='23514';
    END IF;
    SELECT ev.evidence_reference INTO ref FROM public.core_livingorganismevent ev
    WHERE ev.living_organism_id=owner_key AND ev.action='EFFECT_APPLICATION_SETTINGS'
      AND ev.effective_at<=moment AND ev.received_at<=moment AND ev.recorded_at<=moment
    ORDER BY ev.effective_at DESC,ev.occurred_at DESC,ev.received_at DESC,ev.recorded_at DESC,
             ev.sequence DESC,ev.event_uuid DESC LIMIT 1;
    IF FOUND THEN
        SELECT s.version_uuid,s.claim_period_days INTO settings_uuid,selected_days
          FROM public.core_loapplicationsettingsversion s
         WHERE s.living_organism_id=owner_key AND ref='application-settings-version:'||s.version_uuid::text
           AND s.entitlement_choice IS NULL AND s.entitlement_election_route IS NULL;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'APPLICATION_SETTINGS_VERSION_MISSING' USING ERRCODE='23514';
        END IF;
    END IF;
    days := 9;
    due_source := 'DEFAULT';
    eligible := public.s015_entitlement_effective(owner_uuid,'APPLICATION_CLAIM_PERIOD',moment);
    IF eligible IS NULL THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_ENTITLEMENT_UNKNOWN' USING ERRCODE='23514';
    END IF;
    IF selected_days IS NOT NULL AND selected_days NOT BETWEEN 1 AND 27 THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_DAYS_OUT_OF_RANGE' USING ERRCODE='23514';
    END IF;
    IF selected_days IS NOT NULL AND eligible THEN
        days := selected_days;
        due_source := 'ORGANISATION_SETTING';
    END IF;
    RETURN NEXT;
END;
$resolve$;

CREATE FUNCTION public.application_claim_deadline_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $deadline$
DECLARE
    owner_key bigint;
    moment timestamptz;
    previous_due timestamptz;
    resolved record;
BEGIN
    SELECT app.living_organism_id INTO owner_key FROM public.core_application app
     WHERE app.id=NEW.application_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_OWNER_MISSING' USING ERRCODE='23514';
    END IF;
    PERFORM 1 FROM public.core_loapplicationgateway g WHERE g.living_organism_id=owner_key FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_GATEWAY_MISSING' USING ERRCODE='23514';
    END IF;
    moment := public.intevia_clock_instant();
    IF NEW.replaces_id IS NOT NULL THEN
        SELECT prior.completion_due_at INTO previous_due FROM public.core_csaassignment prior
         WHERE prior.id=NEW.replaces_id AND prior.application_id=NEW.application_id;
        IF NOT FOUND OR previous_due IS NULL THEN
            RAISE EXCEPTION 'APPLICATION_CLAIM_PREDECESSOR_MISSING' USING ERRCODE='23514';
        END IF;
    END IF;
    IF NEW.completion_due_at IS NOT NULL OR NEW.claim_period_days IS NOT NULL
       OR NEW.claim_period_at IS NOT NULL OR NEW.claim_period_settings_uuid IS NOT NULL
       OR NEW.claim_period_entitled IS NOT NULL OR NEW.completion_due_source IS NOT NULL THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_PIN_SUPPLIED' USING ERRCODE='23514';
    END IF;
    SELECT * INTO resolved FROM public.application_claim_period_at(owner_key,moment);
    IF NOT FOUND OR resolved.settings_uuid IS NULL THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_NO_EFFECTIVE_SETTINGS' USING ERRCODE='23514';
    END IF;
    IF resolved.days IS NULL OR resolved.days NOT BETWEEN 1 AND 27 THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_DAYS_OUT_OF_RANGE' USING ERRCODE='23514';
    END IF;
    IF resolved.eligible IS NULL THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_ENTITLEMENT_UNKNOWN' USING ERRCODE='23514';
    END IF;
    IF resolved.due_source IS NULL OR resolved.due_source NOT IN ('DEFAULT','ORGANISATION_SETTING') THEN
        RAISE EXCEPTION 'APPLICATION_CLAIM_SOURCE_INVALID' USING ERRCODE='23514';
    END IF;
    NEW.claim_period_at := moment;
    NEW.claim_period_settings_uuid := resolved.settings_uuid;
    NEW.claim_period_days := resolved.days;
    NEW.claim_period_entitled := resolved.eligible;
    NEW.completion_due_source := resolved.due_source;
    NEW.completion_due_at := moment + resolved.days * interval '24 hours';
    RETURN NEW;
END;
$deadline$;
CREATE TRIGGER set_application_claim_deadline BEFORE INSERT ON public.core_csaassignment
FOR EACH ROW EXECUTE FUNCTION public.application_claim_deadline_guard();

CREATE FUNCTION public.application_claim_period_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $period$
DECLARE
    v public.core_loapplicationsettingsversion%ROWTYPE;
    basis public.core_loapplicationsettingsversion%ROWTYPE;
    owner_uuid uuid;
    moment timestamptz;
    actor_key bigint;
    proof text;
    phase text;
    effective timestamptz;
    received timestamptz;
    prior_days smallint;
    chosen smallint;
    current_reference text;
BEGIN
    IF TG_TABLE_NAME = 'core_loapplicationsettingsversion' THEN
        IF TG_OP = 'DELETE' THEN
            IF OLD.claim_period_decision IS NOT NULL OR OLD.claim_period_days IS NOT NULL THEN
                RAISE EXCEPTION 'APPLICATION_PERIOD_CHANGED' USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END IF;
        IF TG_OP = 'UPDATE' THEN
            IF OLD.supersedes_id IS DISTINCT FROM NEW.supersedes_id THEN
                RAISE EXCEPTION 'APPLICATION_SETTINGS_PREDECESSOR_MISMATCH' USING ERRCODE='23514';
            END IF;
            IF (OLD.id, OLD.version_uuid, OLD.living_organism_id, OLD.actor_id, OLD.enterer_id,
                OLD.entitlement_choice, OLD.entitlement_election_route) IS DISTINCT FROM
               (NEW.id, NEW.version_uuid, NEW.living_organism_id, NEW.actor_id, NEW.enterer_id,
                NEW.entitlement_choice, NEW.entitlement_election_route) THEN
                RAISE EXCEPTION 'APPLICATION_SETTINGS_IDENTITY_CHANGED' USING ERRCODE='23514';
            END IF;
            IF OLD.claim_period_days IS DISTINCT FROM NEW.claim_period_days
               OR OLD.claim_period_decision IS DISTINCT FROM NEW.claim_period_decision THEN
                RAISE EXCEPTION 'APPLICATION_PERIOD_CHANGED' USING ERRCODE='23514';
            END IF;
            IF OLD.claim_period_decision IS NOT NULL AND OLD IS DISTINCT FROM NEW THEN
                RAISE EXCEPTION 'APPLICATION_SETTINGS_REVIEW_CHANGED' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.entitlement_choice IS NOT NULL OR NEW.entitlement_election_route IS NOT NULL THEN
            IF NEW.claim_period_days IS NOT NULL OR NEW.claim_period_decision IS NOT NULL THEN
                RAISE EXCEPTION 'APPLICATION_PERIOD_ON_ELECTION' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END IF;
        v := NEW;
        phase := 'DRAFT';
        actor_key := v.actor_id;
        proof := v.claim_period_decision;
        effective := v.effective_at;
        received := v.received_at;
    ELSE
        SELECT s.* INTO v FROM public.core_loapplicationsettingsversion s
        WHERE s.living_organism_id=NEW.living_organism_id
          AND s.version_uuid=substring(NEW.evidence_reference FROM '^application-settings-version:([0-9a-f-]{36})$')::uuid
          AND s.entitlement_choice IS NULL AND s.entitlement_election_route IS NULL;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'APPLICATION_SETTINGS_VERSION_MISSING' USING ERRCODE='23514';
        END IF;
        phase := 'EFFECT';
        actor_key := NEW.enterer_identity_id;
        proof := NEW.authority_decision_reference;
        effective := NEW.effective_at;
        received := NEW.received_at;
    END IF;

    IF v.claim_period_days IS NOT NULL AND v.claim_period_days NOT BETWEEN 1 AND 27 THEN
        RAISE EXCEPTION 'APPLICATION_PERIOD_RANGE' USING ERRCODE='23514';
    END IF;
    PERFORM 1 FROM public.core_loapplicationgateway g WHERE g.living_organism_id=v.living_organism_id FOR UPDATE;
    SELECT lo.organism_id INTO owner_uuid FROM public.core_livingorganism lo WHERE lo.id=v.living_organism_id;
    moment := public.intevia_clock_instant();
    SELECT ev.evidence_reference INTO current_reference FROM public.core_livingorganismevent ev
    WHERE ev.living_organism_id=v.living_organism_id AND ev.action='EFFECT_APPLICATION_SETTINGS'
      AND ev.effective_at<=moment AND ev.received_at<=moment AND ev.recorded_at<=moment
    ORDER BY ev.effective_at DESC,ev.occurred_at DESC,ev.received_at DESC,ev.recorded_at DESC,
             ev.sequence DESC,ev.event_uuid DESC LIMIT 1;
    IF current_reference IS NOT NULL THEN
        SELECT s.* INTO basis FROM public.core_loapplicationsettingsversion s
        WHERE s.living_organism_id=v.living_organism_id
          AND s.version_uuid=substring(current_reference FROM '^application-settings-version:([0-9a-f-]{36})$')::uuid
          AND s.entitlement_choice IS NULL AND s.entitlement_election_route IS NULL;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'APPLICATION_SETTINGS_PREDECESSOR_MISMATCH' USING ERRCODE='23514';
        END IF;
    END IF;
    IF v.supersedes_id IS DISTINCT FROM basis.id THEN
        RAISE EXCEPTION 'APPLICATION_SETTINGS_PREDECESSOR_MISMATCH' USING ERRCODE='23514';
    END IF;
    prior_days := coalesce(basis.claim_period_days,9);
    chosen := coalesce(v.claim_period_days,9);
    IF v.claim_period_decision IS NULL THEN
        IF chosen <> prior_days THEN
            RAISE EXCEPTION 'APPLICATION_PERIOD_AUTHORITY' USING ERRCODE='23514';
        END IF;
        IF v.claim_period_days IS NULL THEN
            RETURN NEW;
        END IF;
    ELSE
        IF v.claim_period_days IS NULL OR v.applications_open IS NULL THEN
            RAISE EXCEPTION 'APPLICATION_PERIOD_INCOMPLETE' USING ERRCODE='23514';
        END IF;
        IF v.actor_id IS DISTINCT FROM v.enterer_id THEN
            RAISE EXCEPTION 'APPLICATION_PERIOD_ACTOR_MISMATCH' USING ERRCODE='23514';
        END IF;
        IF (v.automatic_acceptance, v.processing_responsibility) IS DISTINCT FROM
           (coalesce(basis.automatic_acceptance,false), coalesce(basis.processing_responsibility,'LO')) THEN
            RAISE EXCEPTION 'APPLICATION_SETTINGS_ROUTE_CHANGED' USING ERRCODE='23514';
        END IF;
        IF public.s015_entitlement_effective(owner_uuid,'APPLICATION_CLAIM_PERIOD',moment) IS NOT TRUE
           OR public.s015_entitlement_effective(owner_uuid,'APPLICATION_CLAIM_PERIOD',effective) IS NOT TRUE THEN
            RAISE EXCEPTION 'APPLICATION_PERIOD_ACCESS' USING ERRCODE='23514';
        END IF;
    END IF;
    IF NOT EXISTS (
        SELECT FROM public.core_authoritydecision decn
        WHERE decn.action='EFFECT_APPLICATION_SETTINGS' AND decn.outcome='QUALIFIED'
          AND decn.actor_id=actor_key AND decn.evaluated_at=received AND decn.effective_at=effective
          AND decn.target->>'organism_uuid'=owner_uuid::text
          AND decn.decision_payload->>'version_kind'=phase
          AND (decn.target->>'version_uuid') IS NOT DISTINCT FROM
              (CASE WHEN phase='EFFECT' THEN v.version_uuid::text END)
          AND (proof IS NULL OR decn.decision_reference=proof)
          AND ((v.claim_period_decision IS NULL AND NOT (decn.target ? 'claim_period_days')) OR
               (v.claim_period_decision IS NOT NULL AND decn.target->'claim_period_days'=to_jsonb(chosen)
                AND decn.target->'period_open'=to_jsonb(v.applications_open)
                AND decn.target->'period_listed'=to_jsonb(v.directory_listed)
                AND (phase='EFFECT' OR (decn.target ? 'period_basis'
                     AND (decn.target->>'period_basis') IS NOT DISTINCT FROM basis.version_uuid::text))))
    ) THEN
        RAISE EXCEPTION 'APPLICATION_PERIOD_AUTHORITY' USING ERRCODE='23514';
    END IF;
    IF (v.claim_period_decision IS NOT NULL OR chosen <> 9) AND NOT EXISTS (
        SELECT FROM public.c2_occupants(v.living_organism_id,moment,moment) seat
        JOIN public.core_organismmembership member_row ON member_row.id=seat.membership_id
        JOIN public.core_identity person ON person.id=member_row.identity_id
        JOIN public.auth_user account ON account.id=person.credential_id
        WHERE seat.role_scope='LIVING_ORGANISM' AND seat.role_code='COORDINATOR'
          AND person.id=actor_key AND person.access_state='active' AND account.is_active
    ) THEN
        RAISE EXCEPTION 'APPLICATION_PERIOD_COORDINATOR_REQUIRED' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$period$;
CREATE TRIGGER s3fu_z_application_claim_period_version
BEFORE INSERT OR UPDATE OR DELETE ON public.core_loapplicationsettingsversion
FOR EACH ROW EXECUTE FUNCTION public.application_claim_period_guard();
CREATE TRIGGER s3fu_z_application_claim_period_effect
BEFORE INSERT ON public.core_livingorganismevent FOR EACH ROW
WHEN (NEW.action='EFFECT_APPLICATION_SETTINGS') EXECUTE FUNCTION public.application_claim_period_guard();
"""

UNDO = """
DROP TRIGGER set_application_claim_deadline ON public.core_csaassignment;
DROP FUNCTION public.application_claim_deadline_guard();
DROP FUNCTION public.application_claim_period_at(bigint,timestamptz);
DROP TRIGGER s3fu_z_application_claim_period_effect ON public.core_livingorganismevent;
DROP TRIGGER s3fu_z_application_claim_period_version ON public.core_loapplicationsettingsversion;
DROP FUNCTION public.application_claim_period_guard();
"""


def protect_claim_evidence(apps, editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("""
            SELECT EXISTS (SELECT FROM public.core_csaassignment
                           WHERE claim_period_at IS NOT NULL OR claim_period_settings_uuid IS NOT NULL
                              OR claim_period_days IS NOT NULL OR completion_due_source IS NOT NULL
                              OR claim_period_entitled IS NOT NULL)
        """)
        if cursor.fetchone()[0]:
            raise RuntimeError("Reversal would discard recorded application claim deadlines and their basis.")


CLAIM_EVIDENCE = [
    migrations.AddField(model_name="csaassignment", name="claim_period_entitled",
                        field=models.BooleanField(null=True, editable=False)),
    migrations.AddField(model_name="csaassignment", name="claim_period_at",
                        field=models.DateTimeField(null=True, editable=False)),
    migrations.AddField(model_name="csaassignment", name="claim_period_settings_uuid",
                        field=models.UUIDField(null=True, editable=False)),
    migrations.AddField(model_name="csaassignment", name="claim_period_days",
                        field=models.SmallIntegerField(null=True, editable=False)),
    migrations.AddField(model_name="csaassignment", name="completion_due_source",
                        field=models.CharField(max_length=32, null=True, editable=False)),
    migrations.AddConstraint(
        model_name="csaassignment",
        constraint=models.CheckConstraint(
            condition=(
                models.Q(claim_period_days__isnull=True, claim_period_settings_uuid__isnull=True,
                         claim_period_at__isnull=True, claim_period_entitled__isnull=True, completion_due_source__isnull=True)
                | (models.Q(claim_period_days__isnull=False, claim_period_days__range=(1, 27),
                            claim_period_settings_uuid__isnull=False, claim_period_at__isnull=False,
                            claim_period_entitled__isnull=False, completion_due_source__isnull=False)
                   & (models.Q(completion_due_source="ORGANISATION_SETTING", claim_period_entitled=True)
                      | models.Q(completion_due_source="DEFAULT", claim_period_days=9)))
            ),
            name="application_claim_pin_ck",
        ),
    ),
    migrations.RunPython(migrations.RunPython.noop, protect_claim_evidence),
]


class Migration(migrations.Migration):
    dependencies = [("core", "0147_application_reason_quota")]
    operations = CLAIM_EVIDENCE + [
        migrations.AddField(model_name="loapplicationsettingsversion", name="claim_period_days",
                            field=models.SmallIntegerField(null=True, blank=True)),
        migrations.AddField(model_name="loapplicationsettingsversion", name="claim_period_decision",
                            field=models.CharField(max_length=71, null=True, blank=True, unique=True, editable=False)),
        migrations.AddConstraint(
            model_name="loapplicationsettingsversion",
            constraint=models.CheckConstraint(
                condition=models.Q(claim_period_days__isnull=True) | models.Q(claim_period_days__range=(1, 27)),
                name="application_claim_period_days_ck",
            ),
        ),
        migrations.RunPython(forward, backward),
        migrations.RunSQL(GUARDS, UNDO),
    ]
