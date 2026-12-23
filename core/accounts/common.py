"""Boundary shared by account pages. Refusal logs carry reason codes only."""

import logging
from datetime import timedelta
from functools import partial, wraps
from ipaddress import IPv6Network, ip_address

from django.conf import settings
from django.db import DatabaseError, transaction
from django.http import HttpResponse, HttpResponseNotFound
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from email_foundation.limits import spent, take
from email_foundation import mail
from src.intevia.services.clock import database_now

log = logging.getLogger("intevia.accounts")
PENDING_APPLICATION = "account_application"


def refused(code):
    log.warning("Account request refused (%s)", code)


def pages_open():
    return getattr(settings, "INTEVIA_ACCOUNT_PAGES_ENABLED", False) is True


def joining_open():
    return (pages_open() and getattr(settings, "INTEVIA_ACCOUNT_JOIN_ENABLED", False) is True
            and (mail.delivers() or settings.SETTINGS_MODULE == "intevia.alpha_settings"))


def account_page(view=None, *, joining=False):
    if view is None:
        return partial(account_page, joining=joining)

    @sensitive_post_parameters()
    @never_cache
    @require_http_methods(["GET", "POST"])
    @csrf_protect
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not pages_open() or (joining and not joining_open()):
            refused("pages_closed")
            return HttpResponseNotFound()
        try:
            response = view(request, *args, **kwargs)
        except DatabaseError as error:
            refused(type(error).__name__)
            response = HttpResponse(
                "We could not check the account. Please try signing in again.", status=503
            )
        response["Referrer-Policy"] = "no-referrer"
        response["X-Robots-Tag"] = "noindex"
        return response

    return guarded


def _source(request):
    # Only the direct Fly Proxy may supply the visitor header. Never parse XFF.
    if getattr(settings, "INTEVIA_ACCOUNT_FLY", False):
        value = request.META.get("HTTP_FLY_CLIENT_IP", "")
    else:
        value = request.META.get("REMOTE_ADDR")
        if not value:
            return "unknown"
    if "%" in value:
        raise ValueError
    client = ip_address(value)
    if client.version == 4:
        return str(client)
    return str(client.ipv4_mapped or IPv6Network((client, 64), strict=False))


def limited(request, purpose, *, account="", destination=""):
    """Share the same 15-minute windows across processes, Machines and restarts."""
    try:
        source = _source(request)
    except (TypeError, ValueError):
        refused("invalid_fly_client_ip" if getattr(settings, "INTEVIA_ACCOUNT_FLY", False) else "invalid_remote_addr")
        return True
    try:
        with transaction.atomic():
            now = database_now()
            for scope, value, budget in (
                ("source", source, 30), ("account", account, 8), ("destination", destination, 8),
            ):
                if not value:
                    continue
                key = salted_hmac("accounts." + purpose + "." + scope, value.casefold(),
                                  algorithm="sha256").hexdigest()
                if not take(key, budget, now, now + timedelta(minutes=15)):
                    refused(purpose + "_" + scope + "_limit")
                    return True
    except DatabaseError as error:
        refused("rate_store_unavailable_" + type(error).__name__)
        return True
    return False


TOO_MANY_WRONG_PASSWORDS = "Too many failed sign-ins from here. Please try again in 15 minutes."


def _wrong_password_keys(request, username):
    # A failed sign-in is counted for this network address, and for this address with this username.
    # Never for the username alone, so a guesser elsewhere cannot hold the owner off from the owner's
    # own address. An owner who shares the guesser's address is held with them until the 15 minutes
    # end, and can still sign in from any address that is not held.
    source = _source(request)
    name = " ".join(str(username or "").split()).casefold()[:150]
    for scope, value, budget in (("source", source, 30), ("pair", source + "|" + name if name else "", 8)):
        if value:
            yield salted_hmac("accounts.sign_in_wrong." + scope, value, algorithm="sha256").hexdigest(), budget


def wrong_passwords_held(request, username):
    # True when this place has had too many failed sign-ins in 15 minutes. Reads only.
    try:
        now = database_now()
        if any(spent(key, budget, now) for key, budget in _wrong_password_keys(request, username)):
            refused("sign_in_wrong_password_limit")
            return True
    except (TypeError, ValueError):
        refused("sign_in_invalid_client_address")
        return True
    except DatabaseError as error:
        refused("rate_store_unavailable_" + type(error).__name__)
        return True
    return False


def count_wrong_password(request, username):
    # Count one failed sign-in: a wrong password or an unknown username. The sign-in page calls this
    # only when the username and password were refused together. A person whose access is closed is
    # refused with the right password and not counted; with a wrong one they are counted like anyone.
    # A sign-in that succeeds is never counted.
    try:
        with transaction.atomic():
            now = database_now()
            for key, budget in _wrong_password_keys(request, username):
                take(key, budget, now, now + timedelta(minutes=15))
    except (TypeError, ValueError, DatabaseError) as error:
        refused("sign_in_wrong_password_not_counted_" + type(error).__name__)
