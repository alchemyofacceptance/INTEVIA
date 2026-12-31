"""Inbox verification by a one-use link or code; no authority is conferred. Mail goes through mail.send."""

import hmac
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.urls import reverse

from core import reserved_names
from core.models import Identity
from src.intevia.services import clock

from . import address_change, mail
from .contracts import MailRefused, address, base_url, digest, number
from .models import AddressRecord

VERIFY_SUBJECT = "Verify your INTEVIA inbox"
VERIFY_TEXT = "Use this code with your INTEVIA verification request. It proves inbox control only."


LINK_SUBJECT = "Confirm your INTEVIA email address"
LINK_TEXT = "Open this link and press Confirm. It works for 30 minutes."


def account_link(route, fragment):
    """The configured origin alone supplies the host. Proof never enters a request URL."""
    origin = base_url()
    walk = (settings.SETTINGS_MODULE == "intevia.alpha_settings"
            and origin == "http://localhost:8000")
    if not walk and not origin.startswith("https://"):
        raise MailRefused("Account links require a trusted HTTPS origin.")
    return origin + reverse(route) + "#" + fragment


def database_now():
    if connection.vendor != "postgresql":
        raise MailRefused(
            "Email work did not start: PostgreSQL is required. No email was sent; use the configured PostgreSQL environment."
        )
    return clock.database_now(connection.alias)


def is_severed(identity):
    """Read the existing no-reattachment ledger; introduce no parallel model."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM public.core_identityresolutionsevered WHERE identity_id = %s",
            [identity.pk],
        )
        return cursor.fetchone() is not None


def _identity(credential):
    # Called by trusted authenticated command intake, never from a submitted Identity ID.
    identity = Identity.objects.select_for_update().get(credential_id=credential.pk)
    if is_severed(identity):
        raise MailRefused(
            "Inbox verification was refused: this identity reference has been severed. No address changed; this reference cannot be restored or used for email."
        )
    if identity.access_state == Identity.AccessState.DEACTIVATED:
        raise MailRefused(
            "Inbox verification was refused: this Identity is deactivated. No address changed; use the existing Identity recovery process."
        )
    return identity


@transaction.atomic
def request_verification(*, credential, proposed_address, request_id, web=False):
    """One address challenge per request; own-credential command intake required.

    Returns the address record, never a plaintext token.
    No Identity access-state or authority changes.
    """
    identity = _identity(credential)
    proposed_address = address(proposed_address)
    try:
        request_uuid = uuid.UUID(str(request_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise MailRefused(
            "Inbox verification was not requested: the request reference is not a valid UUID. Nothing changed; the calling interface must supply a new request identifier."
        ) from exc
    now = database_now()
    record, _ = AddressRecord.objects.get_or_create(identity=identity)
    if not reserved_names.keeps_founders_address(
            identity.canonical_username, record.verified_address, proposed_address):
        raise MailRefused("Inbox verification was not requested: this address cannot be used here. Nothing changed.")
    limit = number("INTEVIA_EMAIL_VERIFICATIONS_PER_DAY", 5)
    interval = number("INTEVIA_EMAIL_RESEND_SECONDS", 60)
    if (
        record.last_requested_at
        and now < record.last_requested_at + timedelta(seconds=interval)
    ) or (record.request_day == now.date() and record.requests_today >= limit):
        raise MailRefused(
            "Inbox verification was not requested: the resend limit has been reached. The existing challenge is unchanged; wait for the resend interval or next UTC day before requesting again."
        )
    token = secrets.token_urlsafe(32)
    challenge = uuid.uuid4()
    record.pending_address = proposed_address
    record.challenge_digest = digest(token)
    record.challenge_id = challenge
    record.expires_at = now + timedelta(
        seconds=number("INTEVIA_EMAIL_CHALLENGE_SECONDS", 1800)
    )
    record.requests_today = (
        record.requests_today + 1 if record.request_day == now.date() else 1
    )
    record.request_day = now.date()
    record.last_requested_at = now
    record.save()
    if web:
        if record.verified_address and record.verified_address != proposed_address:
            address_change.notify(address_change.ASKED, record, now)
        subject = LINK_SUBJECT
        link = account_link("account-confirm", f"{challenge}.{token}")
        body = f"{LINK_TEXT}\n\n{link}\n\nIf you did not request this, ignore it."
    else:
        subject = VERIFY_SUBJECT
        body = f"{VERIFY_TEXT}\n\nRequest: {challenge}\nCode: {token}\nExpires: {record.expires_at.isoformat()}\nIf you did not request this, ignore it."
    # A new request replaces the one before it: the record keeps one live proof, so an earlier link is spent.
    if web:
        mail.send(proposed_address, subject, body, title="Confirm your email address", button="Confirm my address")
    else:
        mail.send(proposed_address, subject, body)
    return record


@transaction.atomic
def verify_address(*, credential, challenge_id, token):
    identity = _identity(credential)
    record = AddressRecord.objects.filter(identity=identity).first()
    now = database_now()
    if (
        record is None
        or not record.challenge_digest
        or str(record.challenge_id) != str(challenge_id)
        or record.expires_at is None
        or now >= record.expires_at
        or not isinstance(token, str)
        or len(token) > 128
        or not hmac.compare_digest(record.challenge_digest, digest(token))
    ):
        raise MailRefused(
            "Inbox verification failed: the code is invalid, expired or already used. No address or authority changed; request a new code if needed."
        )
    if record.verified_address and record.pending_address != record.verified_address:
        # A confirmed address is being replaced: the address it replaces is told.
        address_change.notify(address_change.DONE, record, now)
    record.verified_address = record.pending_address
    record.verified_at = now
    record.pending_address = ""
    record.challenge_digest = ""
    record.challenge_id = None
    record.expires_at = None
    record.save()
    # Reverification, even of the same inbox, changes the recovery proof's binding: older links are spent.
    return record
