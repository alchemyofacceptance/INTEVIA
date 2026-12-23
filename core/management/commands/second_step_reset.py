"""Remove two-factor authentication for a person with no phone and no recovery codes.

Two parts, at least 24 hours apart. `request` emails the person's confirmed
address when the request is saved, and withdraws the request if the mail server
does not take the email. `complete` removes two-factor authentication and nothing else.
A sign-in with a code in between cancels the request. Nobody's secret, codes,
password or address can be seen or set here.
"""
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone

from core.accounts.second_step import notices, service
from core.identity import canonical_username_v1
from core.models import Identity, SecondStep
from email_foundation import address_change

log = logging.getLogger("intevia.accounts")
WORDS = {
    "holder_unavailable": "This account is closed or removed. Nothing has changed.",
    "not_enabled": "Two-factor authentication is not on for this person. Nothing has changed.",
    "confirmed_address_required": ("This person has no confirmed email address, so INTEVIA cannot "
                                   "let them in this way. Nothing has changed."),
    "reset_already_requested": "A reset is already waiting for this person. Nothing has changed.",
    "reset_not_requested": ("No reset is waiting for this person. They may have signed in with a code "
                            "since it was asked for. Run request first. Nothing has changed."),
    "reset_waiting": "The 24 hours are not over. Nothing has changed.",
}


class Command(BaseCommand):
    help = "Two-factor authentication: request, then a day later complete, a reset for one person."

    def add_arguments(self, parser):
        parser.add_argument("part", choices=["request", "complete"])
        parser.add_argument("username")
        parser.add_argument("--operator", required=True, help="Your own name, for the log.")

    def handle(self, *args, **options):
        try:
            name = canonical_username_v1(options["username"])
        except Exception:  # a name the site would never accept names nobody
            name = None
        person = name and Identity.objects.select_related("credential").filter(canonical_username=name).first()
        if not person:
            raise CommandError("No person has that username. Nothing has changed.")
        if options["part"] == "request":
            result = service.request_reset(person, notice=notices.later)
        else:
            result = service.complete_reset(person, notice=notices.later)
        if not result:
            words = WORDS.get(result.reason, "The reset was refused. Nothing has changed.")
            if result.reason == "reset_waiting":
                asked = SecondStep.objects.filter(identity=person).values_list("reset_requested_at", flat=True).first()
                if asked:
                    ready = timezone.localtime(asked + service.RESET_WAIT)
                    words += f" It can be completed after {ready:%H:%M} on {ready.day} {ready:%B %Y}."
            raise CommandError(words)
        # The act is saved. The notice is sent now, and the operator is told what the mail server did.
        if options["part"] == "request":
            if not notices.send_reset(address_change.TWO_FACTOR_RESET_ASKED, person):
                # The rule stands: no notice, no wait. The request just saved is withdrawn.
                try:
                    with transaction.atomic():
                        service.cancel_waiting_reset(person)
                except DatabaseError as error:
                    log.warning("Two-factor reset request not withdrawn (%s)", type(error).__name__)
                    raise CommandError(
                        "The mail server did not take the email, and the request could not be withdrawn. "
                        "THE PERSON HAS NOT BEEN TOLD, and the 24 hours are running. Tell them another way "
                        "before you run complete.") from None
                log.warning("Two-factor reset request withdrawn: the notice was not sent")
                raise CommandError(
                    "The mail server did not take the email to this person's confirmed address, so no reset "
                    "was requested. THE PERSON HAS NOT BEEN TOLD. Nothing has changed. Look in the log for "
                    "\"An email was not sent\", check that email is on, then run request again.")
            log.warning("Two-factor reset request by operator %s", options["operator"])
            self.stdout.write("Requested. The mail server took an email to the person's confirmed address. "
                              "Run complete no sooner than 24 hours from now.")
            return
        log.warning("Two-factor reset complete by operator %s", options["operator"])
        if notices.send_reset(address_change.TWO_FACTOR_RESET_DONE, person):
            self.stdout.write("Completed. Two-factor authentication is off for this person. The mail server took "
                              "an email to their confirmed address. Nothing else has changed.")
        else:
            self.stdout.write("Completed. Two-factor authentication is off for this person. THE PERSON HAS NOT "
                              "BEEN TOLD: they have no confirmed address now, email is off, or the send failed. "
                              "Tell them another way. Nothing else has changed.")
