"""The same live inbox decision for founding and password recovery."""

from django.contrib.auth import HASH_SESSION_KEY, get_user_model
from django.utils.crypto import constant_time_compare

from core.models import Identity
from core.session import (
    SESSION_ABSOLUTE_AGE_SECONDS, SESSION_ACCESS_EPOCH_KEY, SESSION_IDENTITY_KEY, SESSION_STARTED_AT_KEY,
)
from email_foundation.models import AddressRecord
from email_foundation.service import is_severed
from src.intevia.services.clock import database_now


class HolderChanged(Exception):
    """The original session no longer represents an eligible holder."""


def _eligible(identity):
    return (identity.access_state == Identity.AccessState.ACTIVE
            and identity.credential.is_active and not is_severed(identity))


def confirmed_record(identity):
    """Never substitute a proposed inbox. Call under the Identity lock for a write."""
    live = Identity.objects.select_related("credential").filter(
        pk=identity.pk, credential_id=identity.credential_id, access_epoch=identity.access_epoch,
    ).first()
    if live is None or not _eligible(live):
        return None
    return AddressRecord.objects.filter(
        identity=live, verified_at__isnull=False,
    ).exclude(verified_address="").first()


def is_address_confirmed(identity):
    """True when this person has a confirmed email address.

    A caller about to write on the strength of it calls again inside its own transaction,
    with the Identity locked.
    """
    return confirmed_record(identity) is not None


def locked_holder(request):
    """Inside atomic: lock the Identity, then its credential, and check this session still stands for both.

    Raise HolderChanged otherwise. The inbox is not locked here.
    """
    person = Identity.objects.select_for_update().filter(pk=request.intevia_identity.pk).first()
    if person is None or person.credential_id != request.user.pk:
        raise HolderChanged
    user = get_user_model().objects.select_for_update().filter(pk=person.credential_id).first()
    if user is None:
        raise HolderChanged
    person.credential = user
    session = request.session
    start = session.get(SESSION_STARTED_AT_KEY)
    if (not _eligible(person)
            or session.get(SESSION_IDENTITY_KEY) != str(person.identity_id)
            or session.get(SESSION_ACCESS_EPOCH_KEY) != person.access_epoch
            or not isinstance(start, int)
            or int(database_now().timestamp()) - start >= SESSION_ABSOLUTE_AGE_SECONDS
            or not constant_time_compare(session.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash())):
        raise HolderChanged
    return person
