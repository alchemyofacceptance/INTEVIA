# Sent to the older version where it stands, closed, on the restored database (step B8a, capture AQX). It gives the three
# answers that are shown to the Human Governor. It reads as the website's own login, and changes nothing.
import json, os, sys

sys.path.insert(0, "/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "intevia.fly_settings"
import django
django.setup()
from django.db import connection, transaction
from intevia import site_opening

given = json.loads(GIVEN)  # noqa: F821  The sender writes this name on the line above the program.
with transaction.atomic(), connection.cursor() as cursor:
    info = connection.connection.info
    cursor.execute("SELECT current_database(), current_user, session_user, current_setting('server_version_num')::int/10000")
    if (os.environ["FLY_APP_NAME"] != given["app"] or info.host != given["host"] or info.port != 5432
            or "PGHOSTADDR" in os.environ or info.get_parameters().get("sslmode") != "verify-full"
            or cursor.fetchone() != ("intevia", "intevia_web", "intevia_web", 17)):
        print("INTEVIA opening answers: {}")
        sys.exit()
    found = site_opening.answers(cursor, given["record"], backup=given["backup"], history=given["history"],
                                 offsite=given["offsite"])
print("INTEVIA opening answers: " + json.dumps(found, sort_keys=True))
