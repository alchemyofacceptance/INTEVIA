"""The one function that sends an email: Django's own EmailMessage and backend, after the act has been committed."""

import logging
import threading

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction

log = logging.getLogger("intevia.account_mail")
SMTP = "django.core.mail.backends.smtp.EmailBackend"
DUMMY = "django.core.mail.backends.dummy.EmailBackend"


def delivers():
    # True where Django hands mail to a real mail server. The console, test and dummy backends answer
    # as if sent, and are no proof that anybody was told.
    return settings.EMAIL_BACKEND == SMTP


def off():
    # True where email is switched off: Django's dummy backend takes every message and sends none.
    return settings.EMAIL_BACKEND == DUMMY


def send_now(to, subject, body):
    # Django's backend and settings do the sending. A failure is one line in the log: the kind of error,
    # never the address or the text. The person asks again. True when the backend took the message.
    try:
        if EmailMessage(subject, body, to=[to]).send() == 1:
            return True
        log.error("An email was not sent (BackendDidNotAccept).")
        return False
    except Exception as error:
        log.error("An email was not sent (%s).", type(error).__name__)
        return False


def send(to, subject, body):
    # Call inside the act's transaction. Nothing is sent unless the act commits. Where Django hands mail
    # to a mail server, the send goes to an ordinary thread, so a slow mail server holds up no page and a
    # page's time tells nothing. That thread touches no database. The console, test and dummy backends
    # talk to no server and answer at once, so they are called here.
    def go():
        if not delivers():
            send_now(to, subject, body)
            return
        try:
            threading.Thread(target=send_now, args=(to, subject, body), name="account-mail", daemon=True).start()
        except Exception as error:
            log.error("An email was not sent (%s).", type(error).__name__)

    transaction.on_commit(go)
