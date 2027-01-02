from django.db import migrations, models

# A restored database may open INTEVIA by four proofs (capture AQX, direction 800). Until now a database was the original
# by two numbers that migration 0279 wrote and by one name in the code. Now the opening of a restored database stands
# on its own record: one row that says which release, which backup, from where, to where, what was compared, whose
# approval, and when. The database writes its own two numbers into the row, so no person and no script gives a number,
# and a copy of the opened database is a copy again. The database that was left gets a row too, and is shut from then on.
RULES = r"""
CREATE FUNCTION public.site_opening_input() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE last_n bigint; last_mark text; place text := '^production:[a-z0-9]{8,32}$';
BEGIN
    PERFORM pg_advisory_xact_lock(227241);  -- The lock that every removal takes its number under: none arrives meanwhile.
    NEW.database_number := (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = current_database());
    NEW.table_number := to_regclass('public.core_removalcount')::oid::bigint;
    NEW.at := public.intevia_clock_statement();
    IF NEW.kind NOT IN ('OPENED', 'LEFT') OR NEW.home !~ place OR NEW.from_home !~ place OR NEW.home = NEW.from_home
       OR NEW.release_run !~ '^[1-9][0-9]{0,19}$' THEN
        RAISE EXCEPTION 'SITE_OPENING: which release, from where and to where must be said.' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (SELECT FROM public.core_siteopening o WHERE o.kind = 'LEFT' AND o.database_number = NEW.database_number) THEN
        RAISE EXCEPTION 'SITE_OPENING: this database was left. It stays shut.' USING ERRCODE = '23514';
    END IF;
    IF NEW.kind = 'LEFT' THEN
        -- Only the database that is open here can be left, and it is left for another place.
        IF NOT public.site_cleared(NEW.from_home, NEW.from_home, '') THEN
            RAISE EXCEPTION 'SITE_OPENING: only the database that is open at its place can be left.' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    -- An opening is not refused because the two numbers are the first ones (direction 811). A restore of a whole cluster
    -- from its backup keeps every number, so the restored database reads as the one that INTEVIA made, and is told from
    -- it by its place alone. Refused here, it could never open, and the database before it would already be left.
    -- Proofs 1, 2 and 4 are judged where they can be seen, and written down here. None may be missing.
    IF NEW.backup !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' OR NEW.approved_by IS NULL OR NEW.approved_by < 1
       OR NEW.approval_run !~ '^[1-9][0-9]{0,19}$'
       OR jsonb_typeof(NEW.reading) IS DISTINCT FROM 'object'
       OR coalesce(NEW.reading->>'fingerprint', '') !~ '^[0-9a-f]{64}$' OR coalesce(NEW.reading->>'form', '') = ''
       OR jsonb_typeof(NEW.reading->'chains') IS DISTINCT FROM 'number' OR jsonb_typeof(NEW.reading->'entries') IS DISTINCT FROM 'number'
       OR jsonb_typeof(NEW.reading->'words') IS DISTINCT FROM 'number' THEN
        RAISE EXCEPTION 'SITE_OPENING: the backup, the reading of the record and the approval must all be said.' USING ERRCODE = '23514';
    END IF;
    -- Proof 3, asked of this database itself: its last removal is the one that was written down.
    SELECT c.n, c.mark INTO last_n, last_mark FROM public.core_removalcount c ORDER BY c.n DESC LIMIT 1;
    IF NEW.removal_n IS DISTINCT FROM coalesce(last_n, 0) OR NEW.removal_mark IS DISTINCT FROM coalesce(last_mark, '') THEN
        RAISE EXCEPTION 'SITE_OPENING: the last removal here is not the one that was written down. Somebody who was removed may be back. It stays shut.'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION public.site_opening_stays() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'SITE_OPENING: an opening is never changed or deleted.'; END $$;

-- May this database open at this place? The one that INTEVIA made, at the first place or on the test site's volume; or
-- the one that the newest opening names, at the place that it names. A database that was left never opens.
CREATE FUNCTION public.site_cleared(p_home text, p_first text, p_test text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    WITH here AS (SELECT (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = current_database()) AS database_number,
                         to_regclass('public.core_removalcount')::oid::bigint AS table_number),
         newest AS (SELECT o.* FROM public.core_siteopening o ORDER BY o.id DESC LIMIT 1)
    SELECT NOT EXISTS (SELECT FROM public.core_siteopening o, here WHERE o.kind = 'LEFT' AND o.database_number = here.database_number)
       AND coalesce(
           (p_home IN (p_first, p_test) AND p_home <> '' AND public.site_is_the_original())
           OR EXISTS (SELECT FROM newest, here WHERE newest.kind = 'OPENED' AND newest.home = p_home
                         AND newest.database_number = here.database_number AND newest.table_number = here.table_number),
           false)
$$;

CREATE TRIGGER site_opening_input BEFORE INSERT ON public.core_siteopening
    FOR EACH ROW EXECUTE FUNCTION public.site_opening_input();
CREATE TRIGGER site_opening_stays BEFORE UPDATE OR DELETE ON public.core_siteopening
    FOR EACH ROW EXECUTE FUNCTION public.site_opening_stays();
-- Named as the reset of the tests knows its guardians (intevia/test_postgresql_backend/operations.py).
CREATE TRIGGER s015_site_opening_no_truncate BEFORE TRUNCATE ON public.core_siteopening
    FOR EACH STATEMENT EXECUTE FUNCTION public.site_opening_stays();

-- The nightly list says how the database stands: FIRST, RESTORED (opened by four proofs), or NOT_CLEARED.
CREATE OR REPLACE FUNCTION public.removals_list(home text, first text) RETURNS SETOF text LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(227241);
    RETURN QUERY SELECT jsonb_build_object('list', 'intevia-removals-carried-out', 'v', 3,
        'written', public.intevia_clock_transaction(), 'home', home,
        'site', public.site_identity(),
        'opened', CASE WHEN NOT public.site_cleared(home, first, '') THEN 'NOT_CLEARED'
                       WHEN home = first AND public.site_is_the_original() THEN 'FIRST' ELSE 'RESTORED' END,
        'lines', (SELECT count(*) FROM public.core_removalcount))::text;
    RETURN QUERY SELECT c.text FROM public.core_removalcount c ORDER BY c.n;  -- The stored text, letter for letter.
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0520_what_a_topic_is_about"),
    ]

    operations = [
        migrations.CreateModel(
            name="SiteOpening",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=8)),
                ("release_run", models.CharField(max_length=20)),
                ("backup", models.CharField(blank=True, default="", max_length=128)),
                ("from_home", models.CharField(max_length=48)),
                ("home", models.CharField(max_length=48)),
                ("reading", models.JSONField(default=dict)),
                ("removal_n", models.BigIntegerField(null=True)),
                ("removal_mark", models.CharField(blank=True, default="", max_length=64)),
                ("approved_by", models.BigIntegerField(null=True)),
                ("approval_run", models.CharField(blank=True, default="", max_length=20)),
                ("database_number", models.BigIntegerField()),
                ("table_number", models.BigIntegerField()),
                ("at", models.DateTimeField()),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(RULES),
    ]
