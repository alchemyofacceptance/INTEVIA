"""Check what founding INTEVIA's own organisation on this website needs, or found it under its issued invocation."""

import getpass
import hashlib
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.views.decorators.debug import sensitive_variables

from core import models, root_genesis_contract as contract
from core.accounts.address import is_address_confirmed
from core.accounts.second_step import service as second_step
from core.identity import canonical_username_v1
from core.management.commands import issue_platform_terms as site
from src.intevia.services import root_genesis
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import LearnerRegistrationService

USAGE = ("Invalid options. Use --stage test or --stage production, exactly one of --check or --found, "
         "and --founder USERNAME.")
READY, MISSING = "OK      ", "MISSING "
INVOCATIONS = Path(__file__).parents[2] / "root_invocations"
NO_INVOCATION = "No invocation for this site has been issued. The founding stays shut until one is pinned."
# A wrong or reused code may be tried again. Any other answer from the code check ends the command.
TRY_AGAIN = ("wrong_code", "code_already_used")
STOPPED = {
    "holder_or_password": "The founder's password was not accepted.",
    "not_enabled": "The founder's two-factor authentication is not on.",
    "not_enabled_or_stale": "The founder's two-factor authentication changed during the founding.",
    "locked": "Two-factor authentication is paused for this account after too many wrong codes.",
    "lock_started": "Too many wrong codes. Two-factor authentication is now paused for this account.",
    "password_required": "Five wrong codes. The founding was stopped, as a sign-in would be.",
    "sign_in_expired": "The code was not given within five minutes. Start the founding again.",
    "authenticator_unavailable": "The authenticator could not be checked on this site. Ask the operator to check the reviewed release.",
}


@contextmanager
def reading(stage):
    # The live website of this stage, its approved database and this image's schema, held in
    # one read-only transaction. Other commands for the Founder Steward open the site this way.
    release = site.STAGES.get(stage)
    # A stage with no approved terms on file has no approved database either: nothing is opened.
    site._require(release is not None, site.SHUT.format(stage=stage), "Nothing can be checked or founded.")
    site._target(stage, release)
    site._require(not connection.in_atomic_block and connection.get_autocommit(),
                  "An outer transaction is already open.", "Start a fresh management command.")
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
            cursor.execute("SET LOCAL search_path TO pg_catalog, public, pg_temp")
            site._session(cursor, release)
            site._schema()
        yield release.app


@sensitive_variables("password", "code")
def prove(person, out):
    # The person's password, then a current authenticator code, both typed unseen. The
    # second-step service counts the misses and stops this as it stops a sign-in.
    password = getpass.getpass("Founder's password: ")
    started = second_step.start_sign_in(person, password)
    del password
    if not started:
        raise site.Refusal(STOPPED.get(started.reason, "The founder could not be checked."))
    while True:
        code = getpass.getpass("Authenticator code (6 digits): ")
        result = second_step.check(person, started.handle, code)
        del code
        if result:
            return
        if result.reason not in TRY_AGAIN:
            raise site.Refusal(STOPPED.get(result.reason, "The code could not be checked."))
        out.write("That code was not accepted. Wait for the next code and type it.")


def _account(username):
    if not username:
        return [(False, "No founder is named. Give --founder USERNAME.")], None
    try:
        canonical = canonical_username_v1(username)
    except ValidationError:
        return [(False, "The founder's username is not a valid username.")], None
    person = models.Identity.objects.select_related("credential").filter(canonical_username=canonical).first()
    if person is None:
        return [(False, f"The founder's account {username} does not exist on this site. "
                        "They open it by the ordinary page.")], None
    active = person.access_state == models.Identity.AccessState.ACTIVE and person.credential.is_active
    confirmed = active and is_address_confirmed(person)
    second = models.SecondStep.objects.filter(identity=person, sealed__isnull=False).exists()
    return [
        (active, f"The founder's account {username} is active." if active
         else f"The founder's account {username} is not active."),
        (confirmed, "The founder's email address is confirmed." if confirmed
         else "The founder's email address is not confirmed."),
        (second, "The founder's two-factor authentication is on." if second
         else "The founder's two-factor authentication is not on."),
    ], person


def _invocation(stage):
    entry = contract.SITE_INVOCATIONS.get(stage)
    if entry is None:
        return None
    scope, name, pin = entry
    try:
        data = (INVOCATIONS / name).read_bytes()
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise site.Refusal(f"The invocation file for this site is missing or unreadable. {site._review(stage)}") from None
    site._require(hashlib.sha256(data).hexdigest() == pin,
                  "The invocation's bytes do not match the pinned digest.", site._review(stage))
    return scope, text


def _examine(stage, app, founder):
    now = database_now()
    lines = [(True, f"This is the live {stage} website, on its approved database, with this image's schema.")]
    terms = LearnerRegistrationService._latest_terms_version(effective_at=now, received_at=now)
    real = terms is not None and not terms.is_fixture
    lines.append((real, f"Platform terms {terms.version_label} are in force." if real
                  else "Only disposable test terms are in force. Real terms must be issued first." if terms
                  else "No platform terms are in force. Issue them first with issue_platform_terms."))
    founded = models.RootGenesis.objects.exists() or models.LivingOrganism.objects.filter(platform_root=True).exists()
    lines.append((not founded, "INTEVIA's own organisation has not been founded here yet." if not founded
                  else "INTEVIA's own organisation already exists on this site. It cannot be founded twice."))
    account, person = _account(founder)
    lines += account
    lines.append((True, "No successor is named at the founding. The Founder Steward names one later."))
    invocation = _invocation(stage)
    if invocation is None:
        lines.append((False, NO_INVOCATION))
    else:
        scope, text = invocation
        named = set(text.splitlines())
        needed = {f"Site: {app}", f"Scope: {scope}", f"Founder: {person.canonical_username if person else ''}",
                  f"Terms version: {terms.version_label if real else ''}"}
        bound = person is not None and real and needed <= named
        lines.append((bound, "The invocation for this site is pinned and names this site, its scope, "
                             "the terms in force and this founder." if bound
                      else "The pinned invocation does not name this site, its scope, the terms in force "
                           "and this founder, each on a line of its own."))
    return lines, person, terms, invocation


def _receipt(stage, app, root, person, terms, at):
    return "\n".join([
        f"FOUNDED  stage={stage}  app={app}",
        f"Organisation {root.organism_id}",
        f"Founder {person.canonical_username}",
        "Offices " + ", ".join(contract.FOUNDER_OFFICES),
        "Successor: none named.",
        f"Terms version {terms.version_label}",
        f"UTC {at.isoformat()}",
    ])


class Command(BaseCommand):
    help = "Check what founding INTEVIA's own organisation needs, or found it under the site's issued invocation."
    requires_system_checks = []

    def create_parser(self, prog_name, subcommand, **kwargs):
        parser = super().create_parser(prog_name, subcommand, allow_abbrev=False, **kwargs)
        report = parser.error
        parser.error = lambda message: report("REFUSED. Nothing was read or written. " + USAGE)
        return parser

    def add_arguments(self, parser):
        parser.add_argument("--stage", required=True, choices=["test", "production"])
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--check", action="store_true", help="Read what the founding needs. Writes nothing.")
        action.add_argument("--found", action="store_true", help="Found, under the site's issued invocation.")
        parser.add_argument("--founder", default="")

    def _look(self, stage):
        with reading(stage) as app:
            return app, *_examine(stage, app, self.founder)

    def handle(self, *args, **options):
        stage, found = options["stage"], options["found"]
        self.founder = options["founder"].strip()
        nothing = "Nothing was founded." if found else "Nothing was written."
        try:
            app, lines, person, terms, invocation = self._look(stage)
            missing = [text for ok, text in lines if not ok]
            if not found:
                body = "\n".join((READY if ok else MISSING) + text for ok, text in lines)
                verdict = (f"NOT READY  stage={stage}  First missing: {missing[0]}" if missing
                           else f"READY  stage={stage}  Run --found to found INTEVIA's own organisation.")
                return f"{body}\n{verdict}\nNothing was written."
            if missing:
                raise site.Refusal(missing[0])
            scope, text = invocation
            self.stdout.write(text)
            answer = input("Type ACCEPT to found INTEVIA's own organisation on this site under this invocation: ")
            if answer != "ACCEPT":
                raise site.Refusal("The invocation was not accepted.")
            prove(person, self.stdout)
            root = root_genesis.execute_for_existing_accounts(root_genesis.ExistingAccountGenesisCommand(
                organism_uuid=uuid4(), scope=scope, founder_username=person.canonical_username,
                terms_version_uuid=terms.terms_version_uuid, request_reference=f"found_intevia:{stage}",
                idempotency_key=f"found_intevia:{stage}:{scope}"[:120],
                purpose=f"Found INTEVIA's own organisation on {app}.", genesis_terms_accepted=True))
            return _receipt(stage, app, root, person, terms, database_now())
        except root_genesis.GenesisRefused as refusal:
            raise CommandError(f"REFUSED. {refusal}") from None
        except (Exception, KeyboardInterrupt) as error:
            cause = (str(error).strip() if isinstance(error, site.Refusal)
                     else f"The command failed while working. {site._review(stage)}")
            raise CommandError(f"REFUSED. {cause} {nothing}") from None
