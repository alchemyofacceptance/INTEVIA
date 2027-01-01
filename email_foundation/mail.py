"""The one function that sends an email: Django's own EmailMessage and backend, after the act has been committed."""

import logging
import threading
from email.mime.image import MIMEImage
from smtplib import SMTPNotSupportedError, SMTPRecipientsRefused, SMTPResponseException
from socket import gaierror
from ssl import SSLCertVerificationError

from django.conf import settings
from django.core.mail import BadHeaderError, EmailMessage, EmailMultiAlternatives
from django.db import transaction

from . import banner

log = logging.getLogger("intevia.account_mail")
SMTP = "django.core.mail.backends.smtp.EmailBackend"
DUMMY = "django.core.mail.backends.dummy.EmailBackend"
ACCEPTED, REFUSED, UNCERTAIN = "accepted", "refused", "uncertain"
# The server said no, or was never reached. After these it cannot have the message.
_NOT_TAKEN = (SMTPResponseException, SMTPRecipientsRefused, SMTPNotSupportedError, BadHeaderError,
              ConnectionRefusedError, gaierror, SSLCertVerificationError)


def delivers():
    # True where Django hands mail to a real mail server. The console, test and dummy backends answer
    # as if sent, and are no proof that anybody was told.
    return settings.EMAIL_BACKEND == SMTP


def off():
    # True where email is switched off: Django's dummy backend takes every message and sends none.
    return settings.EMAIL_BACKEND == DUMMY


def send_now(to, subject, body, *, title=None, button=None):
    # The person asks again where it failed. True when the backend took the message.
    return hand_over(to, subject, body, title=title, button=button) == ACCEPTED


def hand_over(to, subject, body, *, title=None, button=None, last=None, headers=None):
    # Django's backend and settings do the sending. A failure is one line in the log: the kind of error,
    # never the address or the text. ``last`` is a label and an address that stand under the words as a plain link.
    # REFUSED only where the mail server cannot have taken the message. A connection lost on the way is UNCERTAIN.
    try:
        if "\n" in subject or "\r" in subject:
            raise BadHeaderError("Subject contains a newline.")
        plain = banner.plain_body(body, last=last)
        message = EmailMessage(subject, plain, to=[to], headers=headers)
        try:
            rich = EmailMultiAlternatives(subject, plain, to=[to], headers=headers)
            rich.attach_alternative(banner.html_body(subject, body, title=title, button=button, last=last), "text/html")
            image = MIMEImage(banner.TREE_PATH.read_bytes(), _subtype="png")
            image.add_header("Content-ID", f"<{banner.TREE_CID}>")
            image.add_header("Content-Disposition", "inline", filename="intevia-tree.png")
            rich.attach(image)
            rich.mixed_subtype = "related"
            if len(rich.message().as_bytes(linesep="\r\n")) >= 60_000:
                raise ValueError("Email exceeds the HTML size limit.")
            message = rich
        except Exception as error:
            log.warning("The email banner could not be built (%s). Plain text will be sent.", type(error).__name__)
        if message.send() == 1:
            return ACCEPTED
        log.error("An email was not sent (BackendDidNotAccept).")
        return REFUSED
    except Exception as error:
        log.error("An email was not sent (%s).", type(error).__name__)
        return REFUSED if isinstance(error, _NOT_TAKEN) else UNCERTAIN


def send(to, subject, body, *, title=None, button=None):
    # Call inside the act's transaction. Nothing is sent unless the act commits. Where Django hands mail
    # to a mail server, the send goes to an ordinary thread, so a slow mail server holds up no page and a
    # page's time tells nothing. That thread touches no database. The console, test and dummy backends
    # talk to no server and answer at once, so they are called here.
    def go():
        if not delivers():
            send_now(to, subject, body, title=title, button=button)
            return
        try:
            threading.Thread(target=send_now, args=(to, subject, body), kwargs={"title": title, "button": button},
                             name="account-mail", daemon=True).start()
        except Exception as error:
            log.error("An email was not sent (%s).", type(error).__name__)

    transaction.on_commit(go)
