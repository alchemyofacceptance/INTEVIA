"""Current-password changes and confirmed-inbox recovery are distinct authorities."""

import time
from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import HASH_SESSION_KEY, get_user_model, logout, update_session_auth_hash
from django.contrib.auth.hashers import check_password
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_variables

from core.identity import canonical_username_v1
from core.models import Identity
from core.session import SESSION_ACCESS_EPOCH_KEY
from email_foundation import mail
from email_foundation.contracts import MailRefused
from email_foundation.recovery import eligible_inbox, request_recovery
from src.intevia.services.identity_service import CredentialService, CredentialServiceRefused

from .address import HolderChanged, is_address_confirmed, locked_holder
from .common import account_page, limited, refused
from .second_step import service as second_step


def password_field(label, autocomplete="new-password"):
    return forms.CharField(label=label, max_length=1024, strip=False,
                           widget=forms.PasswordInput(attrs={"autocomplete": autocomplete}))


class NewPassword(forms.Form):
    new_password = password_field("New password")
    repeat = password_field("Type it again")

    def clean(self):
        values = super().clean()
        if "repeat" in values and values.get("new_password") != values["repeat"]:
            self.add_error("repeat", "The two passwords must match.")
        return values


class Change(NewPassword):
    current = password_field("Current password", "current-password")
    field_order = ["current", "new_password", "repeat"]


def _page(request, **context):
    if request.user.is_authenticated:
        context["remind"] = not is_address_confirmed(request.intevia_identity)
    return render(request, "core/accounts/password.html", context, status=context.get("status", 200))


@account_page
@sensitive_variables()
def change(request):
    if not request.user.is_authenticated:
        refused("change_sign_in_required")
        return redirect("login")
    form = Change(request.POST if request.method == "POST" else None, label_suffix="")
    if request.method == "GET":
        return _page(request, form=form)
    if not form.is_valid():
        refused("change_fields")
        return _page(request, form=form, status=400)
    if limited(request, "change", account=str(request.intevia_identity.identity_id)):
        return _page(request, form=form, problem="Please try again in 15 minutes.", status=429)
    try:
        with transaction.atomic(durable=True):
            person = locked_holder(request)
            if not check_password(form.cleaned_data["current"], person.credential.password):
                refused("change_current_password")
                form.add_error("current", "Check your current password.")
                return _page(request, form=form, status=400)
            event = CredentialService.change_password(
                identity_id=person.identity_id, requesting_actor=person,
                session_access_epoch=request.session[SESSION_ACCESS_EPOCH_KEY],
                new_password=form.cleaned_data["new_password"], correlation_id=uuid4(),
            )
            # Freeze this writer's values before releasing the locks. Never adopt a later epoch.
            written = event.identity
            user = written.credential
    except HolderChanged:
        refused("change_holder_changed")
        return redirect("login")
    except CredentialServiceRefused as error:
        refused(error.code)
        form.add_error("new_password", error.message)
        return _page(request, form=form, status=400)
    try:
        update_session_auth_hash(request, user)
        if request.session.get(HASH_SESSION_KEY) != user.get_session_auth_hash():
            raise HolderChanged
        request.session[SESSION_ACCESS_EPOCH_KEY] = written.access_epoch
        request.intevia_identity = written
        request.user = user
    except Exception as error:
        refused("change_session_" + type(error).__name__)
        request.session.flush()
        messages.info(request, "Your password was changed. Sign in again.")
        return redirect("login")
    messages.success(request, "Password changed. You have been signed out everywhere else.")
    return redirect("f0-you")


@sensitive_variables()
def _ask(request):
    account = canonical_username_v1(request.POST.get("username", ""))
    if limited(request, "recover", account=account):
        return
    with transaction.atomic():
        person = Identity.objects.select_for_update().filter(canonical_username=account).first()
        if person is not None:
            person.credential = get_user_model().objects.select_for_update().get(pk=person.credential_id)
            inbox = eligible_inbox(person)
            if inbox is not None:
                if not limited(request, "recover_inbox", destination=inbox.verified_address):
                    request_recovery(person, inbox)
                return
        refused("recovery_unavailable")


@account_page
@sensitive_variables()
def forgotten(request):
    if request.method == "GET":
        return _page(request, ask=True)
    if mail.off():
        # Before any name is read: the same sentence for everyone, and nothing about who has an account.
        return _page(request, ask=True, status=503, problem=(
            "Email is switched off at the moment, so no link was sent. Please try again later."))
    # Only elapsed response padding uses a monotonic stopwatch. Proof dates use the database.
    started = time.monotonic()
    try:
        _ask(request)
    except (ValidationError, MailRefused, DatabaseError, ImproperlyConfigured) as error:
        refused("recovery_request_" + type(error).__name__)
    time.sleep(max(0, 0.25 - (time.monotonic() - started)))
    return _page(request, success=(
        "If that username has a confirmed email address, we are sending a link to it. "
        "It works once and for one hour. If no email comes within a few minutes, look in your spam folder, then ask again."
    ))


@account_page
@sensitive_variables()
def reset(request):
    if request.method == "GET":
        return _page(request, reset=True, form=NewPassword(label_suffix=""))
    form = NewPassword(request.POST, label_suffix="")
    if not form.is_valid():
        refused("reset_fields")
        return _page(request, again=True, form=form, status=400)
    try:
        identity_id = UUID(request.POST.get("holder", ""))
        CredentialService.recover_password(
            identity_id=identity_id, proof=request.POST.get("proof"),
            new_password=form.cleaned_data["new_password"], correlation_id=uuid4(),
        )
    except (ValueError, CredentialServiceRefused) as error:
        if isinstance(error, CredentialServiceRefused) and error.code == "PASSWORD_REJECTED":
            refused(error.code)
            form.add_error("new_password", error.message)
            return _page(request, again=True, form=form, status=400)
        refused("reset_invalid_expired_or_used")
        return _page(request, expired=True, status=400)
    pause_kept = False
    try:
        # Proof of the inbox ends a two-factor block, so an owner under attack is not kept out.
        second_step.clear_block(identity_id)
    except DatabaseError as error:
        refused("second_step_block_not_cleared_" + type(error).__name__)
        # The password is changed and stays changed. Say that a pause may remain, and what to do.
        pause_kept = True
    if request.user.is_authenticated and request.intevia_identity.identity_id == identity_id:
        logout(request)
    return render(request, "core/accounts/password.html", {
        "success": "Password changed. Sign in again.", "pause_kept": pause_kept,
        "support": settings.INTEVIA_SUPPORT_ADDRESS})
