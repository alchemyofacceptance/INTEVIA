# Sent on stdin to the exact image pulled by the test job. No network or deployment settings.
import json
import os
import secrets
import sys

sys.path.insert(0, "/app")
os.environ.update(DJANGO_SETTINGS_MODULE="intevia.settings", DJANGO_SECRET_KEY=secrets.token_urlsafe(),
                  INTEVIA_DATABASE_ENGINE="postgresql", INTEVIA_POSTGRES_DB="unused",
                  INTEVIA_POSTGRES_USER="unused", INTEVIA_POSTGRES_PASSWORD=secrets.token_urlsafe())

import django
from django.db.migrations.loader import MigrationLoader

django.setup()
loader = MigrationLoader(None)
if loader.replacements or loader.detect_conflicts() or not loader.disk_migrations:
    sys.exit(1)
flags = {".".join(key): migration.atomic for key, migration in loader.disk_migrations.items()}
if any(type(value) is not bool for value in flags.values()):
    sys.exit(1)
print(json.dumps(flags, sort_keys=True, separators=(",", ":")))
