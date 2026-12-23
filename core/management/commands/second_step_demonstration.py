"""Demonstration accounts and two-factor authentication. See core/accounts/second_step/demonstration.py.

  enrol            on a disposable database, turn it on for each Organisation Coordinator who has it off
  sheet            print the setup key and address of each demonstration account, for an authenticator app
  code <username>  print the current code of one demonstration account
  check            for a release: refuse if any account on this site holds a demonstration secret
"""
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from core.accounts.second_step import demonstration
from core.accounts.second_step.setup import grouped
from core.identity import canonical_username_v1
from core.models import Identity

NO_KEY = ("INTEVIA_SECOND_STEP_KEY is not set, or is not in version:lowercase-hex form. "
          "Set it for this server first. Nothing has changed.")


class Command(BaseCommand):
    help = "Two-factor authentication for demonstration accounts: enrol, sheet, code, check."

    def add_arguments(self, parser):
        parser.add_argument("part", choices=["enrol", "sheet", "code", "check"])
        parser.add_argument("username", nargs="?")

    def handle(self, *args, **options):
        part = options["part"]
        try:
            if part == "enrol":
                done = demonstration.enrol_coordinators()
                if not done:
                    self.stdout.write("No Organisation Coordinator needed it. Nothing has changed.")
                self._unrecorded()
                for name in done:
                    self.stdout.write("Two-factor authentication is on for demonstration account " + name)
            elif part == "sheet":
                people = demonstration.holders()
                if not people:
                    self.stdout.write("No account here holds a demonstration secret. Run enrol first.")
                for person in people:
                    name = person.credential.get_username()
                    self.stdout.write(name)
                    # The secret's own name: a renamed demonstration account still holds the old name's secret.
                    secret_name = demonstration.public_name(person)
                    self.stdout.write("  Setup key: " + grouped(demonstration.setup_key(secret_name)))
                    self.stdout.write("  Address:   " + demonstration.address(secret_name))
            elif part == "code":
                self.stdout.write(demonstration.current_code(self._person(options["username"])))
            else:
                names = [person.credential.get_username() for person in demonstration.holders()]
                if names:
                    raise CommandError(
                        f"{len(names)} account(s) on this site hold a public demonstration secret: "
                        + ", ".join(names) + ". Do not release. Remove them or reset their two-factor authentication.")
                self.stdout.write("No account on this site holds a demonstration secret.")
                self._unrecorded()
        except demonstration.Refused as error:
            raise CommandError(str(error)) from None
        except ImproperlyConfigured:
            raise CommandError(NO_KEY) from None

    def _unrecorded(self):
        count = demonstration.unrecorded()
        if count:
            self.stdout.write(f"{count} account(s) here have a demonstration username and no record of being made "
                              "by a set-up command. They are never given a demonstration secret.")

    def _person(self, username):
        try:
            name = canonical_username_v1(username or "")
        except Exception:  # a name the site would never accept names nobody
            name = None
        person = name and Identity.objects.select_related("credential").filter(canonical_username=name).first()
        if not person:
            raise CommandError("No person has that username. No code is shown.")
        return person
