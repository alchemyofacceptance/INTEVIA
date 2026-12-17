"""Open an ordinary Circle through the governed command and a private, signed form."""

from unicodedata import normalize
from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, InterfaceError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac

from core import models
from core.cache import personal_response
from core.ui_views import is_prefetch
from src.intevia.services import circle_commands as circles
from src.intevia.services import circle_short_labels, committee_refresh
from src.intevia.services import member_navigation as navigation
from src.intevia.services.circle_birth_messages import BirthRefused

_SALT = "core.circle-birth.v1"
_RETURNS = "circle_birth_returns"
_UNKNOWN = (
    "Your change could not be confirmed.",
    "The service could not confirm the outcome. The cause is unknown.",
    "The Circle may already have been created.",
    "Check the organisation’s Circles before doing anything else.",
)


class CircleBirthForm(forms.Form):
    name = forms.CharField(label="Circle name", strip=False)
    short_label = forms.CharField(
        label="Short label", strip=False,
        help_text="Use 1 to 14 characters with no spaces.",
    )
    purpose = forms.CharField(
        label="Purpose", strip=False, widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Say why this Circle exists. Members read this first, and it appears wherever the Circle does.",
    )


def _binding(request, org):
    bound = [request.session.session_key, request.user.pk, request.intevia_identity.pk,
             request.intevia_identity.access_epoch, org]
    return salted_hmac(_SALT, ":".join(map(str, bound))).hexdigest()


def _private(request, submitted=False, status=404):
    return render(request, "core/organisation_unavailable.html",
                  {"refused_submission": submitted}, status=status)


def csrf_refusal(request):
    return _closed(request, (
        "The form could not be submitted.", "The form’s security check did not pass.",
        "This request changed nothing.", "Open the organisation and start again.",
    ), status=403)


def _with_help(parts):
    if not parts:
        return None
    # BU, interim until C1-759. Only the birth screen replaces the fifth part.
    address = (getattr(settings, "INTEVIA_SUPPORT_ADDRESS", "") or "").strip()
    help_line = (f"If you need help, contact INTEVIA Support at {address}."
                 if address else "If you need help, contact an Organisation Coordinator.")
    return (*parts[:4], help_line)


def _closed(request, parts, status=409):
    return render(request, "core/circle_birth.html", {"parts": _with_help(parts)}, status=status)


def _return(request, org, code, answers=None, command=None, reason=None):
    # Only an opaque locator travels through the URL. Keep tabs separate and
    # bounded. A locator alone never admits a reader or a new submission.
    saved = request.session.get(_RETURNS, {})
    key = uuid4().hex
    saved[key] = {"scope": _binding(request, org), "code": code, "answers": answers,
                  "command": command, "reason": reason}
    request.session[_RETURNS] = dict(list(saved.items())[-4:])
    return _see_other(reverse("circle_birth", args=[org]) + "?result=" + key)


def _see_other(url):
    response = redirect(url)
    response.status_code = 303
    return response


def _submit(request, org):
    if is_prefetch(request):
        return _closed(request, (
            "This request could not be used.", "A preview cannot create a Circle.",
            "This request saved nothing.", "Open the organisation and choose Create Circle.",
        ), status=400)
    data = request.POST
    token = data.get("command", "")
    try:
        if len(data.getlist("command")) != 1:
            return _private(request, True)
        scope, anchor, opening = signing.loads(token, salt=_SALT)
        if scope != _binding(request, org):
            return _private(request, True)
        anchor, opening = UUID(anchor), UUID(opening)
    except (signing.BadSignature, ValueError, TypeError, AttributeError):
        return _private(request, True)
    if any(len(data.getlist(field)) > 1 for field in CircleBirthForm.base_fields):
        return _return(request, org, "R62")
    answers = {field: data.get(field, "") for field in CircleBirthForm.base_fields}
    try:
        circle = circles.form(
            credential=request.user, organism_uuid=org, circle_uuid=anchor,
            request_uuid=opening, kind="GENERIC", short_label=answers["short_label"],
            name=normalize("NFC", answers["name"]).strip(),
            purpose=normalize("NFC", answers["purpose"]).strip(),
        )
    except BirthRefused as error:
        if error.code in {"R59", "R63"}:
            return _return(request, org, error.code)
        return _return(request, org, error.code, answers, token,
                       error.parts[1] if error.code == "R60" else None)
    except circles.CircleAccessRefused as error:
        if str(error) == committee_refresh.BUSY:
            return _return(request, org, "busy", answers)
        return _return(request, org, "R63")
    except (DatabaseError, InterfaceError):
        return _return(request, org, "unknown", answers)
    response = _see_other(reverse("circle_page", args=[org, circle.circle_uuid]))
    response._draft_saved = True
    return response


def _read(request, org):
    saved = {}
    if "result" in request.GET:
        saved = request.session.get(_RETURNS, {}).get(request.GET["result"])
        if not saved or saved["scope"] != _binding(request, org):
            return _private(request)
    code = saved.get("code")
    if code == "R63":
        return _private(request, True)
    answers = dict(saved.get("answers") or {})
    parts = None
    with transaction.atomic():
        actor, owner, at, state = navigation._admitted_scope(request.user, org)
        if state != "ACTIVE":
            raise navigation.NavigationUnavailable()
        if code == "R59":
            return _closed(request, BirthRefused("R59").parts, status=403)
        if not navigation.may_create_circle(actor, owner, at, state):
            if code and code != "unknown":
                return _closed(request, BirthRefused("R59").parts, status=403)
            raise navigation.NavigationUnavailable()
        organisation = navigation._organisation_name(org, owner, at)
        if code in {"R53", "R55"}:
            # Re-resolve under today's admission and lock. No match name or
            # suggestion from the POST is stored or trusted across the redirect.
            try:
                circle_short_labels.clash("default", models.LivingOrganism.objects.get(pk=owner),
                                          at, answers["name"], normalize("NFC", answers["short_label"]))
            except BirthRefused as error:
                if error.code not in {"R53", "R55"}:
                    return _private(request, True)
                parts = error.parts
                answers["short_label"] = error.suggestion
        elif code == "unknown":
            parts = _UNKNOWN
        elif code == "busy":
            parts = (committee_refresh.TITLE, committee_refresh.REASON, committee_refresh.EFFECT,
                     committee_refresh.NEXT)
        elif code:
            parts = BirthRefused(code, allowance_reason=saved.get("reason")).parts

    closed = code in {"unknown", "busy", "R60", "R61", "R62"}
    context = {"organisation": organisation, "library_org": org, "parts": _with_help(parts)}
    if not closed or code in {"R60", "R61"}:
        fields = CircleBirthForm(initial=answers)
        if closed:
            for field in fields.fields.values():
                field.disabled = True
        context["fields"] = fields
    if not closed:
        token = saved.get("command") or signing.dumps(
            [_binding(request, org), str(uuid4()), str(uuid4())], salt=_SALT,
        )
        context["command"] = token
    elif "fields" not in context:
        context["answers"] = answers
    return render(request, "core/circle_birth.html", context)


@transaction.non_atomic_requests
@personal_response
@login_required(login_url="login")
def create(request, org):
    if request.method == "POST":
        return _submit(request, org)
    if request.method not in {"GET", "HEAD"}:
        response = _closed(request, (
            "This request could not be used.", "This address accepts a different kind of request.",
            "This request saved nothing.", "Open the page and use its links or form.",
        ), status=405)
        response["Allow"] = "GET, HEAD, POST"
        return response
    try:
        return _read(request, org)
    except (navigation.NavigationUnavailable, DatabaseError, InterfaceError):
        return _private(request)
