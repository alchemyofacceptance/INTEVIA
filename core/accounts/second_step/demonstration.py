"""Two-factor authentication for demonstration accounts. Public secrets, disposable databases only.

A demonstration account's authenticator secret is computed from its username and
the constant below, which is printed in this repository, so anyone can know it.
Nothing here skips the second step: a demonstration Organisation Coordinator signs
in with a password and a code like everyone else. Enrolment runs only on a
database whose name marks it disposable. The code and sheet commands show codes
only for accounts whose stored secret is this public one, so they reveal nothing
that is not already public. The release check refuses a site where any account
holds one.
"""
import base64
import hmac
from urllib.parse import quote
from uuid import uuid4

from django.db import transaction

from core.models import Identity, IdentityTransition, RootGenesis, SecondStep
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import fixture_terms_permitted
from . import codes, service, vault

PUBLIC_SEED = b"INTEVIA demonstration two-factor authentication. This value is public."


class Refused(Exception):
    # A demonstration command was refused. Its words say why.
    pass


def _username(person):
    return person.credential.get_username()


def secret_for(username):
    return hmac.digest(PUBLIC_SEED, username.casefold().encode("utf-8"), "sha1")


def setup_key(username):
    return base64.b32encode(secret_for(username)).decode("ascii").rstrip("=")


def address(username):
    label = quote("INTEVIA demonstration:" + username, safe="")
    return (f"otpauth://totp/{label}?secret={setup_key(username)}"
            "&issuer=INTEVIA%20demonstration&algorithm=SHA1&digits=6&period=30")


def known_usernames():
    # The demonstration accounts the setup commands make. Nobody else is ever given a public secret.
    from core.management.commands import setup_alpha_trustee as alpha
    from core.management.commands import setup_december_organisation as december

    return frozenset(name.casefold() for name in (
        *alpha.ROOT_USERS.values(), *(username for username, _ in alpha.PEOPLE.values()),
        *(december.account_name(label) for label in december.CAST)))


def fixture_identities():
    # The people the two set-up commands made, by the records those commands leave, never by name:
    # each registration's activation under the command's own reference, and INTEVIA's own founding
    # under the Alpha command's reference. Answers each person's key with the username it was made with.
    from core.management.commands import setup_alpha_trustee as alpha
    from core.management.commands import setup_december_organisation as december
    from src.intevia.services.identity_service import uuid_for_child

    made_with = {uuid_for_child(alpha.scenario_id("register:" + label), "activate"): username
                 for label, (username, _) in alpha.PEOPLE.items()}
    made_with.update({uuid_for_child(december.scenario_id("register:" + label), "activate"): december.account_name(label)
                      for label in december.CAST})
    made = {row.identity_id: made_with[row.correlation_id] for row in IdentityTransition.objects.filter(
        correlation_id__in=list(made_with), action=IdentityTransition.Action.ACTIVATE)}
    for founding in RootGenesis.objects.filter(idempotency_key=str(alpha.scenario_id("genesis")),
                                               request_reference="alpha-trustee:root"):
        made[founding.founder_id] = alpha.ROOT_USERS["root-founder"]
        if founding.nominee_id is not None:
            made[founding.nominee_id] = alpha.ROOT_USERS["root-nominee"]
    return made


def unrecorded():
    # How many accounts carry a demonstration username today with no record of being made by a set-up
    # command: an older demonstration, or a person who chose the name. A count; no name leaves here.
    return Identity.objects.filter(canonical_username__in=known_usernames()).exclude(
        pk__in=list(fixture_identities())).count()


def _stored_secret(person):
    row = SecondStep.objects.filter(identity=person, sealed__isnull=False).first()
    if row is None:
        return None
    try:
        return vault.open_secret(person.identity_id, vault.Sealed(row.key_version, row.sealed))
    except vault.CannotOpen:
        # A secret that cannot be opened is not known to be clean. The inspection is refused, never passed.
        raise Refused("The two-factor state of " + _username(person) + " could not be opened, so this site "
                      "cannot be said to hold no demonstration secret. Do not release.") from None


def public_name(person):
    # The username whose public secret this account holds, or None: the account's own name today, or
    # any known demonstration username, so a renamed demonstration account is still found. This
    # inspection goes by the secret and the names, with or without a record, so that a demonstration
    # made before records decided is still found.
    stored = _stored_secret(person)
    if stored is None:
        return None
    own = _username(person).casefold()
    for name in (own, *sorted(known_usernames() - {own})):
        if hmac.compare_digest(stored, secret_for(name)):
            return name
    return None


def holds_public_secret(person):
    return public_name(person) is not None


def holders():
    # Every person whose stored secret is a public one. Refuses if any one cannot be inspected.
    people = Identity.objects.select_related("credential").filter(secondstep__sealed__isnull=False).order_by("pk")
    return [person for person in people if holds_public_secret(person)]


def current_code(person):
    name = public_name(person)
    if name is None:
        raise Refused("This account does not hold a demonstration secret. No code is shown.")
    return codes.code(secret_for(name), int(database_now().timestamp()) // 30)


@transaction.atomic
def enrol_coordinators():
    # Turn it on, with the public secret, for each person a set-up command made who is a serving
    # Organisation Coordinator and has it off. The command's record decides, never a username; a
    # disposable database name alone is not enough.
    if not fixture_terms_permitted("default"):
        raise Refused("Demonstration set-up runs only on a disposable database. Nothing has changed.")
    now, done, made = database_now(), [], fixture_identities()
    people = Identity.objects.select_for_update(of=("self",)).select_related("credential").filter(
        access_state=Identity.AccessState.ACTIVE, credential__is_active=True).order_by("pk")
    for person in people:
        if SecondStep.objects.filter(identity=person, sealed__isnull=False).exists():
            continue
        if person.pk not in made or not service.required(person, now):
            continue
        # The public secret of the username the command made the account with.
        sealed = vault.seal(person.identity_id, secret_for(made[person.pk]))
        SecondStep.objects.update_or_create(identity=person, defaults=dict(
            sealed=sealed.payload, key_version=sealed.version, last_step=0, session_tag=uuid4()))
        service._record(person, service.Event.ENABLE, now)
        done.append(_username(person))
    return done
