"""Self-service verification. Only an explicit, authenticated POST consumes a link."""

from datetime import timedelta
from math import ceil
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.hashers import check_password
from django.db import transaction
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_variables

from core import application_entry, waiting_email
from email_foundation.contracts import MailRefused, address as inbox_address, number
from email_foundation.models import AddressRecord
from email_foundation.service import request_verification, verify_address
from src.intevia.services.clock import database_now

from .address import HolderChanged, is_address_confirmed, locked_holder
from .common import PENDING_APPLICATION, account_page, limited, refused
from .second_step import service as second_step


class Correction(forms.Form):
    email = forms.EmailField(label="Email address", max_length=254)
    password = forms.CharField(
        label="Current password", strip=False, max_length=1024,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )


def _wait(record):
    if not record or not record.last_requested_at:
        return ""
    now = database_now()
    resend = number("INTEVIA_EMAIL_RESEND_SECONDS", 60)
    until = record.last_requested_at + timedelta(seconds=resend)
    if record.request_day == now.date() and record.requests_today >= number("INTEVIA_EMAIL_VERIFICATIONS_PER_DAY", 5):
        until = max(until, now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
    seconds = ceil((until - now).total_seconds())
    if seconds > resend:
        return "You have reached today's limit. Try again after midnight UTC."
    if seconds > 0:
        return f"Please wait {seconds} seconds before requesting another link."
    return ""


def _page(request, record, form=None, problem="", status=200):
    confirmed = record.verified_address if record else ""
    if confirmed and form is not None:
        form.fields["email"].label = "New email address"
    return render(request, "core/accounts/check.html", {
        "confirmed": confirmed,
        "address": record.pending_address if record else "",
        "challenge": str(record.challenge_id) if record and record.challenge_id else "",
        "form": form, "problem": problem, "wait": _wait(record),
    }, status=status)


@account_page
@sensitive_variables()
def check_email(request, *, correct=False):
    if not request.user.is_authenticated:
        refused("verification_requires_sign_in")
        return redirect("login")
    form = Correction(request.POST if request.method == "POST" else None, label_suffix="") if correct else None
    record = AddressRecord.objects.filter(identity=request.intevia_identity).first()
    if request.method == "GET":
        if record and record.verified_address and not correct:
            return redirect("f0-you")
        return _page(request, record, form)
    if form is not None and not form.is_valid():
        refused("invalid_correction_fields")
        return _page(request, record, form, status=400)
    try:
        with transaction.atomic():
            person = locked_holder(request)
            record = AddressRecord.objects.select_for_update().filter(identity=person).first()
            current = str(record.challenge_id) if record and record.challenge_id else ""
            if request.POST.get("challenge") != current or (not current and not correct):
                refused("stale_inbox_request")
                return _page(request, record, form, "The request changed. Check your latest email.", 409)
            changing = bool(record and record.verified_address)
            if changing and not correct:
                refused("address_change_requires_password")
                return redirect("account-correct")
            wait = _wait(record)
            if wait:
                refused("verification_wait")
                return _page(request, record, form, status=429)
            address = form.cleaned_data["email"] if correct else record.pending_address
            if limited(request, "verify", account=str(person.identity_id), destination=address):
                return _page(request, record, form, "Please try again in 15 minutes.", 429)
            if correct and not check_password(form.cleaned_data["password"], person.credential.password):
                refused("inbox_current_password")
                return _page(request, record, form, "Check your current password.", 400)
            if changing and inbox_address(address) == record.verified_address:
                refused("unchanged_address")
                form.add_error("email", "Enter a different email address.")
                return _page(request, record, form, status=400)
            request_verification(credential=person.credential, proposed_address=address,
                                 request_id=uuid4(), web=True)
    except HolderChanged:
        refused("verification_holder_changed")
        return redirect("login")
    except MailRefused:
        refused("inbox_request_failed")
        return _page(request, record, form, "We could not send a new link. Please try again.", 400)
    return redirect("f0-you" if changing else "account-check")


@account_page
@sensitive_variables()
def confirm(request):
    if not request.user.is_authenticated:
        refused("confirmation_requires_sign_in")
        return render(request, "core/accounts/confirm.html", {"sign_in": True}, status=403)
    if request.method == "GET":
        record = AddressRecord.objects.filter(identity=request.intevia_identity).first()
        return render(request, "core/accounts/confirm.html", {"record": record})
    try:
        with transaction.atomic():
            person = locked_holder(request)
            changing = is_address_confirmed(person)
            before = AddressRecord.objects.filter(identity=person).values_list("verified_address", flat=True).first()
            record = verify_address(credential=person.credential, challenge_id=request.POST.get("challenge"),
                                    token=request.POST.get("proof"))
            if before and record.verified_address != before and second_step.cancel_waiting_reset(person):
                # The wait was promised to the old inbox. A fresh request warns the new one.
                refused("second_step_reset_cancelled_by_address_change")
            if changing:
                waiting_email.new_address(person)
                from core import cancelled_event_email
                cancelled_event_email.new_address(person)
    except HolderChanged:
        refused("confirmation_holder_changed")
        return redirect("login")
    except MailRefused:
        refused("confirmation_invalid_expired_or_used")
        return render(request, "core/accounts/confirm.html", {"invalid": True}, status=400)
    handle = request.session.pop(PENDING_APPLICATION, None)
    if handle and handle in request.session.get(application_entry._RETURNS, {}):
        messages.success(request, "Your address is confirmed.")
        return application_entry.setup_for_application(request, handle)
    if changing:
        messages.success(request, "Your email address has been changed.")
        return redirect("f0-you")
    return render(request, "core/accounts/confirm.html", {"done": True, "waiting_email": waiting_email.on()})
