"""Bind a new ordinary Circle's short label to its immutable birth description."""

from django.db import migrations, models


LOCK = """
LOCK TABLE public.core_circle, public.core_circlebirthdescription, public.core_rootcirclebatch
IN ACCESS EXCLUSIVE MODE;
"""

PREFLIGHT = """
DO $check$
BEGIN
    IF current_setting('server_encoding') <> 'UTF8'
       OR to_regcollation('pg_catalog."und-x-icu"') IS NULL THEN
        RAISE EXCEPTION 'Circle labels require UTF8 and ICU with und-x-icu';
    END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_trigger AS guard
        WHERE guard.tgrelid = 'public.core_circlebirthdescription'::regclass
          AND guard.tgname IN ('r_circle_description_input', 'r_immutable',
                               's015_r_no_truncate')
          AND guard.tgenabled IN ('O', 'A')) <> 3
       OR NOT EXISTS (SELECT FROM pg_catalog.pg_trigger AS guard
                       WHERE guard.tgrelid = 'public.core_rootcirclebatch'::regclass
                         AND guard.tgname = 'r_root_circle_batch_input'
                         AND guard.tgenabled IN ('O', 'A'))
       OR to_regprocedure('public.s015_lock_organisms(uuid[])') IS NULL
       OR to_regprocedure('public.r_circle_root_qualified(bigint,timestamptz,timestamptz)') IS NULL THEN
        RAISE EXCEPTION 'Check the Circle description guards and organism lock';
    END IF;
END;
$check$;
"""

INSTALL = r"""
CREATE COLLATION public.u4_label_ci
    (provider = icu, locale = 'und-u-ks-level2', deterministic = false);

-- Both are database-owned. No birth or accounting row is manufactured on upgrade.
ALTER TABLE public.core_circle ADD COLUMN label_birth_xid xid8;
ALTER TABLE public.core_circlebirthdescription ADD COLUMN label_organisation_id bigint;

CREATE UNIQUE INDEX u4_label_once
    ON public.core_circlebirthdescription
       (label_organisation_id, short_label COLLATE public.u4_label_ci)
    WHERE short_label IS NOT NULL;

-- Shared by the locked command and both insert guards. No current-state filter.
CREATE FUNCTION public.u4_label_holders(p_owner bigint)
RETURNS TABLE(anchor_id bigint, held_label text)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog
SET row_security = off
AS $holders$
    SELECT c.id::bigint,
           CASE c.kind
             WHEN 'GENERIC' THEN coalesce(d.short_label, normalize(d.name, NFC))
             WHEN 'GOVERNANCE' THEN 'Board'
             WHEN 'APPLICATION' THEN 'Applications'
             WHEN 'FINANCE' THEN 'Finance'
             WHEN 'OPERATIONS' THEN 'Operations'
           END
      FROM public.core_circle AS c
      LEFT JOIN public.core_circlebirthdescription AS d ON d.circle_id = c.id
     WHERE c.parent_organism_id = p_owner
$holders$;

CREATE FUNCTION public.u4_label_rules(
    p_owner bigint, p_name text, p_label text, p_at timestamptz, p_known timestamptz)
RETURNS TABLE(valid_shape boolean, blocked_name boolean, blocked_label boolean)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog
SET row_security = off
AS $rules$
    SELECT coalesce(char_length(p_label) BETWEEN 1 AND 14
                AND p_label IS NFC NORMALIZED
                AND p_label COLLATE pg_catalog."und-x-icu"
                    ~ '^[[:alpha:][:digit:]]+(-[[:alpha:][:digit:]]+)*$', false),
           NOT exemption.allowed AND
               p_name COLLATE pg_catalog."und-x-icu"
                   ~* '(^[^[:alnum:]]*((the|an|a)[^[:alnum:]]+)?care([^[:alnum:]]|$)|intevia)',
           NOT exemption.allowed AND
               p_label COLLATE pg_catalog."und-x-icu" ~* '(^care(-|$)|intevia)'
      FROM (SELECT public.r_circle_root_qualified(p_owner, p_at, p_known)
                   IS TRUE AS allowed) AS exemption
$rules$;

CREATE FUNCTION public.u4_circle_label_input() RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY INVOKER
SET search_path = pg_catalog
SET row_security = off
AS $guard$
DECLARE
    v_owner bigint;
    v_uuid uuid;
    v_ignore bigint;
    v_label text;
    v_birth xid8;
    v_rules record;
BEGIN
    IF TG_TABLE_SCHEMA <> 'public' THEN
        RAISE EXCEPTION 'U4_LABEL_TARGET' USING ERRCODE = '23514';
    END IF;
    -- r_root_circle_batch_input first proves the exact inventory, founder and origins.
    -- Bind its ten entries to their designated labels without changing old receipts.
    IF TG_TABLE_NAME = 'core_rootcirclebatch' AND TG_OP = 'INSERT' THEN
        IF (SELECT count(*)
              FROM jsonb_array_elements(NEW.circles) AS entry(item)
              JOIN public.core_circle AS c ON c.circle_uuid::text = entry.item->>'circle_uuid'
              JOIN public.core_circlebirthdescription AS d ON d.circle_id = c.id
              JOIN (VALUES
                ('INTEVIA Education', 'Education'),
                ('INTEVIA Library', 'Library'),
                ('INTEVIA Support', 'Support'),
                ('INTEVIA Relationships', 'Relationships'),
                ('INTEVIA Operations', 'Operations'),
                ('INTEVIA People', 'People'),
                ('INTEVIA Finance', 'Finance'),
                ('INTEVIA Legal and Compliance', 'Legal'),
                ('INTEVIA Technology', 'Technology'),
                ('INTEVIA Marketing and Communications', 'Marketing')
              ) AS required(full_name, short_label)
                ON required.full_name = d.name AND required.short_label = d.short_label
             WHERE c.parent_organism_id = NEW.living_organism_id
               AND d.name = entry.item->>'name') <> 10 THEN
            RAISE EXCEPTION 'U4_LABEL_INVENTORY' USING ERRCODE = '23514',
                CONSTRAINT = 'u4_label_inventory';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME = 'core_circle' THEN
        IF TG_OP = 'UPDATE' THEN
            IF NEW.label_birth_xid IS DISTINCT FROM OLD.label_birth_xid
               OR NEW.parent_organism_id IS DISTINCT FROM OLD.parent_organism_id
               OR NEW.kind IS DISTINCT FROM OLD.kind THEN
                RAISE EXCEPTION 'U4_LABEL_ANCHOR' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.label_birth_xid IS NOT NULL THEN
            RAISE EXCEPTION 'U4_LABEL_STAMP' USING ERRCODE = '23514';
        END IF;
        IF NEW.kind = 'GENERIC' THEN
            NEW.label_birth_xid := pg_current_xact_id();
            RETURN NEW;
        END IF;
        v_owner := NEW.parent_organism_id;
        v_label := CASE NEW.kind
            WHEN 'GOVERNANCE' THEN 'Board'
            WHEN 'APPLICATION' THEN 'Applications'
            WHEN 'FINANCE' THEN 'Finance'
            WHEN 'OPERATIONS' THEN 'Operations'
        END;
        IF v_label IS NULL THEN
            RAISE EXCEPTION 'U4_LABEL_KIND' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'core_circlebirthdescription' AND TG_OP = 'INSERT' THEN
        SELECT anchor.parent_organism_id, anchor.label_birth_xid
          INTO STRICT v_owner, v_birth
          FROM public.core_circle AS anchor
         WHERE anchor.id = NEW.circle_id AND anchor.kind = 'GENERIC';
        IF NEW.label_organisation_id IS NOT NULL
           OR v_birth IS DISTINCT FROM pg_current_xact_id() THEN
            RAISE EXCEPTION 'U4_LABEL_BIRTH' USING ERRCODE = '23514';
        END IF;
        NEW.label_organisation_id := v_owner;
        v_ignore := NEW.circle_id;
        v_label := NEW.short_label;
    ELSE
        RAISE EXCEPTION 'U4_LABEL_TARGET' USING ERRCODE = '23514';
    END IF;

    -- The lookup below needs a new snapshot after a competing writer commits.
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'U4_LABEL_SNAPSHOT' USING ERRCODE = '25000';
    END IF;
    SELECT org.organism_id INTO STRICT v_uuid
      FROM public.core_livingorganism AS org WHERE org.id = v_owner;
    PERFORM public.s015_lock_organisms(ARRAY[v_uuid]);

    IF TG_TABLE_NAME = 'core_circlebirthdescription' THEN
        SELECT * INTO STRICT v_rules FROM public.u4_label_rules(
            v_owner, NEW.name, v_label, NEW.effective_at, NEW.recorded_at);
        IF v_rules.valid_shape IS NOT TRUE THEN
            RAISE EXCEPTION 'U4_LABEL_SHAPE' USING ERRCODE = '23514',
                CONSTRAINT = 'u4_label_shape';
        END IF;
        IF v_rules.blocked_name IS NOT FALSE OR v_rules.blocked_label IS NOT FALSE THEN
            RAISE EXCEPTION 'U4_LABEL_RESERVED' USING ERRCODE = '23514',
                CONSTRAINT = 'u4_label_reserved';
        END IF;
    END IF;

    IF EXISTS (
        SELECT FROM public.u4_label_holders(v_owner) AS holder
         WHERE holder.anchor_id IS DISTINCT FROM v_ignore
           AND holder.held_label COLLATE public.u4_label_ci = v_label COLLATE public.u4_label_ci
    ) THEN
        RAISE EXCEPTION 'U4_LABEL_TAKEN' USING ERRCODE = '23505',
            CONSTRAINT = 'u4_label_once';
    END IF;
    RETURN NEW;
END;
$guard$;

CREATE TRIGGER u4_circle_label_inventory BEFORE INSERT
    ON public.core_rootcirclebatch FOR EACH ROW
    EXECUTE FUNCTION public.u4_circle_label_input();
CREATE TRIGGER u4_circle_label_anchor BEFORE INSERT OR UPDATE
    ON public.core_circle FOR EACH ROW
    EXECUTE FUNCTION public.u4_circle_label_input();
CREATE TRIGGER u4_circle_label_description BEFORE INSERT
    ON public.core_circlebirthdescription FOR EACH ROW
    EXECUTE FUNCTION public.u4_circle_label_input();
"""

REMOVE = """
DO $check$
BEGIN
    IF EXISTS (SELECT FROM public.core_circlebirthdescription AS birth
               WHERE birth.short_label IS NOT NULL
                  OR birth.label_organisation_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Recorded Circle labels exist. Refusing to remove their history.';
    END IF;
END;
$check$;
DROP TRIGGER u4_circle_label_inventory ON public.core_rootcirclebatch;
DROP TRIGGER u4_circle_label_description ON public.core_circlebirthdescription;
DROP TRIGGER u4_circle_label_anchor ON public.core_circle;
DROP FUNCTION public.u4_circle_label_input();
DROP FUNCTION public.u4_label_rules(bigint,text,text,timestamptz,timestamptz);
DROP FUNCTION public.u4_label_holders(bigint);
DROP INDEX public.u4_label_once;
ALTER TABLE public.core_circlebirthdescription DROP COLUMN label_organisation_id;
ALTER TABLE public.core_circle DROP COLUMN label_birth_xid;
DROP COLLATION public.u4_label_ci;
"""


def prepare(apps, schema_editor):
    schema_editor.execute(LOCK + PREFLIGHT, params=None)


def install(apps, schema_editor):
    schema_editor.execute(INSTALL, params=None)


def uninstall(apps, schema_editor):
    schema_editor.execute(LOCK + REMOVE, params=None)


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("core", "0143_bound_committee_refresh")]
    operations = [
        migrations.RunPython(prepare, migrations.RunPython.noop),
        migrations.AddField(
            model_name="circlebirthdescription",
            name="short_label",
            field=models.TextField(null=True, editable=False),
        ),
        migrations.RunPython(install, uninstall),
    ]
