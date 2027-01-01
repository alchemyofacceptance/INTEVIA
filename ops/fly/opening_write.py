# Sent to the website's Machine, and run there as the login that was made for the one approved run (step B8a, captures
# AQX and ARB). It writes the row that shuts the database that is left, and the opening of the restored one. Before
# either, it tries: a row that the database is sure to refuse, and the opening itself in a transaction that is taken
# back. It prints one line, and never a password, a host's answer or any words but the database's own refusal.
import hashlib, json, sys

ROW = ("INSERT INTO public.core_siteopening(kind, release_run, backup, from_home, home, reading, removal_n, removal_mark, "
       "approved_by, approval_run, database_number, table_number, at) "
       "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, 0, 0, now())")
RULE = "only the login made for the one approved run"
TRIAL = dict(form="trial", fingerprint="0" * 64, chains=0, entries=0, words=0)


def refusal(error):
    found = getattr(error, "diag", None) or getattr(getattr(error, "__cause__", None), "diag", None)
    words = (getattr(found, "message_primary", None) or "").splitlines()
    return words[0] if words and words[0].startswith("SITE_OPENING: ") else "The database refused it."


def listed(cursor):
    # The list of migrations, counted and marked as the way back reads it (ops/fly/way_back_read.py).
    cursor.execute("SELECT app, name FROM public.django_migrations ORDER BY app, name, id")
    history = [list(row) for row in cursor.fetchall()]
    return [len(history), hashlib.sha256(json.dumps(history, separators=(",", ":")).encode()).hexdigest()]


def standing(cursor, given):
    # Which database is this? The login, and the list of migrations: the one that is left holds the release's own
    # migration, and the restored one holds the list from before it.
    cursor.execute("SELECT current_database(), session_user::text, current_user::text, current_setting('server_version_num')::int/10000")
    if cursor.fetchone() != (given.get("database", "intevia"), given["login"], given["login"], 17):
        return "This is not the login of the one run, or not INTEVIA's database."
    if given["act"] == "try":
        return None
    same = listed(cursor) == list(given["before"])
    if given["act"] in ("rehearse", "open") and not same:
        return "This database does not hold the list of migrations from before the release. It is not the restored one."
    if given["act"] == "leave" and same:
        return "This database holds the list of migrations from before the release. It is not the one that is left."
    return None


def already_left(cursor, row):
    cursor.execute("SELECT EXISTS (SELECT FROM public.core_siteopening o WHERE o.kind = 'LEFT' "
                   "AND o.database_number = (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = current_database()) "
                   "AND o.release_run = %s AND o.from_home = %s AND o.home = %s)",
                   [row["release_run"], row["from_home"], row["home"]])
    return cursor.fetchone()[0]


def trial(cursor, given):
    # After a committed departure 0530 refuses all inserts before the login rule can speak.
    # Only the source of this exact journey can report that its work is already done.
    leaving = given.get("leaving")
    if leaving and given["here"] == leaving["from_home"] and already_left(cursor, leaving):
        return "left before"
    # An opening that names another run as its approval. Rights, both rules' reads and the last removal are all passed
    # before the last rule refuses it, so that refusal alone says that this login can add a row. Nothing is kept.
    cursor.execute("BEGIN")
    try:
        cursor.execute("SELECT c.n, c.mark FROM public.core_removalcount c ORDER BY c.n DESC LIMIT 1")
        last = cursor.fetchone() or (0, "")
        other = "2" if given["login"] == "opening_1" else "1"
        cursor.execute(ROW, ["OPENED", "1", "trial", given["here"], "production:trial0000", json.dumps(TRIAL), last[0], last[1], 1, other])
        return "taken"  # It must never be: the row names another run.
    except Exception as error:
        said = refusal(error)
        return "refused by the rule" if RULE in said else "no right" if said == "The database refused it." else said
    finally:
        cursor.execute("ROLLBACK")


def opened(cursor, given, keep):
    row = given["opening"]
    values = ["OPENED", row["release_run"], row["backup"], row["from_home"], row["home"], json.dumps(row["reading"]),
              row["removal"][0], row["removal"][1], row["approved_by"], row["approval_run"]]
    cursor.execute("BEGIN")
    try:
        # A timed-out call can still be committing. Take the trigger's lock before reading.
        cursor.execute("SELECT pg_advisory_xact_lock(227241)")
        cursor.execute("SELECT o.kind, o.release_run, o.from_home, o.home, o.backup, o.reading::text, "
                       "o.removal_n, o.removal_mark, o.approved_by, public.site_cleared(%s, '', '') "
                       "FROM public.core_siteopening o ORDER BY o.id DESC LIMIT 1", [row["home"]])
        last = cursor.fetchone()
        if last and last[:2] == ("OPENED", row["release_run"]):
            # A fresh approval has a new run number. Keep the original approval and all its evidence.
            same = (last[2:5] == (row["from_home"], row["home"], row["backup"]) and json.loads(last[5]) == row["reading"]
                    and last[6:9] == tuple(values[6:9]) and last[9])
            if not same or keep:
                cursor.execute("ROLLBACK")
                return "opened before" if same else "SITE_OPENING: the existing opening differs."
        cursor.execute(ROW, values)
    except Exception as error:
        cursor.execute("ROLLBACK")
        return refusal(error)
    cursor.execute("COMMIT" if keep else "ROLLBACK")
    return "opened" if keep else "taken"


def left(cursor, given):
    row = given["leaving"]
    cursor.execute("BEGIN")
    try:
        cursor.execute("SELECT pg_advisory_xact_lock(227241)")
        if already_left(cursor, row):
            cursor.execute("ROLLBACK")
            return "left before"
        cursor.execute(ROW, ["LEFT", row["release_run"], "", row["from_home"], row["home"], "{}", None, "", None, row["approval_run"]])
    except Exception as error:
        cursor.execute("ROLLBACK")
        return refusal(error)
    cursor.execute("COMMIT")
    return "left"


def act(cursor, given):
    wrong = standing(cursor, given)
    if wrong:
        return wrong
    if given["act"] == "try":
        return trial(cursor, given)
    if given["act"] == "leave":
        return left(cursor, given)
    return opened(cursor, given, given["act"] == "open")


def main(given):
    import psycopg
    try:
        link = psycopg.connect(host=given["host"], port=5432, dbname="intevia", user=given["login"], password=given["password"],
                               sslmode="verify-full", sslrootcert="/etc/ssl/certs/ca-certificates.crt", connect_timeout=10,
                               gssencmode="disable", autocommit=True)
    except Exception:
        return "no connection"
    try:
        with link.cursor() as cursor:
            if link.info.host != given["host"] or link.info.port != 5432:
                return "no connection"
            return act(cursor, given)
    except Exception:
        return "not known"  # The answer was lost. Whether a row was written is read again by whoever asks.
    finally:
        link.close()


if "GIVEN" in globals():
    print("INTEVIA opening write: " + json.dumps(main(json.loads(GIVEN))))  # noqa: F821
