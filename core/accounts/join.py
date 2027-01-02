"""Register and request verification as one act, then establish the new holder."""

from uuid import UUID, uuid4

from django import forms
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_variables

from core import application_entry, reserved_names, guest_account
from core.event_hours import remember_browser
from core.identity import canonical_username_v1
from core.models import Identity
from core.session import bind_identity_session
from core.views import _registration_missing_at_signin
from email_foundation.contracts import MailRefused
from email_foundation.service import request_verification
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import LearnerRegistrationService, RegistrationServiceRefused
from src.intevia.services.organism_application_authority import fixture_terms_permitted

from .common import PENDING_APPLICATION, account_page, entry_wait, refused


class JoinForm(forms.Form):
    name = forms.CharField(label="Your name", max_length=90, help_text="Shown to others.")
    username = forms.CharField(
        label="Username", max_length=150,
        help_text="You sign in with this. Do not use your email address.",
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    email = forms.EmailField(
        label="Email address", max_length=254,
        help_text="We confirm it is yours and use it if you forget your password.",
    )
    password = forms.CharField(
        label="Password", strip=False, max_length=1024,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    accept = forms.BooleanField(error_messages={
        "required": "You need to accept the terms to open an account."
    })

    def clean_username(self):
        name = self.cleaned_data["username"]
        if "@" in canonical_username_v1(name):
            raise ValidationError("Choose a username without an email address.")
        return name


def _terms():
    now = database_now()
    version = LearnerRegistrationService._latest_terms_version(effective_at=now, received_at=now)
    if version and (not version.is_fixture or fixture_terms_permitted("default")):
        return version
    return None


def _show(request, form, version, message="", status=200):
    if not version:
        refused("no_live_terms")
        return render(request, "core/accounts/unavailable.html", status=503)
    # Pin both consent and any Apply return to the page actually served in this session.
    form.label_suffix = ""
    key = str(uuid4())
    pages = request.session.get("account_join_pages", {})
    handle = request.GET.get("application") if application_entry.has_return(request) else None
    pages = dict(list(pages.items())[-7:])
    pages[key] = [str(version.terms_version_uuid), handle, guest_account.selected(request)]
    request.session["account_join_pages"] = pages
    return render(request, "core/accounts/join.html", {
        "form": form, "terms": version, "request_id": key, "problem": message if isinstance(message, str) else "",
        "wait_lines": message if isinstance(message, tuple) else None,
    }, status=status)


@sensitive_variables()
def _register(data, version, key, guest=None):
    with transaction.atomic(durable=True):
        registration = LearnerRegistrationService.register(
            username=data["username"], display_name=data["name"], password=data["password"],
            terms_version_uuid=version.terms_version_uuid, terms_accepted=data["accept"],
            correlation_id=UUID(key), address=data["email"],
        )
        person = registration.identity
        guest_account.attach(person, guest)
        request_verification(
            credential=person.credential, proposed_address=data["email"], request_id=UUID(key), web=True,
        )
    return person


@sensitive_variables()
def _sign_in(request, person, password, handle):
    try:
        user = authenticate(request, username=person.credential.username, password=password)
        if user is not None and user.pk == person.credential_id:
            identity = Identity.objects.get(pk=person.pk)
            if (identity.credential_id == user.pk and identity.access_state == Identity.AccessState.ACTIVE
                    and identity.access_epoch == person.access_epoch
                    and not _registration_missing_at_signin(identity)):
                login(request, user)
                bind_identity_session(request, identity)
                remember_browser(request, identity)
                request.session.pop("account_join_pages", None)
                if handle:
                    request.session[PENDING_APPLICATION] = handle
                return redirect("account-check")
        refused("new_holder_sign_in")
    except (DatabaseError, Identity.DoesNotExist) as error:
        refused(type(error).__name__)
    logout(request)
    return redirect("login")


@account_page(joining=True)
@sensitive_variables()
def join(request):
    if request.user.is_authenticated:
        refused("already_signed_in")
        return redirect("shell")
    version = _terms()
    if request.method == "GET" or not version:
        return _show(request, JoinForm(), version)
    key = request.POST.get("request_id", "")
    prior = request.session.get("account_join_pages", {}).get(key)
    if not prior or prior[0] != str(version.terms_version_uuid):
        refused("join_page_or_terms_changed")
        return _show(request, JoinForm(), version,
                     "Review the current terms and accept them before opening your account.", 409)
    form = JoinForm(request.POST)
    if not form.is_valid():
        refused("join_fields_" + "_".join(form.errors))
        return _show(request, form, version, status=400)
    data = form.cleaned_data
    account = reserved_names.joins_as(canonical_username_v1(data["username"]), data["email"])
    if prior[1] and not application_entry.current_invitation(request, prior[1]):
        return application_entry._unavailable(request, "Apply link no longer available during joining.")
    wait = entry_wait(request, "join", account=account, destination=data["email"])
    if wait:
        response = _show(request, form, version, wait[:2], 429)
        response["Retry-After"] = str(wait[2])
        return response
    try:
        if len(prior) > 2 and prior[2]:
            person = _register(data, version, key, prior[2])
            request.session.pop("guest_joins", None)
        else:
            person = _register(data, version, key)
    except RegistrationServiceRefused as error:
        refused(error.code)
        if error.code.startswith("REG_TERMS"):
            return _show(request, JoinForm(), _terms(), "Review and accept the current terms.", 409)
        if error.code == "REG_PASSWORD_REJECTED":
            form.add_error("password", "Choose a stronger password: " + error.message.split("requirements: ")[-1])
        elif error.code == "REG_USERNAME_UNAVAILABLE":
            form.add_error("username", "That username is taken. Choose another.")
        elif error.code == "REG_NAME_RESERVED":
            form.add_error(None, error.message)
        else:
            form.add_error(None, "Choose a different name or username.")
    except MailRefused:
        refused("join_inbox_request")
        form.add_error(None, "We could not send the confirmation. No account was opened. Please try again.")
    except ValidationError:
        refused("join_invalid_identity")
        form.add_error(None, "Check your name and username and try again.")
    else:
        return _sign_in(request, person, data["password"], prior[1])
    return _show(request, form, version, status=400)
