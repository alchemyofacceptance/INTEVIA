from django.conf import settings
from django.db import Error, transaction

from core import what_changed
from core.models import ReleaseDay
from src.intevia.services.clock import database_now


def opened():
    ReleaseDay.objects.bulk_create([ReleaseDay(release=what_changed.releases()[0].slug, since=database_now())],
                                   ignore_conflicts=True)


def days():
    try:
        with transaction.atomic():
            return dict(ReleaseDay.objects.values_list("release", "since"))
    except Error:
        return {}  # The words matter more than the day.


def on_trial(release):
    return settings.INTEVIA_TEST_SITE and release is what_changed.releases()[0]
