"""Bounded authority evaluation for the governed Contribution lifecycle."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from django.contrib.auth.models import User
from django.db import transaction

from core.models import Identity, ProfileRole


class NotAuthorised(PermissionError):
    """Raised when a governed Contribution action is not authorised."""


class EntitlementCapability(Protocol):
    """Replaceable cross-cutting capability consumed by Slice 001."""

    def authorise(
        self,
        *,
        identity: Identity,
        action: str,
        target: object,
        timestamp: datetime,
    ) -> str | None:
        """Return a durable authority reference, or no authority."""


class ContributionAuthority:
    """Resolve Django identity and consume bounded entitlement capability."""

    def __init__(self, capability: EntitlementCapability) -> None:
        """Store the capability that evaluate consults.

        Raise TypeError unless capability has a callable
        authorise. The capability is not called here.
        """
        if capability is None or not callable(
            getattr(capability, "authorise", None)
        ):
            raise TypeError("capability must implement authorise")
        self._capability = capability

    def evaluate(
        self,
        *,
        identity: User,
        action: str,
        target: object,
        timestamp: datetime,
    ) -> tuple[Identity, str]:
        """Return the Identity and stripped authority reference.

        Raise NotAuthorised at the first failed check. Require
        an active Django User, an aware timestamp, exactly one
        Identity for the credential, ACTIVE access and a
        ProfileRole row.

        Ask the capability to authorise that Identity, passing
        action and target unchecked along with the timestamp.
        Its reference must be a string. Strip it, then refuse an
        empty reference or one longer than 255 characters.

        In a transaction, re-read by the original Identity key
        and credential under a row lock. Refuse a missing or
        ambiguous match, inactive Identity or credential, or
        missing role row. Return that Identity with the
        reference obtained earlier. The capability is called
        once. Its exceptions propagate.
        """
        if not isinstance(identity, User) or not identity.is_active:
            raise NotAuthorised("an active Django identity is required")
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise NotAuthorised("authority timestamp must be timezone-aware")

        try:
            profile = Identity.objects.get(credential=identity)
        except (Identity.DoesNotExist, Identity.MultipleObjectsReturned) as exc:
            raise NotAuthorised(
                "credential must resolve to exactly one Identity"
            ) from exc

        if profile.access_state != Identity.AccessState.ACTIVE:
            raise NotAuthorised("an active Identity is required")

        if not ProfileRole.objects.filter(identity=profile).exists():
            raise NotAuthorised("an active role assignment is required")

        authority_reference = self._capability.authorise(
            identity=profile,
            action=action,
            target=target,
            timestamp=timestamp,
        )
        if not isinstance(authority_reference, str):
            raise NotAuthorised("the requested action is not authorised")
        authority_reference = authority_reference.strip()
        if not authority_reference:
            raise NotAuthorised("the requested action is not authorised")
        if len(authority_reference) > 255:
            raise NotAuthorised("authorisation reference is too long")

        with transaction.atomic():
            try:
                profile = Identity.objects.select_for_update().select_related(
                    "credential"
                ).get(pk=profile.pk, credential=identity)
            except (Identity.DoesNotExist, Identity.MultipleObjectsReturned) as exc:
                raise NotAuthorised(
                    "credential must resolve to exactly one Identity"
                ) from exc
            if (
                profile.access_state != Identity.AccessState.ACTIVE
                or not profile.credential.is_active
            ):
                raise NotAuthorised("an active Identity is required")
            if not ProfileRole.objects.filter(identity=profile).exists():
                raise NotAuthorised("an active role assignment is required")
        return profile, authority_reference


__all__ = [
    "ContributionAuthority",
    "EntitlementCapability",
    "NotAuthorised",
]