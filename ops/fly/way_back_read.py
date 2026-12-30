"""Read the serving image's own connection, including images predating database binding."""
import hashlib, json, os, sys

sys.path.insert(0, "/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "intevia.fly_settings"
import django
django.setup()
from django.db import connection, transaction

app, host, *row = sys.argv[1:]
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
        cursor.execute("SELECT app,name FROM public.django_migrations ORDER BY app,name,id")
        history = cursor.fetchall()
        answer.update(count=len(history), sha256=hashlib.sha256(json.dumps(history, separators=(",", ":")).encode()).hexdigest())
        if not row:
            answer["names"] = [".".join(entry) for entry in history]  # So the release can count what is missing.
        if row == ["last-migration"]:
            cursor.execute("SELECT app || '.' || name FROM public.django_migrations ORDER BY id DESC LIMIT 1")
            answer["last"], = cursor.fetchone() or (None,)
        elif row:
            table, key, number, field, expected = row
            cursor.execute(f'SELECT count(*) FROM public."{table}" WHERE "{key}"=%s AND "{field}"=%s', [int(number), int(expected)])
            answer["matches"], = cursor.fetchone()
print(json.dumps(answer))
