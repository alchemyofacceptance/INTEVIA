"""Recovery uses only the verified inbox. No posted session or email is authority."""

import json
import re
from datetime import timezone

from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.utils.http import base36_to_int
from django.views.decorators.debug import sensitive_variables

from core.accounts.address import confirmed_record

from . import mail
from .models import AddressRecord
from .service import account_link, database_now

SUBJECT = "Choose a new INTEVIA password"
TEXT = "Use this link once within one hour. If you did not request this, ignore it."
LIFETIME = 3600


class RecoveryProof(PasswordResetTokenGenerator):
    key_salt = "intevia.account.recovery"

    def __init__(self, person, inbox, issue=""):
        super().__init__()
        self.binding = [str(person.identity_id), person.access_epoch, inbox.verified_address,
                        inbox.verified_at.isoformat()]
        if issue:
            self.binding.append(issue)
        self.instant = database_now().astimezone(timezone.utc).replace(tzinfo=None)

    def _now(self):
        return self.instant

    def _make_hash_value(self, user, timestamp):
        return json.dumps([super()._make_hash_value(user, timestamp), str(user.last_login), self.binding])

    def check_token(self, user, token):
        if not isinstance(token, str) or not re.fullmatch(r"[a-z0-9]{1,13}-[0-9a-f]{32}", token):
            return False
        age = self._num_seconds(self.instant) - base36_to_int(token.split("-")[0])
        return 0 <= age < LIFETIME and super().check_token(user, token)


def eligible_inbox(person):
    if not person.credential.has_usable_password():
        return None
    return confirmed_record(person)


@sensitive_variables()
def valid_proof(person, token):
    inbox = eligible_inbox(person)
    if not inbox or not isinstance(token, str):
        return False
    issue, separator, proof = token.rpartition("_")
    if separator and not re.fullmatch(r"[0-9a-f]{32}", issue):
        return False
    return RecoveryProof(person, inbox, issue).check_token(person.credential, proof)


@sensitive_variables()
def request_recovery(person, inbox):
    """Call inside the page's transaction, under the holder locks. The link is Django's own one-use token."""
    proof = RecoveryProof(person, inbox).make_token(person.credential)
    link = account_link("account-reset", f"{person.identity_id}.{proof}")
    # Sent after the commit, off the page's thread, so the page answers at once and its time tells nothing.
    mail.send(inbox.verified_address, SUBJECT, f"{TEXT}\n\n{link}")


def invalidate_links(person, now):
    """Revoke a pending address confirmation alongside the credential. The new password spends every recovery link."""
    AddressRecord.objects.filter(identity=person).update(
        pending_address="", challenge_digest="", challenge_id=None, expires_at=None,
    )
