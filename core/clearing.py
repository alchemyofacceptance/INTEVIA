"""Clear what INTEVIA promised not to keep: at most once an hour, started by a page and after that page is done.

The hour is one counter in the table of limits, so that two machines share it and no migration is needed. It starts
the clearing of guests alone, and never the command that wakes Board meetings.
"""
import logging
import os
import threading
import time
from datetime import timedelta
from importlib import import_module

from django.conf import settings
from django.db import connection, transaction

from src.intevia.services.clock import database_now

log = logging.getLogger("intevia.clearing")
SLOT = "clearing.hour"
LOOK_AGAIN = 300  # Seconds before one process asks the database again whether the hour has passed.
_turn = threading.Lock()
_next_look = 0.0


def _bounded():
    # A page that holds a row is never kept waiting by the clearing for long, nor the clearing by a page.
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout='2s'; SET LOCAL statement_timeout='10s'")


def _hour_is_ours():
    from email_foundation import limits
    from intevia.fly_health import cleared

    with transaction.atomic():
        _bounded()
        # Django closed the page's connection. Check this one before writing even the hour counter.
        with connection.cursor() as cursor:
            if not cleared(cursor):
                return False
        now = database_now()
        return limits.take(SLOT, 1, now, now + timedelta(hours=1))


def _guests():
    from core.guest_delivery import sweep

    sweep()


def _counters():
    # Counters that a page is using are passed over, so that this never waits for a sign-in, nor a sign-in for this.
    with connection.cursor() as cursor:
        cursor.execute("""DELETE FROM public.email_foundation_accountlimit WHERE key IN (
            SELECT key FROM public.email_foundation_accountlimit WHERE expires_at<=%s AND key<>%s
             LIMIT 5000 FOR UPDATE SKIP LOCKED)""", [database_now(), SLOT])


def _sign_ins():
    # Django sets when a sign-in ends by the machine's time, so Django's own clearing decides which have ended.
    import_module(settings.SESSION_ENGINE).SessionStore.clear_expired()


def clear():
    if not _hour_is_ours():
        return False
    for name, part in (("guests", _guests), ("counters", _counters), ("sign-ins", _sign_ins)):
        try:
            with transaction.atomic():
                _bounded()
                part()
        except Exception as error:
            log.error("The clearing of %s failed (%s). It is tried again in an hour.", name, type(error).__name__)
    return True


def look():
    global _next_look
    if time.monotonic() < _next_look or not _turn.acquire(blocking=False):
        return
    try:
        _next_look = time.monotonic() + LOOK_AGAIN
        clear()
    except Exception as error:
        log.error("The clearing did not start (%s).", type(error).__name__)
    finally:
        _turn.release()
        connection.close()


class AfterThePage:
    """Bind one look to the response's close, after Django's own. The website adds this only where it is served to people."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        # A site that is being checked during a release changes nothing. A second home leaves the mode out.
        if response.status_code < 500 and os.environ.get("INTEVIA_MODE", "live") == "live":
            django_close = response.close

            def close():
                django_close()
                look()

            response.close = close
        return response
