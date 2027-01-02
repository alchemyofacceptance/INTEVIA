"""Bind Circle applications to a signed-in reader and return each submission to a fresh read."""

from uuid import UUID, uuid4

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, InterfaceError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_post_parameters

from core import models
from core.cache import personal_response
from core.coordinator_waiting import JOIN, claims
from core.ui_views import is_prefetch
from src.intevia.services import circle_applications, committee_refresh
from src.intevia.services import member_navigation as navigation
from src.intevia.services.circle_commands import (
    JOIN_MAXIMUM,
    JOIN_MINIMUM,
    join_reason_length,
    join_reason_text,
)
from src.intevia.services.circle_participation import CircleAccessRefused
from src.intevia.services.clock import database_now

_SALT = "core.circle-application.v1"
_RETURNS = "circle_application_returns"
_HELP = "If you need help, contact a Circle Coordinator."
_PARTS = {
    "joined": ("We could not send your request.", "You’re already in this Circle.",
               "No request was sent.", "Return to the Circle to check what you can do now."),
    "waiting": ("We could not send your request.", "You’ve already asked to join this Circle.",
                "Your first request is still waiting.", "Return to the Circle to check your request."),
    "closed": ("We could not use this form.", "This Circle is not active.",
               "This attempt made no change.", "Return to the organisation to check its Circles."),
    "ineligible": ("We could not send your request.", "Your membership no longer allows you to ask to join here.",
                   "No request was sent.", "Return to the Circle to check what you can do now."),
    "off": ("We could not send your request.", "This Circle takes no requests to join now.",
            "Nothing was sent. Your words are kept below.", "You can copy them and ask again when requests are on."),
    "withdraw_late": ("We could not withdraw your request.", "It is no longer waiting for a decision.",
                      "This attempt made no change.", "Return to the Circle to check your request."),
    "lost": ("You can no longer answer this request.", "Only a current Circle Coordinator can answer it.",
             "This attempt made no change.", "Return to Organisation to check what you can do now."),
    "answered": ("We could not record your answer.", "This request is no longer waiting for a decision.",
                 "Your answer made no change.", "Open Requests to join to check the latest position."),
    "cannot_admit": ("We could not accept this request.", "The person cannot join on this request now.",
                     "Your answer made no change.", "Open Requests to join to check the latest position."),
    "invalid": ("We could not use this form.", "We could not confirm its details.",
                "This attempt made no change.", "Open the Circle and check your request before trying again."),
    "csrf": ("The form could not be submitted.", "The form’s security check did not pass.",
             "This request changed nothing.", "Open the Circle and check your request before trying again."),
    "preview": ("We could not use this form.", "A preview cannot submit a request or an answer.",
                "This attempt made no change.", "Open the Circle and use its form."),
    "unavailable": ("We could not open this page.", "The service could not check access.",
                    "Opening this page changed nothing.", "Return to your organisations and try again later."),
    "read": ("We could not show the requests.", "The request records are unavailable.",
             "Opening this page changed nothing.", "Return to the Circle and try again later."),
    "busy": (committee_refresh.TITLE, committee_refresh.REASON, committee_refresh.EFFECT, committee_refresh.NEXT),
    "unknown": ("Your change could not be confirmed.", "The service could not confirm the outcome.",
                "Your change may already be recorded.", "Check the Circle before doing anything else."),
    "method": ("This request could not be used.", "This address accepts a different kind of request.",
               "This request saved nothing.", "Open the Circle and use its form."),
}


_GUIDANCE = (
    "After a decision, only you and this Circle’s Coordinators, including future Coordinators, can read your reason. "
    "If you withdraw, your reason stays in the record but no one is shown it. "
    "On a phone, you can tap the microphone on your keyboard and speak your reason."
)


class AskForm(forms.Form):
    message = forms.CharField(
        label="Why do you want to join this Circle?", strip=False,
        widget=forms.Textarea(attrs={"rows": 3, "data-join-reason": "true"}),
        help_text="You and this Circle’s Coordinators can read your reason, including future Coordinators. "
                  "Use 180 to 999 characters.",
    )

    def clean_message(self):
        message = join_reason_text(self.cleaned_data["message"])
        if not JOIN_MINIMUM <= join_reason_length(message) <= JOIN_MAXIMUM:
            raise forms.ValidationError("Use 180 to 999 characters.")
        return message


def _correction(message, isolated):
    length = join_reason_length(message)
    short = length < JOIN_MINIMUM
    difference = JOIN_MINIMUM - length if short else length - JOIN_MAXIMUM
    unit = "character" if difference == 1 else "characters"
    change = (
        f"Your reason needs at least {JOIN_MINIMUM} characters. Add {difference} more {unit}."
        if short else f"Your reason can have at most {JOIN_MAXIMUM} characters. Remove {difference} {unit}."
    )
    return (
        "We could not send your request.", change, "No request was sent.",
        "Tell us why you chose this Circle and what you would bring." if short else
        "Keep the parts about why you chose this Circle and what you would bring.",
        _help_line(isolated),
    )


def _binding(request, org, circle):
    person = request.intevia_identity
    scope = (request.session.session_key, request.user.pk, person.pk, person.access_epoch, org, circle)
    return salted_hmac(_SALT, ":".join(map(str, scope))).hexdigest()


def _help_line(isolated):
    """Give back the last sentence of a refusal: ask INTEVIA Support where ``isolated`` is true, else contact a
    Circle Coordinator."""
    help_line = _HELP
    if isolated:
        # C1-759, direction 168: the email address has given way to the form. The page makes these words the link.
        help_line = "If you need help, ask INTEVIA Support."
    return help_line


def _notice(code, isolated=False):
    return (*_PARTS[code], _help_line(isolated))


def failure(request, code, status):
    return render(request, "core/circle_join_failure.html", {"parts": _notice(code, True)}, status=status)


def receipt(request, org, circle):
    if "join_result" not in request.GET:
        return None
    key = request.GET["join_result"]
    saved = request.session.get(_RETURNS, {}).get(key)
    if not saved or saved["scope"] != _binding(request, org, circle) or saved["code"] == "private":
        raise navigation.NavigationUnavailable()
    return saved


def present(request, org, circle, panel, saved):
    code = saved["code"] if saved else None
    if not panel:
        if saved:
            raise navigation.NavigationUnavailable()
        return {}
    if code == "reason" and not panel.get("can_ask"):
        code = "invalid"
    if panel.get("blocked"):
        if code in _PARTS:
            return {"parts": _notice(code), "retained": saved.get("message"), "receipt": code}
        return {}
    if panel.get("failed"):
        return {"parts": _notice(code if code in _PARTS else "read", not panel["has_other"]),
                "retained": saved.get("message") if saved else None}
    bound = _binding(request, org, circle)

    def token(action, anchor, office=None):
        return signing.dumps([bound, action, str(anchor), panel["period"], str(office)], salt=_SALT)

    context = {"applications": panel, "receipt": code}
    if code in _PARTS:
        context["parts"] = _notice(code, not panel["has_other"])
        context["retained"] = saved.get("message")
        # Only a correctable reason may reopen the field. Other refusals and uncertain outcomes are read-only.
        context["applications"] = None
        return context
    if panel["can_ask"]:
        draft = saved.get("message") if code == "reason" else None
        panel["form"] = AskForm(initial={"message": draft})
        panel["guidance"] = _GUIDANCE
        if code == "reason":
            panel["correction"] = _correction(draft, not panel["has_other"])
            panel["form"].fields["message"].widget.attrs["aria-invalid"] = "true"
        panel["ask"] = token("ASK", uuid4())
    for row in panel["pending"]:
        row["withdraw"] = token("WITHDRAWN", row["request_uuid"])
    if panel["office"] and panel["active"]:
        with transaction.atomic():
            scope = models.Circle.objects.get(circle_uuid=circle)
            held = claims(JOIN, [row["request_uuid"] for row in panel["waiting"]], person=request.intevia_identity.pk,
                          org=org, circle=scope.pk, circle_uuid=circle, at=database_now())
        for row in panel["waiting"]:
            row["claim"] = held[row["request_uuid"]]
            row["accept"] = token("ACCEPT", row["request_uuid"], panel["office"])
            row["decline"] = token("DECLINE", row["request_uuid"], panel["office"])
    return context


def _return(request, org, circle, code, message=None):
    url = reverse("circle_page", args=[org, circle])
    if code not in ("sent", "replay"):
        key = uuid4().hex
        saved = request.session.get(_RETURNS, {})
        saved[key] = {"scope": _binding(request, org, circle), "code": code, "message": message}
        request.session[_RETURNS] = dict(list(saved.items())[-4:])
        url += "?join_result=" + key
    response = redirect(url)
    response.status_code = 303
    response._draft_saved = code == "sent"
    return response


@transaction.non_atomic_requests
@personal_response
@login_required(login_url="login")
@sensitive_post_parameters("message", "command")
def submit(request, org, circle):
    if request.method != "POST":
        response = failure(request, "method", 405)
        response["Allow"] = "POST"
        return response
    data = request.POST
    try:
        if len(data.getlist("command")) != 1:
            raise ValueError
        scope, action, anchor, period, office = signing.loads(data["command"], salt=_SALT)
        if scope != _binding(request, org, circle):
            raise ValueError
        anchor = UUID(anchor)
    except (signing.BadSignature, ValueError, TypeError, AttributeError):
        return _return(request, org, circle, "private")
    allowed = {"command", "csrfmiddlewaretoken"}
    if action == "ASK":
        allowed.add("message")
    if set(data) - allowed or len(data.getlist("message")) > 1 or request.FILES:
        return _return(request, org, circle, "invalid")
    message = data.get("message") or None
    if message and "\x00" in message:
        return _return(request, org, circle, "invalid", message)
    if is_prefetch(request):
        return _return(request, org, circle, "preview", message)
    # Keep a refused draft intact. Only a valid reason enters the replay and write path.
    form = AskForm(data) if action == "ASK" else None
    reason_valid = form is None or form.is_valid()
    try:
        code = circle_applications.submit(
            credential=request.user, org=org, circle=circle, action=action, anchor=anchor,
            period=period, office=office,
            message=form.cleaned_data["message"] if form is not None and reason_valid else message,
            reason_valid=reason_valid,
        )
    except navigation.NavigationUnavailable:
        return _return(request, org, circle, "private")
    except CircleAccessRefused as error:
        code = "busy" if str(error) == committee_refresh.BUSY else "invalid"
    except (DatabaseError, InterfaceError):
        code = "unknown"
    return _return(request, org, circle, code, message if code in _PARTS or code == "reason" else None)
