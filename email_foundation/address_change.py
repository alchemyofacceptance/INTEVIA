"""Fixed security notices for the inbox that was confirmed when a change began."""

from . import mail
from .contracts import MailRefused  # noqa: F401  (read through this module by the two-factor notices)

ASKED = "account.address-change-requested"
DONE = "account.address-change-completed"
TWO_FACTOR_ON = "account.two-factor-turned-on"
TWO_FACTOR_PAUSED = "account.two-factor-paused"
TWO_FACTOR_RESET_ASKED = "account.two-factor-reset-requested"
TWO_FACTOR_RESET_DONE = "account.two-factor-reset-completed"
NOTICES = {
    ASKED: (
        "A change to your INTEVIA email address was requested",
        "Someone signed in to your INTEVIA account asked to change its email address.\n\n"
        "If this was you, there is nothing to do.\n\n"
        "If it was not, choose Forgotten your password? on the sign-in page. "
        "A new password stops the change.",
    ),
    DONE: ("Your INTEVIA email address has changed",
           "The email address for your INTEVIA account has changed. This was the previous address."),
    TWO_FACTOR_ON: (
        "Two-factor authentication was turned on for your INTEVIA account",
        "Two-factor authentication was turned on for your INTEVIA account. "
        "Sign-in now asks for your password and a code from an authenticator app.\n\n"
        "If this was you, there is nothing to do.\n\n"
        "If it was not, someone else knows your password. "
        "Write to support@openintevia.org from this email address.",
    ),
    TWO_FACTOR_PAUSED: (
        "Sign-in to your INTEVIA account is paused",
        "Sign-in to your INTEVIA account is paused after ten wrong two-factor authentication codes. "
        "Whoever entered them had your password.\n\n"
        "If this was you, try again later, or choose Forgotten your password? on the sign-in page "
        "to sign in sooner.\n\n"
        "If it was not, choose Forgotten your password? on the sign-in page now. "
        "A new password stops them.",
    ),
    TWO_FACTOR_RESET_ASKED: (
        "A reset of two-factor authentication was requested for your INTEVIA account",
        "INTEVIA has been asked to remove two-factor authentication from your account, "
        "because you cannot get a code. It will be removed no sooner than 24 hours from now.\n\n"
        "If this was you, there is nothing to do. We will email you when it is done.\n\n"
        "If it was not, sign in with your password and a code. That stops the reset. "
        "Then write to support@openintevia.org from this email address.",
    ),
    TWO_FACTOR_RESET_DONE: (
        "Two-factor authentication was removed from your INTEVIA account",
        "Two-factor authentication was removed from your INTEVIA account, as you asked. "
        "Sign in with your password. INTEVIA strongly recommends setting it up again from the You tab.\n\n"
        "If this was not you, choose Forgotten your password? on the sign-in page now, "
        "and write to support@openintevia.org from this email address.",
    ),
}


def notify(name, record, now):
    # Called before the verified address is replaced, under the holder lock: the address in the record
    # at this moment is the one that is told. Sent after the act commits.
    subject, body = NOTICES[name]
    mail.send(record.verified_address, subject, body)
    return name


# One fixed account notice to the confirmed inbox. Call inside the act's transaction.
notify_account = notify
