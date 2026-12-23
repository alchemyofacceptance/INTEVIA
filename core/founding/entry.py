"""The two reads a person must pass before Birthing opens, and the way to pass each."""

from urllib.parse import urlencode

from django.urls import NoReverseMatch, reverse

from core.accounts.address import is_address_confirmed
from core.accounts.second_step.sign_in import is_on as two_factor_is_on

# The two-factor set-up page is built with the account pages. Until its route is
# mounted the link falls back to the You page, which carries the set-up card.
TWO_FACTOR_SET_UP_ROUTE = "second-step-setup"
ADDRESS = "Confirm your email address before you birth an organisation."
TWO_FACTOR = "Set up two-factor authentication before you birth an organisation."


def _set_up_address(back):
    try:
        target = reverse(TWO_FACTOR_SET_UP_ROUTE)
    except NoReverseMatch:
        target = reverse("f0-you")
    return target + "?" + urlencode({"next": back})


def unmet(identity, back):
    steps = []
    if not is_address_confirmed(identity):
        steps.append({"cause": "Address not confirmed.", "message": ADDRESS,
                      "url": reverse("account-check"), "label": "Confirm your email address"})
    if not two_factor_is_on(identity):
        steps.append({"cause": "Two-factor authentication not set up.", "message": TWO_FACTOR,
                      "effect": "It is free, and you will come back here when it is on.",
                      "url": _set_up_address(back), "label": "Set up two-factor authentication"})
    return steps
