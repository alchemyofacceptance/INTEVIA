"""Bind application forms to the current account, session, path and governed evidence."""

import logging
from uuid import uuid4

from django.core import signing
from django.shortcuts import render
from django.utils.crypto import salted_hmac
from src.intevia.services import organism_application_service as service
from src.intevia.services.clock import database_now

log = logging.getLogger(__name__)
REFUSALS = (service.S015ApplicationError, service.S015AuthorityDenied, service.S015OperationNotYetImplemented)
INVALID = ("We could not use this form. We could not check its details. This request made no change. "
           "Open a fresh form. If this continues, check that you’re signed in with the right account.")


def _salt(request, action, path_info=None):
    person = request.intevia_identity
    session = salted_hmac("application.session", request.session.session_key or "").hexdigest()
    path = request.path_info if path_info is None else path_info
    return f"applications.{action}.{person.identity_id}.{person.access_epoch}.{session}.{path}"


def intent(request, action, *evidence, path_info=None):
    return signing.dumps([uuid4().hex, *map(str, evidence)], salt=_salt(request, action, path_info))


def confirmed(request, action, *evidence, fields=()):
    payload = request.POST
    valid = {"intent", "csrfmiddlewaretoken", *fields}
    if (request.FILES or set(payload) - valid or
            any(len(payload.getlist(k)) != 1 for k in {"intent", *fields})):
        log.warning("Application form refused. Unexpected, repeated or missing fields.")
        return None
    try:
        key, *facts = signing.loads(payload["intent"], salt=_salt(request, action))
    except (signing.BadSignature, ValueError, TypeError):
        log.warning("Application form refused. Invalid binding for %s.", action)
        return None
    if facts != list(map(str, evidence)):
        log.warning("Application form refused. Changed evidence for %s.", action)
        return None
    return key


def command_fields(request, key):
    now = database_now()
    return dict(credential=request.user, request_reference="application:" + key,
                idempotency_key=key, occurred_at=now, effective_at=now)


def gateway():
    return service.OrganismApplicationService(clock=database_now)


def message(request, heading, ancestors, text, label, url, *, kind="refusal", status=409, effect=None,
            lines=None, logged=True):
    if kind == "refusal" and logged:
        log.warning("Application action refused. %s", text)
    return render(request, "core/application_message.html", {
        "heading": heading, "ancestors": ancestors, "message": text, "label": label,
        "url": url, "kind": kind, "effect": effect, "lines": lines,
    }, status=status)


def stamp(value):
    from datetime import timezone

    if value is None:
        return ""
    utc = value.astimezone(timezone.utc)
    return f"{utc.day} {utc:%B %Y, %H:%M} UTC"


def notice_visit(request):
    from core.ui_views import is_prefetch

    return request.method == "GET" and not is_prefetch(request)
