"""One press at a time for one subject: a session lock that is tried once and never waited for."""

import logging
from contextlib import contextmanager

from django.db import connection

log = logging.getLogger(__name__)


class Taken(Exception):
    pass


@contextmanager
def hold(key, taken=Taken):
    # Command admission requires independent top-level commits, so no one transaction can cover a
    # press. The hold keeps a second press out from the fresh read until the last act has answered.
    # Try once and answer. Waiting here would hold a web worker for each person who presses.
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", [key])
            held = cursor.fetchone()[0]
    except Exception:
        # The answer was lost, so the hold may be taken. Closing the connection ends its session, and
        # any hold with it, before the failure is passed on.
        connection.close()
        log.error("A press hold may have been taken unanswered. Connection closed.")
        raise
    if not held:
        raise taken()
    try:
        yield
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", [key])
                if not cursor.fetchone()[0]:
                    raise RuntimeError("Press hold lost")
        except Exception:
            # Closing the connection ends its session, and the session's locks with it.
            connection.close()
            log.error("A press hold could not be released. Connection closed.")
