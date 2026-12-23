"""Turn two-factor authentication on: three pages under You.

1. The current password. 2. Scan, then the first code. 3. Save ten recovery codes.
It is on only at Finish; leaving earlier changes nothing.
"""
import base64
import re
from urllib.parse import quote
from uuid import UUID

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.debug import sensitive_variables

from core.accounts.address import is_address_confirmed
from core.accounts.common import account_page, limited, refused
from core.session import SESSION_SECOND_STEP_KEY, SESSION_SECOND_STEP_REQUIRED_KEY
from email_foundation.contracts import MailRefused
from src.intevia.services import library_how_pages
from . import notices, service, sign_in

SETUP = "second_step_setup"
# Where set-up began, when a page inside INTEVIA sent the person here with ?next= (Birthing does).
WAY_BACK = "second_step_way_back"
FOLDER = "core/accounts/second_step/"
EXPIRED = "Set-up ran out of time. Nothing has changed. Start again."
TOO_MANY = "Too many wrong codes. Nothing has changed. Start again."
FAILED = "INTEVIA could not set this up just now. Nothing has changed. Please try again later."
NO_NOTICE = ("INTEVIA could not send the notice to your email address, so two-factor authentication "
             "was not turned on. Nothing has changed.")
START_WORDS = {
    "holder_or_password": "Check your current password.",
    "confirmed_address_required": "Confirm your email address first.",
    "locked": sign_in.PAUSED,
}
SCAN_WORDS = {"password_required": TOO_MANY, "lock_started": sign_in.PAUSED, "locked": sign_in.PAUSED}
TICK = "Tick I have saved these codes to finish."
STALE = "This page is out of date. Nothing has changed. Start again."
DONE = "Two-factor authentication is on. From now on, sign-in asks for a code from your app."


class Password(forms.Form):
    password = forms.CharField(label="Current password", max_length=1024, strip=False,
                               widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))


class Code(forms.Form):
    code = forms.CharField(label="6-digit code from your app", max_length=12, widget=forms.TextInput(attrs={
        "autocomplete": "one-time-code", "inputmode": "numeric"}))


def grouped(value):
    """Four at a time, to read and to type. Sign-in accepts a code with or without the spaces."""
    return " ".join(re.findall(".{1,4}", value))


def removed_by_reset(person):
    """When an operator's reset last removed it, if nothing has happened to it since."""
    from core.models import SecondStepTransition

    last = SecondStepTransition.objects.filter(
        identity=person, action__in=SecondStepTransition.Event.values).order_by("occurred_at", "pk").last()
    return last.occurred_at if last and last.action == SecondStepTransition.Event.RESET else None


def help_url():
    return reverse("library_document", args=[library_how_pages.TWO_FACTOR])


def _handle(request):
    try:
        return UUID(request.session.get(SETUP))
    except (TypeError, ValueError):
        return None


def _back(request, words):
    request.session.pop(SETUP, None)
    request.session[sign_in.PROBLEM] = words
    return redirect("second-step-setup")


def _inside(address):
    # A path inside INTEVIA, and nothing else: no other site, no scheme, no host.
    return (isinstance(address, str) and 0 < len(address) <= 512 and address.startswith("/")
            and url_has_allowed_host_and_scheme(address, allowed_hosts=None))


def _remember_way_back(request):
    # Keep ?next= for the finish when it is inside INTEVIA. Anything else is dropped, with its cause.
    if "next" not in request.GET:
        return
    address = request.GET["next"]
    if _inside(address):
        request.session[WAY_BACK] = address
    else:
        request.session.pop(WAY_BACK, None)
        refused("second_step_way_back_outside_intevia")


def _key_and_address(person, secret):
    key = base64.b32encode(secret).decode("ascii").rstrip("=")
    label = quote("INTEVIA:" + person.credential.get_username(), safe="")
    return key, f"otpauth://totp/{label}?secret={key}&issuer=INTEVIA&algorithm=SHA1&digits=6&period=30"


def _square(address):
    import segno

    # Black on white in both colour modes, so every phone camera reads it. The border is the four
    # modules of quiet white the QR standard asks for. No fixed size: the stylesheet's rule for
    # .second-step-square sizes it, so it stays square and fits a narrow screen.
    return mark_safe(segno.make(address, error="m", micro=False).svg_inline(
        scale=5, border=4, dark="#000000", light="#ffffff", omitsize=True))


def _context(request, **values):
    return dict(values, help_url=help_url(), required=bool(request.session.get(SESSION_SECOND_STEP_REQUIRED_KEY)))


@account_page
@login_required(login_url="login")
@sensitive_variables()
def start(request):
    person = request.intevia_identity
    _remember_way_back(request)
    on, confirmed = sign_in.is_on(person), is_address_confirmed(person)
    form = Password(request.POST or None, label_suffix="")
    problem, status = None, 200
    if request.method == "POST" and not on and confirmed:
        # The service checks the password. Keep that check behind the account pages' limiter.
        if limited(request, "second_step_setup", account=str(person.identity_id)):
            problem, status = sign_in.SLOW_DOWN, 429
        elif form.is_valid():
            result = service.begin(person, form.cleaned_data["password"])
            if result:
                request.session[SETUP] = str(result.handle)
                return redirect("second-step-scan")
            problem, status = START_WORDS.get(result.reason, FAILED), 400
        else:
            refused("second_step_setup_password_missing")
            problem, status = "Enter your current password.", 400
    problem = problem or request.session.pop(sign_in.PROBLEM, None)
    return render(request, FOLDER + "setup.html", _context(
        request, form=form, on=on, confirmed=confirmed, problem=problem,
        removed=None if on else removed_by_reset(person)), status=status)


@account_page
@login_required(login_url="login")
@sensitive_variables()
def scan(request):
    person, handle = request.intevia_identity, _handle(request)
    if handle is None:
        return redirect("second-step-setup")
    form = Code(request.POST or None, label_suffix="")
    problem = hint = None
    if request.method == "POST":
        if form.is_valid():
            result = service.confirm(person, handle, "".join(form.cleaned_data["code"].split()),
                                     notice=notices.paused)
            if result:
                return _codes(request, person, result.recovery_codes)
            if result.reason != "wrong_code":
                return _back(request, SCAN_WORDS.get(result.reason, EXPIRED))
            problem, hint = sign_in.WORDS["wrong_code"], sign_in.CLOCK_HINT
        else:
            refused("second_step_setup_code_missing")
            problem = "Enter the 6-digit code."
    if problem:
        # A refused code is never sent back in the page: the field is rebuilt empty.
        form = Code(label_suffix="")
    shown = service.pending_secret(person, handle)
    if not shown:
        return _back(request, EXPIRED)
    key, address = _key_and_address(person, shown.secret)
    return render(request, FOLDER + "scan.html", _context(
        request, form=form, problem=problem, hint=hint, square=_square(address),
        key=grouped(key), issue=str(handle)), status=400 if problem else 200)


def _stale(request, person, *, other=False):
    # A page from an earlier start, or a second Finish. One who has it on is told so, with no talk of time.
    if sign_in.is_on(person):
        request.session.pop(SETUP, None)
        return redirect("second-step-setup")
    if other:
        # The reply came from an older page. The set-up this session holds is a different, live one: keep it.
        request.session[sign_in.PROBLEM] = STALE
        return redirect("second-step-setup")
    return _back(request, STALE)


@account_page
@login_required(login_url="login")
def cancel(request):
    if request.method == "POST":
        # Cancel ends the set-up shown on its own page, and no other.
        try:
            issue = UUID(request.POST.get("issue", ""))
        except (TypeError, ValueError):
            issue = None
        if issue is None or issue != _handle(request):
            refused("second_step_setup_cancel_from_an_older_page")
            return redirect("second-step-setup")
        service.cancel(request.intevia_identity, issue)
        request.session.pop(SETUP, None)
    return redirect("second-step-setup")


def _codes(request, person, codes, problem=None):
    # The page carries the change it belongs to, so a page left open from an earlier start is refused.
    issue = request.session.get(SETUP)
    text = "INTEVIA recovery codes for " + person.credential.get_username() + "\n" \
           "Each code works once, in place of your authenticator app.\n\n" + "\n".join(map(grouped, codes)) + "\n"
    return render(request, FOLDER + "codes.html", _context(
        request, codes=[(code, grouped(code)) for code in codes], problem=problem, issue=issue,
        download="data:text/plain;charset=utf-8," + quote(text)),
        status=400 if problem else 200)


@account_page
@login_required(login_url="login")
@sensitive_variables()
def finish(request):
    person, handle = request.intevia_identity, _handle(request)
    if request.method != "POST" or handle is None:
        # Nothing is pending here. A person who has just finished is told that it is on.
        return redirect("second-step-setup")
    shown = request.POST.getlist("shown")
    if request.POST.get("issue") != str(handle):
        refused("second_step_setup_codes_page_stale")
        return _stale(request, person, other=True)
    if request.POST.get("saved") != "yes":
        refused("second_step_setup_codes_not_ticked")
        # The codes cannot be read back from INTEVIA. Show again only this change's own ten.
        if not service.shown_codes_are_current(person, handle, shown):
            refused("second_step_setup_codes_not_these")
            return _stale(request, person)
        return _codes(request, person, shown, TICK)
    try:
        result = service.finish(person, handle, saved=True, shown=shown, notice=notices.turned_on)
    except (MailRefused, ImproperlyConfigured, ValidationError) as error:
        refused("second_step_notice_" + type(error).__name__)
        return _back(request, NO_NOTICE)
    if not result:
        if result.reason in ("change_expired", "codes_not_these"):
            return _stale(request, person)
        return _back(request, SCAN_WORDS.get(result.reason, EXPIRED))
    request.session.pop(SETUP, None)
    request.session.pop(SESSION_SECOND_STEP_REQUIRED_KEY, None)
    request.session[SESSION_SECOND_STEP_KEY] = str(result.session_tag)
    messages.success(request, DONE)
    way_back = request.session.pop(WAY_BACK, None)
    return redirect(way_back if _inside(way_back) else "f0-you")
