"""The second half of sign-in. No signed-in session exists until both halves pass.

The password page hands over here once the password is right. Until a code or a
recovery code passes, the browser holds an anonymous session that names the
person and the service's single-use handle, and nothing else.
"""
from functools import wraps
from uuid import UUID

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.db import DatabaseError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from core.accounts.common import limited, refused
from core.models import Identity, SecondStep
from core.session import SESSION_SECOND_STEP_KEY, bind_identity_session
from . import notices, service

PENDING = "second_step_sign_in"
# One refusal carried to the next page, where it is shown as a refusal and forgotten.
PROBLEM = "second_step_problem"
PAUSED = ("Two-factor authentication is paused for this account after too many wrong codes. "
          "Try again later, or choose a new password by email to sign in sooner.")
SLOW_DOWN = "Please try again in 15 minutes."
AGAIN = "Sign in again with your password."
WORDS = {
    "wrong_code": "That code did not match. Enter the newest code from your app.",
    "code_already_used": "That code has already been used. Wait for the next one.",
    "invalid_recovery": "That recovery code did not match. Each code works once.",
    "authenticator_unavailable": "INTEVIA cannot check app codes just now. Use a recovery code.",
}
CLOCK_HINT = "Check that your phone sets its time automatically."


def _address(name, request):
    query = request.GET.urlencode()
    return reverse(name) + ("?" + query if query else "")


def is_on(identity):
    return SecondStep.objects.filter(identity=identity, sealed__isnull=False).exists()


@sensitive_variables()
def after_password(request, identity, password):
    """Call only after the password page has accepted the password.

    None: two-factor authentication is off, so sign-in carries on as before.
    A string: refuse, with these words. Anything else: the response that sends
    the person to the code page. No signed-in session is made here.
    """
    if not is_on(identity):
        return None
    # The service checks the password again. Keep that check behind the account pages' limiter.
    if limited(request, "second_step_sign_in", account=str(identity.identity_id)):
        return SLOW_DOWN
    result = service.start_sign_in(identity, password)
    if result.reason == "locked":
        return PAUSED
    if not result:
        # Turned off or changed a moment ago. The password page says what it says for a wrong password.
        return ""
    request.session.cycle_key()
    request.session[PENDING] = {"identity": str(identity.identity_id), "handle": str(result.handle)}
    return redirect(_address("second-step-code", request))


def must_set_up(identity):
    """True for a serving Organisation Coordinator who has it off, while the account pages are open."""
    from core.accounts.common import pages_open
    from src.intevia.services.clock import database_now

    return pages_open() and not is_on(identity) and service.required(identity, database_now())


def _pending(request):
    held = request.session.get(PENDING)
    try:
        person = Identity.objects.select_related("credential").get(identity_id=UUID(held["identity"]))
        return person, UUID(held["handle"])
    except (TypeError, KeyError, ValueError, Identity.DoesNotExist):
        return None, None


def _restart(request, words):
    request.session.pop(PENDING, None)
    request.session[PROBLEM] = words
    return redirect(_address("login", request))


def _complete(request, person, result, recovery):
    from core import application_entry

    request.session.pop(PENDING, None)
    login(request, person.credential, backend=settings.AUTHENTICATION_BACKENDS[0])
    bind_identity_session(request, person)
    from core.event_hours import remember_browser
    remember_browser(request, person)
    request.session[SESSION_SECOND_STEP_KEY] = str(result.session_tag)
    if recovery:
        left = result.remaining
        count = "No codes are left." if not left else "1 code is left." if left == 1 else f"{left} codes are left."
        messages.warning(request, "You signed in with a recovery code. " + count)
    if person.access_state == Identity.AccessState.RESTRICTED:
        return redirect(reverse("restricted"))
    return application_entry.login_destination(request)


class CodeForm(forms.Form):
    code = forms.CharField(label="6-digit code", max_length=12, widget=forms.TextInput(attrs={
        "autocomplete": "one-time-code", "inputmode": "numeric", "autofocus": True}))


class RecoveryForm(forms.Form):
    code = forms.CharField(label="Recovery code", max_length=40, widget=forms.TextInput(attrs={
        "autocomplete": "off", "autocapitalize": "characters", "spellcheck": "false", "autofocus": True}))


def _guard(view):
    @sensitive_post_parameters()
    @never_cache
    @require_http_methods(["GET", "POST"])
    @csrf_protect
    @wraps(view)
    def guarded(request):
        try:
            response = view(request)
        except DatabaseError as error:
            refused("second_step_page_" + type(error).__name__)
            response = HttpResponse("We could not check the code. Please try signing in again.", status=503)
        response["X-Robots-Tag"] = "noindex"
        return response

    return guarded


def _links(request):
    return {"code_url": _address("second-step-code", request),
            "recovery_url": _address("second-step-recovery", request),
            "no_code_url": _address("second-step-no-code", request),
            "sign_in_url": _address("login", request)}


@sensitive_variables()
def _step(request, *, recovery):
    if request.user.is_authenticated:
        return redirect("shell")
    person, handle = _pending(request)
    if person is None:
        # A stranger with no accepted password learns nothing here.
        return redirect(_address("login", request))
    form = (RecoveryForm if recovery else CodeForm)(request.POST or None, label_suffix="")
    problem = hint = None
    if request.method == "POST":
        if form.is_valid():
            submitted = "".join(form.cleaned_data["code"].split())
            if recovery:
                submitted = submitted.replace("-", "")
            result = (service.use_recovery_code if recovery else service.check)(
                person, handle, submitted, notice=notices.paused)
            if result:
                return _complete(request, person, result, recovery)
            if result.reason in ("lock_started", "locked"):
                return _restart(request, PAUSED)
            if result.reason not in WORDS:
                return _restart(request, AGAIN)
            problem = WORDS[result.reason]
            hint = CLOCK_HINT if result.reason == "wrong_code" else None
        else:
            refused("second_step_code_missing")
            problem = "Enter your recovery code." if recovery else "Enter the 6-digit code."
    if problem:
        # A refused code is never sent back in the page: the field is rebuilt empty, with its focus.
        form = (RecoveryForm if recovery else CodeForm)(label_suffix="")
    template = "core/accounts/second_step/recovery.html" if recovery else "core/accounts/second_step/code.html"
    return render(request, template, dict(_links(request), form=form, problem=problem, hint=hint),
                  status=400 if problem else 200)


@_guard
def code(request):
    return _step(request, recovery=False)


@_guard
def recovery(request):
    return _step(request, recovery=True)


@_guard
def no_code(request):
    if request.user.is_authenticated:
        return redirect("shell")
    if request.method != "GET" or _pending(request)[0] is None:
        return redirect(_address("login", request))
    return render(request, "core/accounts/second_step/no_code.html", _links(request))
