"""Bounded session binding for canonical CORE Identity."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse

from core.models import Identity
from src.intevia.services.clock import database_now


SESSION_IDENTITY_KEY = "intevia_identity_id"
SESSION_ACCESS_EPOCH_KEY = "intevia_access_epoch"
SESSION_STARTED_AT_KEY = "intevia_session_started_at"
# Set only by the page that accepted a code. Compared with the person's current tag on every request.
SESSION_SECOND_STEP_KEY = "intevia_second_step"
# Set at sign-in for an Organisation Coordinator who has it off. Cleared when it is on.
SESSION_SECOND_STEP_REQUIRED_KEY = "intevia_second_step_required"
# Where such a person may go: set-up, confirming their email address and sign-out.
SECOND_STEP_SETUP_ROUTES = frozenset({
    "second-step-setup", "second-step-scan", "second-step-finish", "second-step-cancel", "account-check",
    "account-correct", "account-confirm", "logout",
})
# And one Library document, the adopted help page, in any of its versions. The Library's own permissions still apply.
SECOND_STEP_HELP_ROUTES = frozenset({"library_document", "library_document_version"})
SESSION_ABSOLUTE_AGE_SECONDS = 8 * 60 * 60


def _clock_epoch() -> int:
    """Whole seconds since the epoch on the INTEVIA Clock (its instant face, through the Python door)."""
    return int(database_now().timestamp())


def bind_identity_session(request, identity: Identity) -> None:
    request.session[SESSION_IDENTITY_KEY] = str(identity.identity_id)
    request.session[SESSION_ACCESS_EPOCH_KEY] = identity.access_epoch
    request.session[SESSION_STARTED_AT_KEY] = _clock_epoch()
    request.session.set_expiry(0)


class IdentityAccessMiddleware:
    """Fail closed when session Identity binding or lifecycle is stale."""

    def __init__(self, get_response):
        self.get_response = get_response

    def process_view(self, request, view, args, kwargs):
        from core.demonstration import for_request
        for_request(request, kwargs)

    def __call__(self, request):
        if request.user.is_authenticated:
            identity = self._valid_identity(request)
            if identity is None:
                from core.application_entry import expired_entry

                logout(request)
                refused = expired_entry(request)
                if refused is not None:
                    return refused
                return redirect(reverse("login"))
            request.intevia_identity = identity
            restricted_path = reverse("restricted")
            logout_path = reverse("logout")
            if identity.access_state == Identity.AccessState.RESTRICTED:
                if request.path_info not in {restricted_path, logout_path}:
                    return redirect(restricted_path)
            elif request.path_info == restricted_path:
                return redirect(reverse("shell"))
            elif request.session.get(SESSION_SECOND_STEP_REQUIRED_KEY) and self._must_set_up(request, identity):
                return redirect(reverse("second-step-setup"))
        elif settings.SESSION_COOKIE_NAME in request.COOKIES and (
            request.session.session_key is None or SESSION_IDENTITY_KEY in request.session
        ):
            from core.application_entry import expired_entry

            refused = expired_entry(request)
            if refused is not None:
                request.session.flush()
                return refused
        return self.get_response(request)

    @staticmethod
    def _must_set_up(request, identity) -> bool:
        """True when this request goes to set-up.

        Two-factor authentication is off, the account pages are open, and the address is not set-up,
        confirming an email address, sign-out or the two-factor help page.
        """
        from django.urls import Resolver404, resolve

        from core.accounts.common import pages_open

        second = getattr(identity, "secondstep", None)
        if (second is not None and second.sealed is not None) or not pages_open():
            return False
        try:
            match = resolve(request.path_info)
        except Resolver404:
            return True
        if match.url_name in SECOND_STEP_HELP_ROUTES:
            from src.intevia.services import library_how_pages

            return match.kwargs.get("document_key") != library_how_pages.TWO_FACTOR
        return match.url_name not in SECOND_STEP_SETUP_ROUTES

    @staticmethod
    def _valid_identity(request) -> Identity | None:
        try:
            identity = Identity.objects.select_related("credential", "secondstep").get(
                credential=request.user
            )
        except (Identity.DoesNotExist, Identity.MultipleObjectsReturned):
            return None
        if identity.access_state not in {
            Identity.AccessState.ACTIVE,
            Identity.AccessState.RESTRICTED,
        }:
            return None
        from core.demonstration import made_up
        if made_up(identity.pk):
            return None
        if identity.credential_id != request.user.pk:
            return None
        if request.session.get(SESSION_IDENTITY_KEY) != str(identity.identity_id):
            return None
        if request.session.get(SESSION_ACCESS_EPOCH_KEY) != identity.access_epoch:
            return None
        started_at = request.session.get(SESSION_STARTED_AT_KEY)
        if not isinstance(started_at, int):
            return None
        if _clock_epoch() - started_at >= SESSION_ABSOLUTE_AGE_SECONDS:
            return None
        # With two-factor authentication on, a session that did not pass it is no session.
        # This also ends every other session when it is turned on or the phone is replaced.
        second = getattr(identity, "secondstep", None)
        if second is not None and second.sealed is not None and (
            request.session.get(SESSION_SECOND_STEP_KEY) != str(second.session_tag)
        ):
            return None
        return identity


__all__ = [
    "IdentityAccessMiddleware",
    "SESSION_ABSOLUTE_AGE_SECONDS",
    "SESSION_SECOND_STEP_KEY",
    "SESSION_SECOND_STEP_REQUIRED_KEY",
    "bind_identity_session",
]