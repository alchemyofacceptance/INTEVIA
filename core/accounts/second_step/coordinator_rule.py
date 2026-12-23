"""The rule that two-factor authentication is on before anyone becomes an Organisation Coordinator."""
from urllib.parse import urlencode

from django.urls import reverse

from core.accounts.common import pages_open

from .sign_in import is_on

BEFORE_VOLUNTEERING = "Set up two-factor authentication before you volunteer as Organisation Coordinator."
COMES_BACK = "It is free, and you will come back here when it is on."
SET_UP = "Set up two-factor authentication"
VOLUNTEER_REFUSED = "Set up two-factor authentication before you volunteer. Nothing has changed."


def met(identity):
    # Where the account pages are closed nobody can set it up, and sign-in does not ask for it either.
    return not pages_open() or is_on(identity)


def set_up_address(back):
    return reverse("second-step-setup") + "?" + urlencode({"next": back})
