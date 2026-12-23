"""Run the release's check for demonstration two-factor secrets on the website Machine; answer in one JSON line."""
import json, os, sys

sys.path.insert(0, "/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "intevia.fly_settings"
import django
django.setup()
from core.accounts.second_step import demonstration

app, = sys.argv[1:]
# Only a count leaves the Machine. The repository is public, and so are its job logs and release records.
answer = dict(app=os.environ.get("FLY_APP_NAME") == app, passed=False, held=None)
if answer["app"]:
    try:
        held = len(demonstration.holders())
        answer.update(passed=held == 0, held=held, unrecorded=demonstration.unrecorded())
    except Exception as error:
        # An inspection that could not be completed is never a pass. Only the kind of failure leaves the Machine.
        answer.update(passed=False, held=None, cause=type(error).__name__)
print(json.dumps(answer))
