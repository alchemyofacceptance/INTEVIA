"""Read the public receipts once and tell INTEVIA Support when something is wrong with them.

Run each hour by a scheduled Machine of the website's own image: ``python manage.py stamp_watch``.
With no INTEVIA_RECEIPTS_ADDRESS set it does nothing and says so.
"""
from django.conf import settings
from django.core.management.base import BaseCommand

from core import models, stamp_watch, support
from src.intevia.services.clock import database_now


def closed(key):
    # When INTEVIA Support closed the request of this fault, or None where it is open or there is none yet. It is only read here.
    return models.SupportRequest.objects.filter(kind="FAULT", fault__key=key, status="CLOSED").values_list("closed_at", flat=True).first()


class Command(BaseCommand):
    help = "Tell INTEVIA Support if the hourly stamp reports a mismatch, is not signed, begins again or has stopped, or if one timestamp service has fallen silent."

    def handle(self, *args, **options):
        base = getattr(settings, "INTEVIA_RECEIPTS_ADDRESS", "")
        if not base:
            self.stdout.write("INTEVIA_RECEIPTS_ADDRESS is not set. Nothing was read.")
            return
        now = database_now()
        found = stamp_watch.judge(base, now)
        if not found:
            self.stdout.write("The last hours' stamps report nothing for INTEVIA Support.")
            return
        # Outside any transaction: a fault opens its own, and never raises. Each thing found is told by itself.
        # A key that names its hour, as a mismatch's does, is one request, however many hourly looks see it. A service's key names
        # the hour in which its silence began, so a second silence is a request of its own. That no service signs has no hour in its
        # key, and is one request too. While either lasts, a request that was closed comes back a day after (stamp_watch.BACK_AFTER).
        for key, title, cause, facts in found:
            back = stamp_watch.comes_back(key, facts, closed(key), now)
            once = not back and (":" in key or key == stamp_watch.UNSIGNED)
            told = support.fault(key, title, cause, facts=facts, once=once, complete=stamp_watch.ENDED)
            self.stdout.write(f"{title}. " + (
                "INTEVIA Support could not be told." if not told else "INTEVIA Support knows of it already. Nothing new was told." if told is True
                else "INTEVIA Support has been told again: its request was closed, and has come back." if back else "INTEVIA Support has been told."))
