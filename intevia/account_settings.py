"""Explicit switches for the Fly website and the disposable local Alpha."""

import os

from django.core.exceptions import ImproperlyConfigured


def switches(*, sending=False, walk=False):
    # Mail switched off does not stop a start (capture US). With mail off, joining closes itself and the
    # recovery page says that nothing was sent. The two arguments are kept for the callers and decide nothing.
    def enabled(name):
        value = os.environ.get(name, "off")
        if value not in {"on", "off"}:
            raise ImproperlyConfigured(f"Check {name}. Choose on or off.")
        return value == "on"

    pages = enabled("INTEVIA_ACCOUNT_PAGES_ENABLED")
    join = enabled("INTEVIA_ACCOUNT_JOIN_ENABLED")
    if join and not pages:
        raise ImproperlyConfigured(
            "Check INTEVIA_ACCOUNT_JOIN_ENABLED. Turn joining off until "
            "INTEVIA_ACCOUNT_PAGES_ENABLED is on."
        )
    return pages, join
