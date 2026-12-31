-- The read-only login of the hourly stamp. Run once on each database, as its owner, in psql.
-- No password is written here or in any statement: after this file, type  \password intevia_stamp
-- and give the same value to the stamp app as its PGPASSWORD secret.
-- The login can read the thirteen chains and run the functions that recompute a link. It can change nothing.
CREATE ROLE intevia_stamp LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
ALTER ROLE intevia_stamp SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA public TO intevia_stamp;
DO $$
DECLARE m record;
BEGIN
    FOR m IN SELECT anchor_token, event_table FROM public.s015_anchor_map() LOOP
        EXECUTE format('GRANT SELECT ON public.%I, public.%I TO intevia_stamp', m.anchor_token, m.event_table);
    END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION public.s015_anchor_map(), public.s015_0022_digest(text, text),
    public.s015_0022_l1_preimage(regclass, jsonb), public.s015_canonical_event_record(regclass, jsonb),
    public.s015_canonical_value(regtype, jsonb), public.s015_canonical_json_string(text),
    public.s015_canonical_json_ts(timestamptz), public.s015_canonical_ts(timestamptz) TO intevia_stamp;
-- After 0392. For an existing login run this grant alone. No access to the lines or their keys.
GRANT EXECUTE ON FUNCTION public.cv_stamp_faults() TO intevia_stamp;
