"""The count of removals (directions 278, 311, 335 and 339).

One ordinary table, core_removalcount: a number, a request, a kind, a mark, and the removal's line, which is the exact
instruction as it was carried out. One function makes the line, one gives the next number under advisory lock 227241 in the
removal's own transaction, and one writes the list under the same lock, for the nightly file
(ops/backup/removals_list.sql). A row of the count is never changed or deleted, and the table is never emptied (new guards;
none is weakened).

The line is written once, as text, in the column ``text``, and that text is what the nightly list, the email and the
Privacy Coordinator's page show, letter for letter (direction 335). Nobody makes it a second time. It ends in its own
mark: ``, "mark": "<64 letters>"}``. The mark is SHA-256 over the mark before, a colon, and the text without that ending,
closed with ``}``. So a reader checks a line by cutting text, and never by writing JSON again. ``line`` holds the same as
JSON, for questions alone. Every line names its kind (``carried-out`` is the one kind made here; ``asked``, ``taken-back``
and ``claim`` come with the way back from a backup, C1-2217), its site, and the moment it was written, all inside the mark.
There is one row for each request and kind.

A row that would break the record is refused, whoever writes it (direction 339), because no row can be mended later. Three
constraints say which kinds there are, that a claim alone names no request, and that numbers begin at 1. One trigger,
removal_count_holds, takes the same lock and then asks of each new row: is its number the next, do its text, its columns and
its line say the same, does its mark hold over the mark before it, is it one line for whoever reads the list line by line, and, for
a removal that was carried out, is it the line of a removal that this database holds. The way back writes its rows under
these rules too. It writes a line before its removal, so it brings its own form of the last rule (C1-2217, migration 0330).

public.site_is_the_original() says whether this database is the one INTEVIA made here, or a copy. It holds two numbers that
PostgreSQL gave when this migration ran: the database's own, and that of core_removalcount. A copy brings the function with
the old numbers, and PostgreSQL gives the database or the table a new one. public.site_numbers() gives each number beside the
one that PostgreSQL gives now, so that the website's log can show all four. A restart, a release, a failover and an update of
PostgreSQL change neither. No later migration may drop core_removalcount and make it again: that would shut the site.

Release 3 is on no site, so there is nothing to number here. Where a removal has been carried out already, this migration
stops: that removal would take no number and be in no list, and nobody would be told. Forward-only (practice item 340)."""

from django.db import migrations, models

EMPTY = r"""
DO $empty$ BEGIN
    IF EXISTS (SELECT FROM public.core_removalstep WHERE step = 'CARRIED_OUT') THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: a removal was carried out here before removals were counted. It would be in no list. Nothing was changed. Call a builder.';
    END IF;
END $empty$;
"""

SQL = r"""
-- In plpgsql, because the table of the private page comes with the next migration (0301), before anybody can press.
CREATE FUNCTION public.removal_line(asked uuid) RETURNS jsonb LANGUAGE plpgsql STABLE AS $$ BEGIN RETURN (
    SELECT jsonb_build_object(
        'person', encode(sha256(convert_to('intevia-removal-carried-out-v1:' || i.identity_id::text, 'UTF8')), 'hex'),
        'request', r.request_uuid::text, 'number', r.number, 'asked', r.created_at,
        -- When INTEVIA decided, and until when the private page with the decision can be read.
        'decided', (SELECT min(s.at) FROM public.core_removalstep s
                     WHERE s.request_id = r.id AND s.step IN ('GRANTED', 'GRANTED_IN_PART')),
        'page_ends', (SELECT p.ends_at FROM public.core_removaldecisionlink p WHERE p.request_id = r.id),
        -- Every organisation the person had left before the press, and when. The press refuses while they are in one.
        'left', coalesce((SELECT jsonb_agg(jsonb_build_object('organisation', l.organism_id::text, 'at',
                  (SELECT t.effective_at FROM public.core_organismmembershiptransition t
                    WHERE t.membership_id = m.id ORDER BY t.sequence DESC LIMIT 1)) ORDER BY l.organism_id::text, m.id)
              FROM public.core_organismmembership m JOIN public.core_livingorganism l ON l.id = m.living_organism_id
             WHERE m.identity_id = i.id), '[]'),
        'carried_out', (SELECT s.at FROM public.core_removalstep s WHERE s.request_id = r.id AND s.step = 'CARRIED_OUT'),
        'outcome', (SELECT s.step FROM public.core_removalstep s
                     WHERE s.request_id = r.id AND s.step IN ('GRANTED', 'GRANTED_IN_PART') ORDER BY s.at, s.id LIMIT 1),
        -- The posts whose words went. The title of a Topic went with its first post.
        'posts', coalesce((SELECT jsonb_agg(DISTINCT v.post_uuid::text ORDER BY v.post_uuid::text) FROM public.core_removedtext t
              JOIN public.core_discpostversion v ON v.version_uuid = t.version_uuid WHERE t.request_id = r.id AND t.kind = 'POST'), '[]'),
        -- The Boards whose record keeps the name, and those where it came off.
        'name_kept', coalesce((SELECT jsonb_agg(l.organism_id::text ORDER BY l.organism_id::text) FROM public.core_keptname k
              JOIN public.core_livingorganism l ON l.id = k.living_organism_id WHERE k.request_id = r.id), '[]'),
        'name_off', coalesce((SELECT jsonb_agg(l.organism_id::text ORDER BY l.organism_id::text) FROM public.core_removalground g
              JOIN public.core_livingorganism l ON l.id = g.living_organism_id
             WHERE g.request_id = r.id AND g.ground = 'NAME_OFF_DANGER'), '[]'),
        -- The kinds of ground alone. The sentence of "another reason" stays on its own row, and out of every list and email.
        'grounds', coalesce((SELECT jsonb_agg(g.ground ORDER BY g.ground) FROM public.core_removalground g
             WHERE g.request_id = r.id AND g.ground <> 'NAME_OFF_DANGER'), '[]'))
      FROM public.core_supportrequest r JOIN public.core_identity i ON i.id = r.sender_id WHERE r.request_uuid = asked);
END $$;

-- This site's own identity: the same in a copy of it, and other in every other site. The list's heading and every line say it.
CREATE FUNCTION public.site_identity() RETURNS text LANGUAGE sql STABLE AS $$
    SELECT encode(sha256(convert_to('intevia-site-v1:' || (extract(epoch FROM m.applied) * 1000000)::bigint::text, 'UTF8')), 'hex')
      FROM public.django_migrations m WHERE m.app = 'core' ORDER BY m.id LIMIT 1 $$;

CREATE FUNCTION public.removal_counted(asked uuid) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE last_n bigint; last_mark text; whole jsonb; body text; said text; at_ timestamptz;
BEGIN
    PERFORM pg_advisory_xact_lock(227241);
    SELECT c.n INTO last_n FROM public.core_removalcount c WHERE c.request_uuid = asked AND c.kind = 'carried-out';
    IF FOUND THEN RETURN last_n; END IF;
    SELECT c.n, c.mark INTO last_n, last_mark FROM public.core_removalcount c ORDER BY c.n DESC LIMIT 1;
    last_n := coalesce(last_n, 0) + 1;
    at_ := public.intevia_clock_transaction();
    whole := public.removal_line(asked) || jsonb_build_object('v', 4, 'n', last_n, 'kind', 'carried-out',
                                                              'site', public.site_identity(), 'written', at_);
    IF whole->>'carried_out' IS NULL THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: only a removal that was carried out takes a number.';
    END IF;
    -- The text is made here, once. The mark is over it, and its ending is added as text: nothing writes the line again.
    body := whole::text;
    last_mark := encode(sha256(convert_to(coalesce(last_mark, 'intevia-removal-count-v1') || ':' || body, 'UTF8')), 'hex');
    said := left(body, length(body) - 1) || ', "mark": "' || last_mark || '"}';
    INSERT INTO public.core_removalcount (n, request_uuid, kind, mark, line, text, at)
    VALUES (last_n, asked, 'carried-out', last_mark, said::jsonb, said, at_);
    RETURN last_n;
END $$;

CREATE FUNCTION public.removal_count_stays() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'REMOVAL_COUNT: a counted removal is never changed or deleted.'; END $$;
CREATE TRIGGER removal_count_stays BEFORE UPDATE OR DELETE ON public.core_removalcount
    FOR EACH ROW EXECUTE FUNCTION public.removal_count_stays();
CREATE TRIGGER removal_count_no_truncate BEFORE TRUNCATE ON public.core_removalcount
    FOR EACH STATEMENT EXECUTE FUNCTION public.removal_count_stays();

-- A new row is checked here, whoever writes it: a fault in later code would otherwise be kept for good (direction 339).
CREATE FUNCTION public.removal_count_holds() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE last_n bigint; last_mark text; said jsonb; ending text := ', "mark": "' || NEW.mark || '"}';
BEGIN
    PERFORM pg_advisory_xact_lock(227241);  -- The lock that every number is given under. Held already, it is had at once.
    SELECT c.n, c.mark INTO last_n, last_mark FROM public.core_removalcount c ORDER BY c.n DESC LIMIT 1;
    IF NEW.n IS DISTINCT FROM coalesce(last_n, 0) + 1 THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: the next number is %, and not %.', coalesce(last_n, 0) + 1, NEW.n USING ERRCODE = '23514';
    END IF;
    -- Each key once: with a key said twice, one reader could take the first and another the last.
    IF (NEW.text IS JSON OBJECT WITH UNIQUE KEYS) IS NOT TRUE THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: the text is not one JSON object with each key once.' USING ERRCODE = '23514';
    END IF;
    said := NEW.text::jsonb;
    IF NEW.line IS DISTINCT FROM said THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: the line is not the text.' USING ERRCODE = '23514';
    END IF;
    IF said->'n' IS DISTINCT FROM to_jsonb(NEW.n) OR said->'kind' IS DISTINCT FROM to_jsonb(NEW.kind::text)
       OR said->'request' IS DISTINCT FROM to_jsonb(NEW.request_uuid::text) THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: the text names another number, kind or request than its row.' USING ERRCODE = '23514';
    END IF;
    IF right(NEW.text, length(ending)) IS DISTINCT FROM ending
       OR NEW.mark IS DISTINCT FROM encode(sha256(convert_to(coalesce(last_mark, 'intevia-removal-count-v1') || ':'
              || left(NEW.text, length(NEW.text) - length(ending)) || '}', 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: the mark does not hold.' USING ERRCODE = '23514';
    END IF;
    -- The nightly export reads one physical line per row (Python str.splitlines).
    IF NEW.text ~ U&'[\000A-\000D\001C-\001E\0085\2028\2029]' THEN
        RAISE EXCEPTION 'REMOVAL_COUNT: more than one physical line.' USING ERRCODE = '23514';
    END IF;
    -- A removal that was carried out has its line, and nothing else has one (direction 369). A missing request and a second
    -- line for one request are refused by the table's own constraints.
    IF NEW.kind = 'carried-out' AND NEW.request_uuid IS NOT NULL AND NOT EXISTS
       (SELECT FROM public.core_removalcount WHERE request_uuid = NEW.request_uuid AND kind = NEW.kind) THEN
        IF said->>'carried_out' IS NULL OR said - 'mark' IS DISTINCT FROM
           (public.removal_line(NEW.request_uuid) || jsonb_build_object(
            'v', 4, 'n', NEW.n, 'kind', NEW.kind, 'site', public.site_identity(), 'written', NEW.at)) THEN
            RAISE EXCEPTION 'REMOVAL_COUNT: no matching completion.' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER removal_count_holds BEFORE INSERT ON public.core_removalcount
    FOR EACH ROW EXECUTE FUNCTION public.removal_count_holds();
"""

ORIGINAL = r"""
DO $make$ BEGIN
    EXECUTE format($made$CREATE OR REPLACE FUNCTION public.site_numbers(OUT database_made bigint, OUT database_here bigint,
            OUT table_made bigint, OUT table_here bigint) LANGUAGE sql STABLE AS $$
        SELECT %s::bigint, (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = current_database()),
               %s::bigint, to_regclass('public.core_removalcount')::oid::bigint $$$made$,
        (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = current_database()),
        'public.core_removalcount'::regclass::oid::bigint);
END $make$;
CREATE OR REPLACE FUNCTION public.site_is_the_original() RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce(database_here = database_made AND table_here = table_made, false) FROM public.site_numbers() $$;
"""

LIST = r"""
CREATE FUNCTION public.removals_list(home text, first text) RETURNS SETOF text LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(227241);
    RETURN QUERY SELECT jsonb_build_object('list', 'intevia-removals-carried-out', 'v', 3,
        'written', public.intevia_clock_transaction(), 'home', home,
        'site', public.site_identity(),
        'opened', CASE WHEN home = first AND public.site_is_the_original() THEN 'FIRST' ELSE 'NOT_CLEARED' END,
        'lines', (SELECT count(*) FROM public.core_removalcount))::text;
    RETURN QUERY SELECT c.text FROM public.core_removalcount c ORDER BY c.n;  -- The stored text, letter for letter.
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0276_what_a_removal_closed"),
    ]

    operations = [
        migrations.RunSQL(EMPTY, migrations.RunSQL.noop),
        migrations.CreateModel(
            name="RemovalCount",
            fields=[
                ("n", models.BigIntegerField(primary_key=True, serialize=False)),
                ("request_uuid", models.UUIDField(blank=True, null=True)),
                ("kind", models.CharField(max_length=16)),
                ("mark", models.CharField(max_length=64)),
                ("line", models.JSONField()),
                ("text", models.TextField()),
                ("at", models.DateTimeField()),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("request_uuid", "kind"), name="removal_count_one_for_each_request_and_kind"),
                    models.CheckConstraint(condition=models.Q(("kind__in", ["carried-out", "asked", "taken-back", "claim"])),
                                           name="removal_count_kind"),
                    models.CheckConstraint(
                        condition=models.Q(models.Q(("kind", "claim"), ("request_uuid__isnull", True)),
                                           models.Q(models.Q(("kind", "claim"), _negated=True), ("request_uuid__isnull", False)),
                                           _connector="OR"),
                        name="removal_count_a_claim_alone_has_no_request"),
                    models.CheckConstraint(condition=models.Q(("n__gte", 1)), name="removal_count_begins_at_one"),
                ],
            },
        ),
        migrations.RunSQL(SQL, migrations.RunSQL.noop),
        migrations.RunSQL(ORIGINAL, migrations.RunSQL.noop),
        migrations.RunSQL(LIST, migrations.RunSQL.noop),
    ]
