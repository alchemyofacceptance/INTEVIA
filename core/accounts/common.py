"""Boundary shared by account pages. Refusal logs carry reason codes only."""

import logging
from datetime import timedelta
from functools import partial, wraps
from ipaddress import IPv6Network, ip_address

from django.conf import settings
from django.db import DatabaseError, transaction
from django.http import HttpResponse, HttpResponseNotFound
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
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


# These forms work whether or not the account pages are open.
_SIGN_IN_FORMS = frozenset({"login", "logout", "second-step-code", "second-step-recovery", "second-step-no-code"})
# Where the way back is not the refused address itself: the page to open, and the words on its button.
_WAYS_BACK = {
    "logout": ("shell", "Back to Home"),
    "account-confirm": ("account-check", "Check your email"),
    "account-reset": ("account-forgotten", "Ask for another link"),
    "second-step-finish": ("second-step-setup", "Back to two-factor authentication"),
    "second-step-cancel": ("second-step-setup", "Back to two-factor authentication"),
}


def is_account_form(name):
    """Says whether a page name is an account form: sign-in, sign-out and second-step sign-in forms always, other
    account and second-step pages only while the account pages are open. Used to choose the account refusal when a
    form's security check fails."""
    name = name or ""
    return name in _SIGN_IN_FORMS or (name.startswith(("account-", "second-step-")) and pages_open())


def csrf_refusal(request):
    """Answers a person whose account form failed the security check with a 403 page that says this request saved
    nothing and gives a way back. The page is not to be cached or indexed."""
    # Django's check refused the form before its view ran, so nothing typed was read or saved.
    name = request.resolver_match.url_name
    refused("form_security_check")
    page, action = _WAYS_BACK.get(name, (None, "Open this page again"))
    if name in ("account-confirm", "account-reset"):
        # The link in the email carries a proof that this page can no longer show. It has not been used.
        help_text = "You can also open the link in your email again."
    else:
        help_text = ("If the new form is refused too, check that your browser allows cookies, or write to "
                     + settings.INTEVIA_SUPPORT_ADDRESS + ".")
    response = render(request, "core/action_refusal.html", {
        "title": "The form could not be submitted", "why": "Its security check did not pass.",
        "effect": "This request saved nothing.", "action": action, "help_text": help_text,
        "next_url": reverse(page) if page else request.get_full_path(),
    }, status=403)
    add_never_cache_headers(response)
    response["X-Robots-Tag"] = "noindex"
    return response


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


# Fixed windows begin with the first counted attempt. The short join counters keep
# their existing keys, so deploying this change does not reset a live budget.
# Nobody is known before an account exists, so one address is everybody behind it: a hall, an office, a telephone
# network. Joining therefore keeps only the 15-minute budget per address that it had, and no longer one for the hour
# or the day, which one person's presses could close to everybody else until tomorrow (direction 488). An email
# address keeps its hour and day. An applicant is signed in and has their own budget, so "apply" keeps both.
_NETWORK = {"join": (None, None), "apply": (60, 200)}
_PERSON = (10, 25)


def entry_wait(request, purpose, *, account, destination=""):
    """Return a reason and Retry-After in seconds, or None if all counters admitted this press."""
    from math import ceil
    from email_foundation.models import AccountLimit

    try:
        source = _source(request)
        scopes = []
        if purpose == "join":
            scopes.extend([("source", source, 30, 15), ("account", account, 8, 15),
                           ("destination", destination, 8, 15)])
        person = destination if purpose == "join" else account
        for i, minutes in enumerate((60, 1440)):
            scopes.extend([(f"source.{minutes}", source, _NETWORK[purpose][i], minutes),
                           (f"person.{minutes}", person, _PERSON[i], minutes)])
        with transaction.atomic():
            now = database_now()
            retry = 0
            for scope, value, budget, minutes in scopes:
                if not value or budget is None:
                    continue
                key = salted_hmac("accounts." + purpose + "." + scope, value.casefold(),
                                  algorithm="sha256").hexdigest()
                if not take(key, budget, now, now + timedelta(minutes=minutes)):
                    until = AccountLimit.objects.get(pk=key).expires_at
                    retry = max(retry, ceil((until - now).total_seconds()))
            if retry:
                # A blocked press must not consume a different window's allowance.
                transaction.set_rollback(True)
                refused(purpose + "_entry_limit")
                reason = ("Too many attempts to open an account from this address." if purpose == "join"
                          else "Too many application attempts from this address or account.")
                wait = ceil(retry / 60)
                return (reason, f"Try again in {wait} minute{'s' if wait != 1 else ''}.", retry)
    except (DatabaseError, TypeError, ValueError, AccountLimit.DoesNotExist):
        refused(purpose + "_limit_unavailable")
        return ("We could not check the limit for this address.", "Try again in 15 minutes.", 900)
    return None


def limited(request, purpose, *, account="", destination=""):
    """Share the same 15-minute windows across processes, Machines and restarts."""
    if purpose == "join":
        return entry_wait(request, purpose, account=account, destination=destination) is not None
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
