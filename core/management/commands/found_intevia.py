"""Check what founding INTEVIA's own organisation on this website needs, or found it under its issued invocation."""

import codecs
import getpass
import hashlib
import os
import re
import secrets
import sys
import unicodedata
import warnings

try:
    import termios
except ImportError:
    termios = None
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import InterfaceError, OperationalError, connection, transaction
from django.views.decorators.debug import sensitive_variables

from core import models, reserved_names, root_genesis_contract as contract
from core.accounts.address import confirmed_record
from core.accounts.second_step import service as second_step
from core.identity import canonical_username_v1
from core.management.commands import issue_platform_terms as site
from src.intevia.services import root_genesis
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import LearnerRegistrationService

USAGE = ("Invalid options. Use --stage test, --stage production or --stage pc, exactly one of --check or "
         "--found, and --founder USERNAME.")
# The Alpha on one PC, where the founding is rehearsed by the same road as a live site (ruling WW1). It is not
# a Fly stage: it has no application, no approved terms on file and no release. PC_SITE is the name its own
# instruction carries on its "Site:" line; no Fly application has this name.
PC, PC_SITE = "pc", contract.PC_SITE
NOT_THIS_PC = "This is not the Alpha on this PC."
PC_REMEDY = ("Use intevia.alpha_settings with your own disposable Alpha database on this computer. "
             "On a website, use --stage test or --stage production.")
# Said before every prompt that shows nothing. A good paste was once taken for a failed one (direction 307).
UNSEEN = "Nothing shows here while you type or paste. Paste in the way you always do in this window."
STARS = "One star shows for each character you type or paste. Backspace removes one star."
PURPOSE = ("Say why INTEVIA's own organisation exists, in your own words. This is its purpose on the record.\n"
           "Type or paste it. Then press Enter, and type END {end} on a line of its own.")
END_IS_A_LINE = "(END is kept as a line of your purpose. To finish, type END {end}.)"
END_IN_A_WORD = "(That line stays in your purpose, including END {end}. To finish, type END {end} on its own line.)"
STOPS_HERE = "({reason} Type END {end} on its own line to stop.)"
PURPOSE_LIMIT, WINDOW_LINE = 4000, 4095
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


def _review(stage):
    """Gives the next step named in a refusal: on the PC, check the code and its migrations there; for a website,
    ask the operator to check the reviewed release."""
    return "Check the code and its migrations on this PC." if stage == PC else site._review(stage)


def _this_pc():
    """Refuses to go on unless the command runs under the Alpha settings, shows no sign of a Fly Machine and names a
    throwaway Alpha database on this computer. It asks before any database connection is used."""
    # Before any connection is used: the Alpha settings module, no sign of a Fly Machine, and a database of
    # the disposable Alpha family on this computer. alpha_settings makes the same two database checks when
    # it is imported; they are repeated here because this command founds.
    module, env, db = site._configuration()
    site._require(module == "intevia.alpha_settings"
                  and not any(name in env for name in ("FLY_APP_NAME", "FLY_MACHINE_ID", "FLY_REGION",
                                                         "INTEVIA_FLY_STAGE"))
                  and type(db["NAME"]) is str and re.fullmatch(r"intevia_alpha_throwaway_[a-z0-9_]+", db["NAME"])
                  and db.get("HOST", "") in {"127.0.0.1", "localhost", "::1"},
                  NOT_THIS_PC, PC_REMEDY)


def _pc_session(cursor):
    """Refuses unless the open database session is on the database named in the settings and reaches it on this
    computer."""
    # The session itself: the database named in the settings, reached on this computer and nowhere else. The address
    # is the one this program is connected to. The server's own word for its address will not do: a database that
    # runs in Docker on this computer names its container's address.
    cursor.execute("SELECT current_database()")
    name, address = cursor.fetchone()[0], connection.connection.info.hostaddr
    site._require(name == connection.settings_dict["NAME"] and address in ("127.0.0.1", "::1"),
                  NOT_THIS_PC, PC_REMEDY)


@contextmanager
def reading(stage):
    # The live website of this stage, its approved database and this image's schema, held in
    # one read-only transaction. Other commands for the Founder Steward open the site this way.
    # The PC's Alpha is opened by its own checks, and by no check of a website.
    release = None
    if stage == PC:
        _this_pc()
    else:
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
            if stage == PC:
                _pc_session(cursor)
            else:
                site._session(cursor, release)
            site._schema()
        yield PC_SITE if stage == PC else release.app


def _number(but=None):
    # Drawn when asked. A pasted number can coincide with it. Never the number supplied as but.
    # It is never a year, because a purpose may name one.
    while (made := str(1000 + secrets.randbelow(9000))) == but or made[:2] in ("19", "20"):
        pass
    return made


def _cut_by_the_window(line):
    # A window on Linux or a Mac hands over at most 4,095 bytes of one line, and drops the rest without a word.
    return os.name == "posix" and sys.stdin.isatty() and len(line.encode("utf-8", "replace")) >= WINDOW_LINE


def _refused(words, cut, hidden=False):
    # Why these words cannot be recorded, or "" where they can.
    if hidden:
        return "The paste carried hidden marks. Nothing was recorded. Open a new Command Prompt window and paste again."
    if not words.strip():
        return "No purpose was given."
    if cut:
        return "One line is too long for this window, which may have dropped its end. Press Enter between its paragraphs."
    if len(words) > PURPOSE_LIMIT:
        return f"The purpose is {len(words)} characters long. It can have {PURPOSE_LIMIT}."
    return ""


def confirm(prompt, expected, refusal, *, strip=False, first=None):
    for attempt in range(3):
        answer = first if attempt == 0 and first is not None else input(prompt)
        if (answer.strip() if strip else answer) == expected:
            return
    raise site.Refusal(refusal)


def _uncertain(error):
    # PostgreSQL confirms transaction abort on serialization failure or deadlock.
    return (isinstance(error, (InterfaceError, OperationalError, KeyboardInterrupt))
            and getattr(error.__cause__, "sqlstate", None) not in ("40001", "40P01"))


@sensitive_variables()
def _secret(out, prompt):
    # Switch off terminal echo before describing or asking for the secret.
    old = None
    if termios is not None and sys.stdin.isatty() and sys.stderr.isatty():
        try:
            fd = sys.stdin.fileno()
            old = termios.tcgetattr(fd)
            mode = termios.tcgetattr(fd)
            mode[3] &= ~(termios.ECHO | termios.ICANON | termios.ECHONL)
            mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0
        except (OSError, ValueError, termios.error):
            old = None
    if old is None:
        out.write(UNSEEN)
        # getpass must not fall back to visible input if echo cannot be disabled.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(prompt)
    try:
        # A pending interrupt can arrive as soon as the driver changes the mode.
        termios.tcsetattr(fd, termios.TCSAFLUSH, mode)
        out.write(STARS)
        out.flush()
        sys.stderr.write(prompt)
        sys.stderr.flush()
        chars = []
        decoder = codecs.getincrementaldecoder(sys.stdin.encoding or "utf-8")()
        while True:
            byte = os.read(fd, 1)
            if not byte:
                raise EOFError
            for char in decoder.decode(byte):
                if char in "\r\n":
                    return "".join(chars)
                if char == "\x04":
                    raise EOFError
                if char in "\b\x7f":
                    if chars:
                        chars.pop()
                        sys.stderr.write("\b \b")
                elif char.isprintable() or char == "\t":
                    chars.append(char)
                    sys.stderr.write("*")
                else:
                    raise ValueError("Unsupported terminal input.")
                sys.stderr.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, old)
        sys.stderr.write("\n")
        sys.stderr.flush()


def _purpose(out):
    """Show the founder the exact purpose before asking for a separate confirmation."""
    end = _number()
    out.write(PURPOSE.format(end=end))
    # A refusal waits for END on its own line. The founder may be pasting, and the lines after this one are then still
    # waiting: the window's own shell would run them as commands (direction 382).
    lines, cut, hidden, line = [], False, False, input("Purpose: ")
    while True:
        # Each line is measured whole, the last one too, before anything is removed from it (finding 122).
        cut = cut or _cut_by_the_window(line)
        hidden = hidden or any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in line)
        if not line.rstrip().endswith(f"END {end}"):
            lines.append(line)
            if line.strip() == "END":
                out.write(END_IS_A_LINE.format(end=end))
            line = input()
            continue
        # An attached END may be pasted text or the founder finishing a paste without a final newline.
        # Only KEEP accepts the shorter reading. Otherwise preserve both the line and the next input.
        prefix = line.rstrip().removesuffix(f"END {end}")
        words = unicodedata.normalize("NFC", "\n".join(lines + ([prefix] if prefix.strip() else [])))
        reason = _refused(words, cut, hidden)
        if reason and not prefix.strip():
            raise site.Refusal(reason)
        if reason:
            out.write(STOPS_HERE.format(reason=reason, end=end))
            lines.append(line)
            line = input()
            continue
        keep = _number(but=end)
        out.write("The purpose, as it will be recorded:\n\n" + words + "\n")
        if prefix.strip():
            out.write(f"If END {end} belongs in the text, continue typing or type END {end} on its own line.")
        answer = input(f"If every word is there, type KEEP {keep} to record it: ")
        if answer.strip() == f"KEEP {keep}":
            return words
        if not prefix.strip():
            confirm(f"If every word is there, type KEEP {keep} to record it: ",
                    f"KEEP {keep}", "The purpose was not kept.", strip=True, first=answer)
            return words
        out.write(END_IN_A_WORD.format(end=end))
        lines.append(line)
        line = answer


@sensitive_variables("password", "code")
def prove(person, out):
    # Each attempt goes through the existing sign-in service; code misses keep its existing count.
    for attempt in range(3):
        password = _secret(out, "Founder's password: ")
        started = second_step.start_sign_in(person, password)
        del password
        if started:
            break
        if started.reason != "holder_or_password" or attempt == 2:
            raise site.Refusal(STOPPED.get(started.reason, "The founder could not be checked."))
        out.write("That password was not accepted. Try again.")
    while True:
        code = _secret(out, "Authenticator code (6 digits): ")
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
    record = confirmed_record(person) if active else None
    confirmed = record is not None and reserved_names.is_founders_address(record.verified_address)
    second = models.SecondStep.objects.filter(identity=person, sealed__isnull=False).exists()
    return [
        (active, f"The founder's account {username} is active." if active
         else f"The founder's account {username} is not active."),
        (confirmed, "The founder's email address is confirmed." if confirmed
         else "The founder's email address is not confirmed. It must be the one this site keeps for the founder."),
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
        raise site.Refusal(f"The invocation file for this site is missing or unreadable. {_review(stage)}") from None
    site._require(hashlib.sha256(data).hexdigest() == pin,
                  "The invocation's bytes do not match the pinned digest.", _review(stage))
    return scope, text


def _pinned_purpose(stage):
    entry = contract.SITE_PURPOSES.get(stage)
    if entry is None:
        if stage == PC:
            return None
        raise site.Refusal(f"No purpose for this site has been pinned. {_review(stage)}")
    name, pin = entry
    try:
        data = (INVOCATIONS / name).read_bytes()
        words = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise site.Refusal(f"The purpose file for this site is missing or unreadable. {_review(stage)}") from None
    site._require(hashlib.sha256(data).hexdigest() == pin,
                  "The purpose's bytes do not match the pinned digest.", _review(stage))
    return words


def _keep_pinned_purpose(out, words):
    out.write("The purpose, as it will be recorded:\n\n" + words)
    confirm("If every word is there, type KEEP to record it: ", "KEEP", "The purpose was not kept.")
    return words


def _examine(stage, app, founder):
    now = database_now()
    lines = [(True, "This is the Alpha on this PC, on its own disposable database, with this code's schema."
              if stage == PC else
              f"This is the live {stage} website, on its approved database, with this image's schema.")]
    terms = LearnerRegistrationService._latest_terms_version(effective_at=now, received_at=now)
    real = terms is not None and not terms.is_fixture
    lines.append((real, f"Platform terms {terms.version_label} are in force." if real
                  else "Only disposable test terms are in force. Real terms must be issued first." if terms
                  else "No platform terms are in force. Issue them first with issue_pc_terms." if stage == PC
                  else "No platform terms are in force. Issue them first with issue_platform_terms."))
    founded = models.RootGenesis.objects.exists() or models.LivingOrganism.objects.filter(platform_root=True).exists()
    lines.append((not founded, "INTEVIA's own organisation has not been founded here yet." if not founded
                  else "INTEVIA's own organisation already exists on this site. It cannot be founded twice."))
    kept = reserved_names.founder_address_is_set()
    lines.append((kept, "The founder's own email address is set on this site." if kept
                  else f"The founder's own email address is not set on this site. Set {reserved_names.FOUNDER_ADDRESS}. "
                       "Until then nobody can take the founder's username."))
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


def _receipt(stage, app, root, person, terms):
    return "\n".join([
        f"FOUNDED  stage={stage}  app={app}",
        f"Organisation {root.organism_id}",
        f"Founder {person.canonical_username}",
        "Offices " + ", ".join(contract.FOUNDER_OFFICES),
        "Successor: none named.",
        f"Terms version {terms.version_label}",
        # The time the founding was recorded at. Nothing is read again: the founding is already on the record.
        f"UTC {root.current_state_effective_at.isoformat()}",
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
        parser.add_argument("--stage", required=True, choices=["test", "production", PC])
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
        asked, root = False, None
        try:
            app, lines, person, terms, invocation = self._look(stage)
            missing = [text for ok, text in lines if not ok]
            if not found:
                if invocation is not None and stage != PC:
                    _pinned_purpose(stage)
                body = "\n".join((READY if ok else MISSING) + text for ok, text in lines)
                verdict = (f"NOT READY  stage={stage}  First missing: {missing[0]}" if missing
                           else f"READY  stage={stage}  Run --found to found INTEVIA's own organisation.")
                return f"{body}\n{verdict}\nNothing was written."
            if missing:
                raise site.Refusal(missing[0])
            scope, text = invocation
            pinned = _pinned_purpose(stage)
            self.stdout.write(text)
            confirm("Type ACCEPT to found INTEVIA's own organisation on this site under this invocation: ",
                    "ACCEPT", "The invocation was not accepted.")
            purpose = _purpose(self.stdout) if pinned is None else _keep_pinned_purpose(self.stdout, pinned)
            prove(person, self.stdout)
            command = root_genesis.ExistingAccountGenesisCommand(
                organism_uuid=uuid4(), scope=scope, founder_username=person.canonical_username,
                terms_version_uuid=terms.terms_version_uuid, request_reference=f"found_intevia:{stage}",
                idempotency_key=f"found_intevia:{stage}:{scope}"[:120],
                purpose=purpose, genesis_terms_accepted=True,
                instruction=text.encode("utf-8"))
            asked = True
            root = root_genesis.execute_for_existing_accounts(command)
            return _receipt(stage, app, root, person, terms)
        except root_genesis.GenesisRefused as refusal:
            raise CommandError(f"REFUSED. {refusal}") from None
        except (Exception, KeyboardInterrupt) as error:
            if root is not None or asked and _uncertain(error):
                # The service commits before it returns, so "Nothing was founded" could be untrue here. Any other
                # error is an answer from the service or the database, and the founding was rolled back.
                raise CommandError(
                    ("FOUNDED. INTEVIA's own organisation is on the record, and its receipt could not be written. "
                     if root is not None else
                     "NOT CONFIRMED. The founding stopped before its answer came back. It may be on the record. ")
                    + f"Before you try again, look at the record: run found_intevia --stage {stage} --check.") from None
            cause = (str(error).strip() if isinstance(error, site.Refusal)
                     else f"The command failed while working. {_review(stage)}")
            raise CommandError(f"REFUSED. {cause} {nothing}") from None
