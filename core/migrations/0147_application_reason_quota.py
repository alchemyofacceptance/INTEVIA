"""Store directory choices, bind package limits and guard new application reasons and questions."""

from importlib import import_module
import json

from django.db import migrations, models


se = import_module("core.migrations.0046_se_entitlement_foundation")
VALID = "public.se_entitlement_limits_valid(jsonb)"
CATALOGUE = "public.se_package_limits(uuid,integer,text,text,jsonb)"
KEY = "application_reason_length"
# Frozen SQL inputs. See _REASON_MINIMUM and _REASON_CEILING in organism_application_service.
REASON_MINIMUM = 180
REASON_CEILING = 9999
PACKAGES = (
    (se.FREE_RULE_UUID, "FREE_TIER", se.FREE_RULE_AUTHORITY, se.FREE_RULE_BODY_JSON, 999),
    (se.BETA_RULE_UUID, "BETA_COMPLIMENTARY_ACCESS", se.BETA_RULE_AUTHORITY, se.BETA_RULE_BODY_JSON, REASON_CEILING),
)


def _literal(value):
    return "'" + value.replace("'", "''") + "'"


def _limits(body, maximum):
    limits = json.loads(body)["limits"]
    limits[KEY] = {"kind": "LIMIT", "value": maximum}
    return json.dumps(limits, sort_keys=True, separators=(",", ":"))


def _definitions():
    branches = []
    allowed = []
    for uid, code, authority, body, maximum in PACKAGES:
        limits = _literal(_limits(body, maximum)) + "::jsonb"
        branches.append(
            f"WHEN $1 = {_literal(uid)}::uuid AND $2 = 1 AND $3 = {_literal(code)} "
            f"AND $4 = {_literal(authority)} AND $5 = {_literal(body)}::jsonb THEN {limits}"
        )
        allowed.append(limits)
    catalogue = "\nSELECT CASE\n" + "\n".join(branches) + "\nELSE NULL::jsonb END\n"
    # Historical grants must still match their three-key composing rule exactly.
    anchor = "    FOR v_entry IN SELECT * FROM jsonb_each(p_limits) LOOP"
    predecessor = se._LIMITS_VALID_BODY
    keys = "p_limits - ARRAY['circles','organism_learners','document_footprint']"
    if predecessor.count(anchor) != 1 or predecessor.count(keys) != 1:
        raise RuntimeError("0147 could not identify the 0046 limits contract.")
    extended = predecessor.replace(keys, keys[:-1] + ",'" + KEY + "']")
    extended = extended.replace(anchor, f"""    IF p_limits ? '{KEY}' AND p_limits NOT IN (
        {allowed[0]}, {allowed[1]}
    ) THEN
        RETURN FALSE;
    END IF;
{anchor}""")
    return catalogue, extended


CATALOGUE_BODY, EXTENDED = _definitions()
VALID_SQL = "CREATE OR REPLACE FUNCTION public.se_entitlement_limits_valid(p_limits jsonb) " \
            "RETURNS boolean LANGUAGE plpgsql IMMUTABLE STRICT AS $$"
CATALOGUE_SQL = "CREATE FUNCTION " + CATALOGUE + " RETURNS jsonb LANGUAGE sql IMMUTABLE STRICT AS $$"


def _require_packages(rows):
    expected = sorted((uid, 1, code, authority, json.loads(body)) for uid, code, authority, body, _ in PACKAGES)
    if rows != expected:
        raise RuntimeError("0147 requires both exact platform packages. Check the rule versions and evidence.")


def _preflight(cursor, reverse):
    cursor.execute("""LOCK TABLE public.core_governedrule, public.core_organismentitlement,
                      public.core_organismentitlementevent IN SHARE ROW EXCLUSIVE MODE""")
    cursor.execute("SELECT has_schema_privilege('public','CREATE')")
    if cursor.fetchone() != (True,):
        raise RuntimeError("0147 requires the migration owner's schema rights.")
    for signature, body, language, result in (
        (VALID, EXTENDED if reverse else se._LIMITS_VALID_BODY, "plpgsql", "boolean"),
        (CATALOGUE, CATALOGUE_BODY if reverse else None, "sql", "jsonb"),
    ):
        cursor.execute("""SELECT p.prosrc, l.lanname, p.prorettype::regtype::text,
                          pg_has_role(p.proowner,'USAGE') AND p.prokind='f' AND NOT p.prosecdef
                          AND p.proisstrict AND p.provolatile='i' AND NOT p.proretset
                          AND p.proconfig IS NULL AND has_function_privilege(p.oid,'EXECUTE')
                          FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_language l ON l.oid=p.prolang
                          WHERE p.oid=to_regprocedure(%s)""", [signature])
        if cursor.fetchone() != (None if body is None else (body, language, result, True)):
            raise RuntimeError("0147 stopped before DDL. Check the installed function and rights for " + signature)
    if reverse:
        cursor.execute("""SELECT EXISTS (SELECT FROM public.core_governedrule
                          WHERE (body->'limits') ? %s AND code IN ('FREE_TIER','BETA_COMPLIMENTARY_ACCESS'))
                          OR EXISTS (SELECT FROM public.core_organismentitlement WHERE limits ? %s)""", [KEY, KEY])
        if cursor.fetchone() != (False,):
            raise RuntimeError("0147 cannot remove a quota used by stored records.")
        return
    cursor.execute("""SELECT rule_uuid::text, version, code, authority_reference, body::text,
                      scope_kind='PLATFORM' AND scope_organism_id IS NULL AND scope_circle_id IS NULL
                      AND source='PLATFORM_RULING' AND text_commitment IS NOT NULL
                      AND effective_from='0001-01-01 00:00:00+00'::timestamptz
                      AND decided_at='0001-01-01 00:00:00+00'::timestamptz
                      AND recorded_at IS NOT NULL AND enterer_identity_id IS NULL AND observations IS NULL
                      FROM public.core_governedrule
                      WHERE code IN ('FREE_TIER','BETA_COMPLIMENTARY_ACCESS')
                      ORDER BY rule_uuid, version""")
    rows = cursor.fetchall()
    if any(valid is not True for *_, valid in rows):
        raise RuntimeError("0147 requires intact platform rule evidence.")
    _require_packages([(uid, version, code, authority, json.loads(body))
                       for uid, version, code, authority, body, _ in rows])
    cursor.execute("""SELECT EXISTS (
        SELECT FROM public.core_organismentitlement e
        WHERE e.source IS DISTINCT FROM 'COMPLIMENTARY' OR e.basis IS DISTINCT FROM 'BETA_OPT_IN'
           OR 1 <> (SELECT count(*) FROM public.core_organismentitlementevent g
                    JOIN public.core_governedrule r ON r.id=g.composing_rule_id
                    WHERE g.entitlement_id=e.id AND g.sequence=1 AND g.event_type='GRANTED'
                      AND g.composing_rule_state='REFERENCE'
                      AND g.composing_rule_reference='rule:' || r.rule_uuid::text || '@1'
                      AND r.code='BETA_COMPLIMENTARY_ACCESS' AND r.version=1
                      AND e.limits=r.body->'limits' AND e.capabilities=r.body->'capabilities'))""")
    if cursor.fetchone() != (False,):
        raise RuntimeError("0147 found an entitlement without a matching commissioned package grant.")


clock = import_module("core.migrations._clock_conversion")
limit_before = import_module("core.migrations.0097_clock_storage_0021_0049").S015_ENTITLEMENT_LIMIT_CLOCK
LIMIT_SIGNATURE = "public.s015_entitlement_limit(uuid, text, timestamp with time zone)"


def _reason_dimension(body):
    # Change only the list of dimensions and the projection of the row chosen by SE.
    original = "p_dimension NOT IN ('circles', 'organism_learners', 'document_footprint')"
    grant = "SELECT entitlement.limits->p_dimension"
    fallback = "SELECT rule.body->'limits'->p_dimension"
    if any(body.count(anchor) != 1 for anchor in (original, grant, fallback)):
        raise RuntimeError("0147 could not identify the installed entitlement selection.")
    body = body.replace(original, original[:-1] + ", 'application_reason_length')")
    body = body.replace(grant, """SELECT CASE WHEN p_dimension = 'application_reason_length' THEN (
            SELECT public.se_package_limits(pkg.rule_uuid, pkg.version, pkg.code,
                                            pkg.authority_reference, pkg.body)->p_dimension
              FROM public.core_organismentitlementevent ev
              JOIN public.core_governedrule pkg ON pkg.id = ev.composing_rule_id
             WHERE ev.entitlement_id = entitlement.id
               AND ev.sequence = 1 AND ev.event_type = 'GRANTED'
               AND ev.composing_rule_state = 'REFERENCE'
               AND ev.composing_rule_reference = 'rule:' || pkg.rule_uuid::text || '@1'
               AND entitlement.source = 'COMPLIMENTARY' AND entitlement.basis = 'BETA_OPT_IN'
               AND pkg.code = 'BETA_COMPLIMENTARY_ACCESS' AND pkg.scope_kind = 'PLATFORM'
               AND pkg.scope_organism_id IS NULL AND pkg.scope_circle_id IS NULL
               AND entitlement.limits = pkg.body->'limits'
               AND entitlement.capabilities = pkg.body->'capabilities'
        ) ELSE entitlement.limits->p_dimension END""")
    return body.replace(fallback, """SELECT CASE WHEN p_dimension = 'application_reason_length'
              THEN public.se_package_limits(rule.rule_uuid, rule.version, rule.code,
                                            rule.authority_reference, rule.body)->p_dimension
              ELSE rule.body->'limits'->p_dimension END""")


LIMIT_AFTER = _reason_dimension(limit_before)


# Python str.strip() includes four information separators, but excludes BOM.
TRIM_SET = "U&'" + "".join(
    f"\\{point:04x}" for point in (
        *range(9, 14), *range(28, 33), 133, 160, 5760, *range(8192, 8203),
        8232, 8233, 8239, 8287, 12288,
    )
) + "'"

GUARDS = (
    f"""
    CREATE FUNCTION public.s3fu_guard_written_question() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, public AS $guard$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM public.core_loapplicationquestionversion q
             WHERE q.living_organism_id = NEW.living_organism_id
               AND q.version_uuid = split_part(NEW.evidence_reference, ':', 2)::uuid
               AND q.answer_format = 'LONG_ANSWER'
               AND (q.options IS NULL OR q.options = '[]'::jsonb)
               AND btrim(q.question_text, {TRIM_SET}) <> ''
        ) THEN
            RAISE EXCEPTION 'An Organisation Coordinator must choose a written reason without options.'
                USING ERRCODE = '23514', CONSTRAINT = 'application_question_written';
        END IF;
        RETURN NEW;
    END
    $guard$""",
    """CREATE TRIGGER s3fu_11_written_question BEFORE INSERT ON public.core_livingorganismevent
       FOR EACH ROW WHEN (NEW.action = 'EFFECT_APPLICATION_QUESTION')
       EXECUTE FUNCTION public.s3fu_guard_written_question()""",
    rf"""
    CREATE FUNCTION public.s3_guard_application_reason() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, public AS $guard$
    DECLARE
        v_at timestamptz := public.intevia_clock_instant();
        v_owner uuid;
        v_text text;
        v_limit bigint;
        v_minimum CONSTANT integer := {REASON_MINIMUM};
        v_ceiling CONSTANT integer := {REASON_CEILING};
    BEGIN
        SELECT org.organism_id INTO v_owner
          FROM public.core_livingorganism org
          JOIN public.core_loapplicationquestionversion q ON q.living_organism_id = org.id
         WHERE org.id = NEW.living_organism_id AND q.id = NEW.question_version_id
           AND q.answer_format = 'LONG_ANSWER' AND (q.options IS NULL OR q.options = '[]'::jsonb)
           AND btrim(q.question_text, {TRIM_SET}) <> ''
           AND 'application-question-version:' || q.version_uuid::text = (
               SELECT ev.evidence_reference FROM public.core_livingorganismevent ev
                WHERE ev.living_organism_id = org.id AND ev.action = 'EFFECT_APPLICATION_QUESTION'
                  AND ev.effective_at <= v_at AND ev.received_at <= v_at AND ev.recorded_at <= v_at
                ORDER BY ev.effective_at DESC, ev.occurred_at DESC, ev.received_at DESC,
                         ev.recorded_at DESC, ev.sequence DESC, ev.event_uuid DESC LIMIT 1
           );
        IF v_owner IS NULL THEN
            RAISE EXCEPTION 'The application question could not be confirmed.'
                USING ERRCODE = '23514', CONSTRAINT = 'application_question_current';
        END IF;
        v_text := btrim(normalize(replace(replace(NEW.answer, E'\r\n', E'\n'), E'\r', E'\n'), NFC), {TRIM_SET});
        IF v_text IS NULL OR convert_to(v_text, 'UTF8') <> convert_to(NEW.answer, 'UTF8')
           OR char_length(v_text) NOT BETWEEN v_minimum AND v_ceiling THEN
            RAISE EXCEPTION 'A canonical reason within the written-answer bounds is required.'
                USING ERRCODE = '23514', CONSTRAINT = 'application_reason_canonical_length';
        END IF;
        BEGIN
            SELECT CASE WHEN count(*) = 1 AND min(lim.kind) = 'LIMIT' THEN min(lim.value) END
              INTO v_limit
              FROM public.s015_entitlement_limit(v_owner, 'application_reason_length', v_at) lim;
        EXCEPTION WHEN integrity_constraint_violation THEN
            RAISE EXCEPTION 'The organisation package could not be checked.'
                USING ERRCODE = '23514', CONSTRAINT = 'application_reason_package_limit';
        END;
        IF v_limit IS NULL OR v_limit NOT BETWEEN v_minimum AND v_ceiling
           OR char_length(v_text) > v_limit THEN
            RAISE EXCEPTION 'The organisation package does not permit this reason.'
                USING ERRCODE = '23514', CONSTRAINT = 'application_reason_package_limit';
        END IF;
        RETURN NEW;
    END
    $guard$""",
    """CREATE TRIGGER s3_10_application_reason BEFORE INSERT ON public.core_application
       FOR EACH ROW EXECUTE FUNCTION public.s3_guard_application_reason()""",
)
REMOVE_GUARDS = (
    "DROP TRIGGER s3_10_application_reason ON public.core_application",
    "DROP FUNCTION public.s3_guard_application_reason()",
    "DROP TRIGGER s3fu_11_written_question ON public.core_livingorganismevent",
    "DROP FUNCTION public.s3fu_guard_written_question()",
)


def install(apps, editor):
    with editor.connection.cursor() as cursor:
        _preflight(cursor, False)
        cursor.execute(VALID_SQL + EXTENDED + "$$")
        cursor.execute(CATALOGUE_SQL + CATALOGUE_BODY + "$$")
        clock.swap(cursor, LIMIT_SIGNATURE, limit_before, LIMIT_AFTER)
        for statement in GUARDS:
            cursor.execute(statement)


def uninstall(apps, editor):
    with editor.connection.cursor() as cursor:
        _preflight(cursor, True)
        for statement in REMOVE_GUARDS:
            cursor.execute(statement)
        clock.swap(cursor, LIMIT_SIGNATURE, LIMIT_AFTER, limit_before)
        cursor.execute("DROP FUNCTION " + CATALOGUE)
        cursor.execute(VALID_SQL + se._LIMITS_VALID_BODY + "$$")


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("core", "0146_special_circle_opening")]
    operations = [
        # One transactional column step, including the historical model state.
        migrations.RunSQL(
            sql="""
                ALTER TABLE public.core_loapplicationsettingsversion
                    ADD COLUMN directory_listed boolean NOT NULL DEFAULT false,
                    ADD CONSTRAINT application_listing_requires_open_or_closed_choice_ck CHECK (
                        NOT directory_listed OR (entitlement_choice IS NULL
                            AND entitlement_election_route IS NULL AND applications_open IS NOT NULL)
                    )
            """,
            reverse_sql="""
                DO $reverse$
                BEGIN
                    LOCK TABLE public.core_loapplicationsettingsversion IN ACCESS EXCLUSIVE MODE;
                    IF EXISTS (SELECT 1 FROM public.core_loapplicationsettingsversion WHERE directory_listed) THEN
                        RAISE EXCEPTION 'Cannot remove directory choices while a listed settings version exists. Remove listed versions in a deliberate data step first.';
                    END IF;
                    ALTER TABLE public.core_loapplicationsettingsversion
                        DROP CONSTRAINT application_listing_requires_open_or_closed_choice_ck,
                        DROP COLUMN directory_listed;
                END
                $reverse$
            """,
            state_operations=[
                migrations.AddField(
                    model_name="loapplicationsettingsversion", name="directory_listed",
                    field=models.BooleanField(default=False, db_default=False),
                ),
                migrations.AddConstraint(
                    model_name="loapplicationsettingsversion",
                    constraint=models.CheckConstraint(
                        condition=(models.Q(directory_listed=False) | models.Q(
                            entitlement_choice__isnull=True, entitlement_election_route__isnull=True,
                            applications_open__isnull=False)),
                        name="application_listing_requires_open_or_closed_choice_ck",
                    ),
                ),
            ],
        ),
        migrations.RunPython(install, uninstall),
    ]
