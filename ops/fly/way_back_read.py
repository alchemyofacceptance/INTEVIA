"""Read the serving image's own connection, including images predating database binding."""
import hashlib, json, os, re, sys, time

sys.path.insert(0, "/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "intevia.fly_settings"
import django
django.setup()
from django.db import connection, transaction


# The release compares one database with itself. Keep stable catalog identities,
# never statistics, physical storage locations, user rows or sequence counters.
# PostgreSQL keeps no list of rights until the first GRANT, and writes the usual ones out when that GRANT is taken
# back, as it can be for the release's own login. Both mean the same rights, so they are read as the same.
def held(rights, kind, owner):
    return ("(SELECT coalesce(jsonb_agg(jsonb_build_array(x.grantor, x.grantee, x.privilege_type, x.is_grantable) "
            "ORDER BY x.grantor, x.grantee, x.privilege_type, x.is_grantable), '[]') "
            f"FROM aclexplode(coalesce({rights}, acldefault({kind}, {owner}))) x)")


def public_schema(cursor, release_login=None, *, both=False):
    schema, kind, routine = (held(*one) for one in (
        ("nspacl", "'n'", "nspowner"), ("typacl", "'T'", "typowner"), ("proacl", "'f'", "proowner")))
    relation = held("relacl", """CASE relkind WHEN 'S' THEN 's' ELSE 'r' END::"char" """, "relowner")
    cursor.execute("SET LOCAL search_path = pg_catalog")
    cursor.execute(f"""
        WITH RECURSIVE ns AS (SELECT oid FROM pg_namespace WHERE nspname = 'public'),
        rel AS (SELECT * FROM pg_class WHERE relnamespace IN (SELECT oid FROM ns)),
        typ AS (SELECT * FROM pg_type WHERE typnamespace IN (SELECT oid FROM ns)),
        rights(owner_id, grants) AS (
          SELECT nspowner, nspacl FROM pg_namespace WHERE oid IN (SELECT oid FROM ns)
          UNION ALL SELECT relowner, relacl FROM rel
          UNION ALL SELECT typowner, typacl FROM typ
          UNION ALL SELECT proowner, proacl FROM pg_proc WHERE pronamespace IN (SELECT oid FROM ns)
          UNION ALL SELECT relowner, attacl FROM pg_attribute JOIN rel ON attrelid = rel.oid WHERE attacl IS NOT NULL
          UNION ALL SELECT defaclrole, defaclacl FROM pg_default_acl
              WHERE defaclnamespace = 0 OR defaclnamespace IN (SELECT oid FROM ns)
        ),
        principals(id) AS (
          SELECT owner_id FROM rights
          UNION SELECT grantee FROM rights CROSS JOIN LATERAL aclexplode(grants)
          UNION SELECT unnest(polroles) FROM pg_policy WHERE polrelid IN (SELECT oid FROM rel)
          UNION SELECT datdba FROM pg_database WHERE datname = current_database()
          UNION SELECT oid FROM pg_roles WHERE rolname IN ('pg_read_all_data', 'pg_write_all_data', current_user)
        ),
        members(id) AS (
          SELECT id FROM principals
          UNION SELECT member FROM pg_auth_members JOIN members ON roleid = members.id
        ),
        objects AS (
          SELECT 'schema' AS kind, to_jsonb(n) || jsonb_build_object('nspacl', {schema}) AS definition
              FROM pg_namespace n WHERE oid IN (SELECT oid FROM ns)
          UNION ALL SELECT 'grantee', jsonb_build_array(oid, rolname, rolinherit, rolsuper, rolbypassrls)
              FROM pg_roles WHERE oid IN (SELECT id FROM members)
          UNION ALL SELECT 'login', jsonb_build_array(oid, rolname) FROM pg_roles
              WHERE rolcanlogin
          UNION ALL SELECT 'membership', jsonb_build_array(roleid, member, grantor, admin_option, inherit_option, set_option)
              FROM pg_auth_members WHERE roleid IN (SELECT id FROM members)
          UNION ALL SELECT 'relation', jsonb_build_array(oid, relname, relkind, relowner, relam,
              relpersistence, relreplident, relrowsecurity, relforcerowsecurity, relispartition,
              reloptions, {relation}, relpartbound, reloftype, reltablespace) FROM rel
          UNION ALL SELECT 'column', to_jsonb(a) FROM pg_attribute a
              WHERE attrelid IN (SELECT oid FROM rel) AND attnum > 0
          UNION ALL SELECT 'default', to_jsonb(d) FROM pg_attrdef d WHERE adrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'type', to_jsonb(t) || jsonb_build_object('typacl', {kind}) FROM typ t
          UNION ALL SELECT 'enum', to_jsonb(e) FROM pg_enum e WHERE enumtypid IN (SELECT oid FROM typ)
          UNION ALL SELECT 'range', to_jsonb(g) FROM pg_range g WHERE rngtypid IN (SELECT oid FROM typ)
          UNION ALL SELECT 'constraint', to_jsonb(c) FROM pg_constraint c
              WHERE connamespace IN (SELECT oid FROM ns) OR conrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'index', to_jsonb(i) FROM pg_index i WHERE indrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'trigger', to_jsonb(t) FROM pg_trigger t WHERE tgrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'routine', to_jsonb(p) || jsonb_build_object('proacl', {routine})
              FROM pg_proc p WHERE pronamespace IN (SELECT oid FROM ns)
          UNION ALL SELECT 'view or rule', to_jsonb(v) FROM pg_rewrite v WHERE ev_class IN (SELECT oid FROM rel)
          UNION ALL SELECT 'sequence', to_jsonb(s) FROM pg_sequence s WHERE seqrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'ownership', to_jsonb(d) FROM pg_depend d
              WHERE classid = 'pg_class'::regclass AND objid IN (SELECT seqrelid FROM pg_sequence
                  WHERE seqrelid IN (SELECT oid FROM rel)) AND deptype IN ('a','i')
          UNION ALL SELECT 'partition', to_jsonb(p) FROM pg_partitioned_table p WHERE partrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'inherits', to_jsonb(i) FROM pg_inherits i WHERE inhrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'policy', to_jsonb(p) FROM pg_policy p WHERE polrelid IN (SELECT oid FROM rel)
          UNION ALL SELECT 'default grants', to_jsonb(a) FROM pg_default_acl a
              WHERE defaclnamespace = 0 OR defaclnamespace IN (SELECT oid FROM ns)
        )
        SELECT kind, definition::text FROM objects
    """)
    digest = hashlib.sha256()
    rows = sorted(cursor.fetchall())
    if release_login is not None:
        rows = without_release_login(rows, release_login)
        if rows is None:
            return None
    if not any(kind == "schema" for kind, _ in rows):
        return None
    # Keep the original stream byte for byte for ordinary releases and their automatic return.
    for row in rows:
        if row[0] != "login":
            digest.update(json.dumps(row, separators=(",", ":")).encode() + b"\n")
    ordinary = digest.hexdigest()
    for row in rows:
        if row[0] == "login":
            digest.update(json.dumps(row, separators=(",", ":")).encode() + b"\n")
    return (ordinary, digest.hexdigest()) if both else digest.hexdigest()



def without_release_login(rows, login):
    """Exclude only the disposable role and its expected membership from both streams."""
    roles = [(row, json.loads(row[1])) for row in rows if row[0] == "grantee"]
    mine = [(row, data) for row, data in roles if data[1] == login]
    owners = [data[0] for _, data in roles if data[1] == "schema_admin"]
    if len(mine) != 1 or len(owners) != 1:
        return None
    row, data = mine[0]
    if data[2:] != [True, False, False]:  # Expected inherited, ordinary login.
        return None
    oid = data[0]
    logins = [entry for entry in rows if entry[0] == "login" and json.loads(entry[1]) == [oid, login]]
    if len(logins) != 1:
        return None
    memberships = [(entry, json.loads(entry[1])) for entry in rows if entry[0] == "membership"]
    related = [(entry, values) for entry, values in memberships if oid in values[:3]]
    if len(related) != 1:
        return None
    membership, values = related[0]
    if values[:2] != [owners[0], oid] or values[3:] != [False, True, True]:
        return None
    return [entry for entry in rows if entry not in (row, membership, logins[0])]


app, host, *row = sys.argv[1:]
release_login = None
if len(row) == 2 and row[0] == "repair":
    release_login = row.pop()
    if not re.fullmatch(r"migrate_[0-9]+", release_login):
        sys.exit("Invalid disposable login.")
# Probe before opening the snapshot. A disconnected receiver may still have a backend
# finishing its last statement. Never use a snapshot older than the end of that work.
# Counted: a release's login, a login that was dropped while it works, every login that may change INTEVIA's tables,
# and anybody who is writing now. Not counted: PostgreSQL's own workers, and the provider's pooler and monitor, which
# only read or are administrators at rest. Those can be there always, and a repair would then never start.
def require_quiet():
    for turn in range(5):  # A health check or a login that is leaving is gone within seconds.
        if turn:
            time.sleep(1)
        with connection.cursor() as cursor:
            cursor.execute("""SELECT EXISTS (
                SELECT FROM pg_catalog.pg_stat_activity a LEFT JOIN pg_catalog.pg_roles r ON r.oid = a.usesysid
                WHERE a.datname = current_database() AND a.pid <> pg_backend_pid() AND a.usesysid IS NOT NULL
                  AND (r.oid IS NULL OR r.rolname ~ '^migrate_[0-9]+$'
                       OR NOT r.rolsuper AND EXISTS (
                           SELECT FROM pg_catalog.pg_class c CROSS JOIN pg_catalog.pg_roles capable
                           WHERE (capable.oid = r.oid OR pg_has_role(r.oid, capable.oid, 'MEMBER'))
                             AND c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
                             AND (has_table_privilege(capable.oid, c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
                                  OR has_any_column_privilege(capable.oid, c.oid, 'INSERT, UPDATE')
                                  OR capable.oid = c.relowner))
                       OR EXISTS (
                           SELECT FROM pg_catalog.pg_locks l
                           WHERE l.pid = a.pid AND l.locktype = 'transactionid' AND l.mode = 'ExclusiveLock'))
                UNION ALL SELECT FROM pg_catalog.pg_prepared_xacts WHERE database = current_database())""")
            if cursor.fetchone() == (False,):
                return
    print(json.dumps(dict(writers=True)))
    sys.exit()


if row == ["repair"]:
    require_quiet()
if row == ["after-release"]:
    with connection.cursor() as cursor:
        cursor.execute("""SELECT EXISTS (
            SELECT FROM pg_catalog.pg_stat_activity
            WHERE datname = current_database() AND usesysid IS NOT NULL
              AND (usename IS NULL OR usename ~ '^migrate_[0-9]+$')
            UNION ALL SELECT FROM pg_catalog.pg_prepared_xacts WHERE database = current_database())""")
        if cursor.fetchone()[0]:
            print(json.dumps(dict(writers=True)))
            sys.exit()
with transaction.atomic(), connection.cursor() as cursor:
    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    info = connection.connection.info
    if (os.environ["FLY_APP_NAME"] != app or info.host != host or info.port != 5432
            or connection.settings_dict["HOST"] != host or "PGHOSTADDR" in os.environ
            or (app.endswith("-production") and info.get_parameters().get("sslmode") != "verify-full")):
        print("{}")
        sys.exit()
    cursor.execute("SELECT current_database(), current_user, session_user, current_setting('server_version_num')::int/10000")
    answer = dict(host=host, identity=cursor.fetchone() == ("intevia", "intevia_web", "intevia_web", 17))
    if answer["identity"]:
        cursor.execute("SELECT app,name,id FROM public.django_migrations ORDER BY app,name,id")
        rows = cursor.fetchall()
        history = [(app_name, name) for app_name, name, _ in rows]
        answer.update(count=len(history), sha256=hashlib.sha256(json.dumps(history, separators=(",", ":")).encode()).hexdigest())
        if row == ["repair"]:
            answer["exclusive"] = True
        if not row or row in (["after-release"], ["repair"]):
            # Keep the way-back fingerprint above in its established order.
            names = [f"{a}.{n}" for a, n, _ in sorted(rows, key=lambda entry: entry[2])]
            try:
                with transaction.atomic():
                    answer["schema_sha256"], answer["repair_sha256"] = public_schema(cursor, release_login, both=True)
            except Exception:
                answer["schema_sha256"] = None
            answer.update(names=names, ordered_sha256=hashlib.sha256(
                json.dumps(names, separators=(",", ":")).encode()).hexdigest())
        elif row == ["last-migration"]:
            cursor.execute("SELECT app || '.' || name FROM public.django_migrations ORDER BY id DESC LIMIT 1")
            answer["last"], = cursor.fetchone() or (None,)
        elif row:
            table, key, number, field, expected = row
            cursor.execute(f'SELECT count(*) FROM public."{table}" WHERE "{key}"=%s AND "{field}"=%s', [int(number), int(expected)])
            answer["matches"], = cursor.fetchone()
if row == ["repair"]:
    # A separate transaction sees sessions that arrived while the snapshot was being read.
    require_quiet()
print(json.dumps(answer))
