"""Entry to organisation applications and the local return from sign-in."""

import logging
import re
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from core.cache import personal_response
from core.models import Identity
from django.db import DatabaseError, InterfaceError
from django.shortcuts import redirect, render
from django.urls import Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_safe
from src.intevia.services import organism_application_reads as reads

_LOG = logging.getLogger(__name__)
_RETURNS = "organisation_apply_returns"
_ENTRY_NAMES = frozenset({
    "application_link",
    "application_settings",
    "decline_application",
    "accept_application",
    "claim_application",
    "office_application",
    "application_queue",
    "withdraw_application",
    "my_application",
    "f0-explore", "f0-organisation", "organisation_home",
    "organisation_directory", "my_applications", "organisation_apply",
})


def access_status(request):
    person = getattr(request, "intevia_identity", None)
    if not isinstance(person, Identity) or person.credential_id != request.user.pk:
        _LOG.warning("Application entry refused. Account binding unavailable.")
        return 403
    try:
        reads.OrganismApplicationReader(authority=None, clock=None)._discovery_account(person)
    except reads.S015ApplicationRefused:
        _LOG.warning("Application entry refused. Current account or registration unconfirmed.")
        return 403
    except (DatabaseError, InterfaceError) as exc:
        _LOG.warning("Application entry refused. Registration read failed. %s", type(exc).__name__)
        return 503
    return 200


def access_card(request, status=403):
    return render(request, "core/application_entry.html", {
        "entry_denied": True, "hide_membership_navigation": True,
    }, status=status)


def expired_entry(request):
    if request.method not in {"GET", "HEAD"}:
        return None
    try:
        match = resolve(request.path_info, urlconf=getattr(request, "urlconf", None))
    except Resolver404:
        return None
    if match.url_name not in _ENTRY_NAMES:
        return None
    request.resolver_match = match
    _LOG.warning("Application entry refused. Session expired or no longer valid.")
    return access_card(request)


def failed_memberships(request, exc):
    _LOG.warning("Organisation entry refused. Membership read failed. %s", type(exc).__name__)
    return access_card(request, 503)


def _sign_in(request, token):
    from core.ui_views import is_prefetch

    from core.accounts.common import joining_open

    welcome = None
    if token is not None:
        try:
            welcome = reads.OrganismApplicationReader(authority=None, clock=None).public_application(token)
        except (DatabaseError, InterfaceError) as exc:
            _LOG.warning("Apply link unavailable. %s", type(exc).__name__)
        if welcome is None:
            response = _unavailable(request, "No current public application.")
            response["Referrer-Policy"] = "no-referrer"
            return response
    url = reverse("login")
    # The public page and login URL carry only a random reference. Never echo the shared token.
    handle = ""
    if token is not None and request.method == "GET" and not is_prefetch(request):
        handle = uuid4().hex
        pending = request.session.get(_RETURNS, {})
        pending = dict(list(pending.items())[-7:])
        pending[handle] = token if token.isascii() and len(token) <= 256 else ""
        request.session[_RETURNS] = pending
    if token is not None:
        url += "?" + urlencode({"application": handle})
    context = {"application_login_url": url}
    if token is not None:
        context.update(welcome, welcome=True)
        if joining_open():
            context["create_url"] = reverse("account-join") + "?" + urlencode({"application": handle})
    response = render(request, "core/application_entry.html", context)
    # This page holds no form, so it needs no Origin. Its address holds the shared link, which no other site may see.
    response["Referrer-Policy"] = "no-referrer"
    return response


def _pending(request, key):
    values = request.GET.getlist(key)
    if len(values) != 1 or not re.fullmatch("[0-9a-f]{32}", values[0]):
        return None
    handle = values[0]
    if handle in request.session.get(_RETURNS, {}):
        return handle
    return None


def current_invitation(request, handle):
    token = request.session.get(_RETURNS, {}).get(handle)
    return reads.OrganismApplicationReader(authority=None, clock=None).public_application(token) is not None


def has_return(request):
    return _pending(request, "application") is not None


def setup_for_application(request, handle):
    """Use the existing local continuation only after the recovery codes are saved."""
    from core.accounts.second_step.setup import WAY_BACK

    request.session[WAY_BACK] = reverse("f0-organisation") + "?" + urlencode({"resume_application": handle})
    return redirect("second-step-setup")


def login_destination(request):
    if "application" in request.GET:
        handle = _pending(request, "application")
        if handle:
            return redirect(reverse("f0-organisation") + "?" + urlencode({"resume_application": handle}))
        _LOG.warning("Application return refused. Missing or mismatched sign-in reference.")
        return redirect(reverse("f0-organisation") + "?resume_application=")
    return redirect(_page_asked_for(request) or "shell")


def _opens_by_address(view):
    # False for a view that Django's require_POST guards: following its address would answer "method not allowed".
    while view is not None:
        inner = getattr(view, "__code__", None)
        if inner and "request_method_list" in inner.co_freevars:
            if "GET" not in view.__closure__[inner.co_freevars.index("request_method_list")].cell_contents:
                return False
        view = getattr(view, "__wrapped__", None)
    return True


def _page_asked_for(request):
    """The page a person asked for before they were sent to sign in, carried as ?next= through both steps of sign-in.

    Only a page of this site: an address with another host or scheme, one that is no page here, one that only takes a
    press, and the sign-in and sign-out pages themselves are dropped, and the person lands on Home."""
    asked = request.GET.get("next", "")
    if not asked:
        return None
    path = urlsplit(asked).path if asked.startswith("/") else ""
    try:
        inside = url_has_allowed_host_and_scheme(asked, allowed_hosts=None)
        page = resolve(path)
        inside = inside and page.url_name not in ("login", "logout") and _opens_by_address(page.func)
    except Resolver404:
        inside = False
    if not path or not inside:
        _LOG.warning("The page asked for before sign-in was dropped. It is no page of this site.")
        return None
    return asked


def _verified(token):
    owner = reads._decode_shared_link(token)
    return owner is not None and token.startswith(str(owner) + ":")


def resume(request):
    if not request.user.is_authenticated:
        _LOG.warning("Application return refused. Sign-in no longer current.")
        return access_card(request)
    status = access_status(request)
    if status != 200:
        return access_card(request, status)
    handle = _pending(request, "resume_application")
    token = request.session.get(_RETURNS, {}).get(handle)
    if not handle:
        _LOG.warning("Application return refused. Missing or mismatched session reference.")
        return render(request, "core/application_entry.html", {"reopen": True}, status=404)
    return _target(request, token, returning=True)


def _restart():
    _LOG.warning("Directory restarted. Invalid, displaced or exhausted continuation.")
    return redirect("organisation_directory")


def _duplicate_hint(reader, person, page, boundary):
    # Compare only with other public selections. Retain at most ten displayed names.
    signer = reads._apply_signer("selection", person)

    def organisation(item):
        return item.home or reads._decode_organisation(signer, item.selection)

    shown = {item.name: item for item in page.items}
    duplicate = len(shown) != len(page.items)
    if boundary is None:
        cursor = page.next_page
        if duplicate or not cursor:
            return duplicate
    else:
        cursor = None
    found = boundary is None
    while True:
        other = reader.read_application_directory(person, after=cursor, limit=20)
        for item in other.items:
            if not found:
                key = organisation(item)
                if key is None or key > boundary:
                    return None
                found = key == boundary
            if item.name in shown and organisation(item) != organisation(shown[item.name]):
                duplicate = True
            if found and duplicate:
                return True
        cursor = other.next_page
        if not cursor:
            return duplicate if found else None


def _directory(request):
    person = request.intevia_identity
    reader = reads.OrganismApplicationReader(authority=None, clock=None)
    values = request.GET.getlist("after")
    after = values[0] if values else None
    boundary = None
    if values:
        boundary = reads._decode_organisation(reads._apply_signer("page", person), after)
        if len(values) != 1 or boundary is None:
            return _restart()
    first = reverse("organisation_directory")
    context = {"ancestors": [("Organisation", reverse("f0-organisation"))], "first": first}
    try:
        page = reader.read_application_directory(person, after=after, limit=10)
        if after and not page.items:
            return _restart()
        duplicate = _duplicate_hint(reader, person, page, boundary)
        if duplicate is None:
            return _restart()
    except reads.S015ApplicationRefused:
        _LOG.warning("Directory refused. Current registration or account could not be confirmed.")
        return access_card(request)
    except (DatabaseError, InterfaceError) as exc:
        _LOG.warning("Directory refused. List read failed. %s", type(exc).__name__)
        return render(request, "core/application_directory.html", {**context, "failed": True}, status=503)
    context.update(entries=page.items, duplicate=duplicate, continued=after is not None,
                   more=first + "?" + urlencode({"after": page.next_page}) if page.next_page else None)
    return render(request, "core/application_directory.html", context)


def _unavailable(request, cause):
    _LOG.warning("Application target refused. %s", cause)
    return render(request, "core/application_target.html", {"unavailable": True}, status=404)


def _target(request, token, *, returning=False):
    if returning and not _verified(token):
        return _unavailable(request, "Unverified shared return.")
    reader = reads.OrganismApplicationReader(authority=None, clock=None)
    try:
        target = reader.read_apply_target(token, request.intevia_identity)
    except reads.S015ApplicationRefused:
        _LOG.warning("Application target refused. Account or registration no longer current.")
        return access_card(request)
    except (DatabaseError, InterfaceError) as exc:
        return _unavailable(request, "Read failed. " + type(exc).__name__)
    if target is None or target.state not in {"READY", "APPLIED", "MEMBER"}:
        return _unavailable(request, "No currently eligible target for this link.")
    if target.state == "READY":
        if returning:
            return render(request, "core/application_entry.html", {
                "continue_url": reverse("organisation_apply", kwargs={"token": token}),
            })
        from core.application_reason import question

        request._draft_application = target
        shared = reads._decode_shared_link_serial(token)
        return question(request, target, link_serial=shared[1] if shared else None)
    return render(request, "core/application_target.html", {
        "heading": "Apply to join " + target.name, "name": target.name, "state": target.state,
        "ancestors": [("Organisation", reverse("f0-organisation")),
                      ("Find an organisation", reverse("organisation_directory"))],
    })


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def apply(request, *, token):
    if request.method == "POST" and not request.user.is_authenticated:
        _LOG.warning("Apply refused. Sign-in has expired.")
        return access_card(request)
    return _destination(request, token)


@personal_response
@require_safe
def destination(request):
    return _destination(request, None)


def _destination(request, token):
    if not request.user.is_authenticated:
        return _sign_in(request, token)
    status = access_status(request)
    if status != 200:
        return access_card(request, status)
    if token is not None:
        return _target(request, token)
    if request.resolver_match.url_name == "organisation_directory":
        return _directory(request)
    from core.application_personal import listing

    return listing(request)
