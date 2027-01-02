"""Check which of INTEVIA's inherited laws are in force on this website, or enter them as the Founder Steward."""

from django.core.management.base import BaseCommand, CommandError

from core import models
from core.management.commands import found_intevia as founding, issue_platform_terms as site
from src.intevia.services import charter_entry, inherited_laws as laws

USAGE = ("Invalid options. Use --stage test, --stage production or --stage pc, and exactly one of --check or "
         "--enter.")
NOT_FOUNDED = ("INTEVIA's own organisation is not founded on this site. Found it first with found_intevia; "
               "only its Founder Steward can enter the inherited laws.")
CHARTER_NAMES = {"FREE_WILL_CHARTER.md": "Free Will Charter",
                 "CARE_CONSTITUTIONAL_CHARTER.md": "CARE Constitutional Charter"}
IN_FORCE, ABSENT = "IN FORCE      ", "NOT IN FORCE  "


def _examine():
    lo = laws.root()
    if lo is None:
        raise site.Refusal(NOT_FOUNDED)
    person = models.Identity.objects.select_related("credential").get(pk=lo.founder_identity_id)
    now = {law["resource"]: law for law in laws.inherited(lo)}
    lines, missing = [], []
    for charter in charter_entry.CHARTERS:
        name, law = CHARTER_NAMES[charter.filename], now.get(charter.resource)
        if law is None:
            lines.append(f"{ABSENT}{name}. Its ratified text has SHA-256 (64) {charter.digest}")
            missing.append(name)
        else:
            same = "" if law["digest"] == charter.digest else "  THIS IS NOT THE RATIFIED TEXT."
            lines.append(f"{IN_FORCE}{name}, version {law['version']}, SHA-256 (64) {law['digest']}{same}")
    minimums = [law for law in now.values() if law["sets_minimum"]]
    for law in minimums:
        lines.append(f"{IN_FORCE}Board minimum law: {law['resource']}, version {law['version']}, "
                     f"SHA-256 (64) {law['digest']}")
    if not minimums:
        slot = laws.PLATFORM_MINIMUM
        lines.append(f"{ABSENT}Board minimum of three. " + (
            laws.NOT_APPROVED if slot is None else f"Its approved text has SHA-256 (64) {slot.digest}"))
        missing.append("Board minimum of three")
    if len(minimums) > 1:
        lines.append("PROBLEM       More than one inherited law sets a Board minimum. The Board rule reads this as "
                     "invalid for every organisation.")
    sample = laws.board_rule_sample()
    if sample is None:
        lines.append("No organisation exists here besides INTEVIA's own, so the Board rule was not read for one.")
    else:
        minimum, problem = sample
        lines.append(f"The Board rule, read for one organisation: its own minimum is {minimum or 'not set'}; "
                     + (f"it reports the problem {problem}." if problem else "it reports no problem."))
    office = laws.founder_office(lo, person)
    return lo, person, office, lines, missing


def _adoptions():
    return models.OrganismCommandReceipt.objects.filter(action="ADOPT_LAW").count()


class Command(BaseCommand):
    help = "Check INTEVIA's inherited laws on this website, or enter them as the Founder Steward."
    requires_system_checks = []

    def create_parser(self, prog_name, subcommand, **kwargs):
        parser = super().create_parser(prog_name, subcommand, allow_abbrev=False, **kwargs)
        report = parser.error
        parser.error = lambda message: report("REFUSED. Nothing was read or written. " + USAGE)
        return parser

    def add_arguments(self, parser):
        parser.add_argument("--stage", required=True, choices=["test", "production", founding.PC])
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--check", action="store_true", help="Read which inherited laws are in force. Writes nothing.")
        action.add_argument("--enter", action="store_true", help="Enter them, as the Founder Steward.")

    def _look(self, stage):
        with founding.reading(stage):
            return _examine()

    def handle(self, *args, **options):
        stage, enter = options["stage"], options["enter"]
        nothing = "Nothing was entered." if enter else "Nothing was written."
        acting = False
        try:
            lo, person, office, lines, missing = self._look(stage)
            if not enter:
                verdict = ("Every inherited law is in force." if not missing
                           else "Not yet in force: " + ", ".join(missing) + ".")
                return "\n".join([*lines, verdict, "Nothing was written."])
            site._require(office is not None, "The Founder Steward's office is not in effect on this site.",
                          "Only the effective Founder Steward can enter the inherited laws.")
            self.stdout.write("\n".join(lines))
            founding.confirm("Type ACCEPT to enter INTEVIA's inherited laws on this site as its Founder Steward: ",
                             "ACCEPT", "The entry was not accepted.")
            founding.prove(person, self.stdout)
            entered = []
            acting = True
            before = _adoptions()
            acts = laws.enter_charters(person.credential, lo)
            held = f"Both charters, as platform law and as INTEVIA's own: {len(acts)} adoptions on the record."
            entered.append(f"ENTERED  {held}" if _adoptions() > before else f"ALREADY ENTERED  {held} Nothing was written.")
            try:
                before = _adoptions()
                laws.adopt_minimum(person.credential, lo)
                entered.append("ENTERED  Board minimum of three, as one platform law." if _adoptions() > before
                               else "ALREADY ENTERED  Board minimum of three, as one platform law. Nothing was written.")
            except laws.InheritedLawRefused as refusal:
                # The charters stand. The minimum waits for its own cause to be put right.
                entered.append(f"NOT ADOPTED  Board minimum of three. {refusal}")
            _, _, _, after, _ = self._look(stage)
            return "\n".join([*entered, *after])
        except (laws.InheritedLawRefused, charter_entry.CharterEntryRefused) as refusal:
            raise CommandError(f"REFUSED. {refusal} Run --check to see what is in force.") from None
        except (Exception, KeyboardInterrupt) as error:
            cause = (str(error).strip() if isinstance(error, site.Refusal)
                     else f"The command failed while working. {site._review(stage)}")
            if acting:
                # The entry had begun. Never say nothing was entered.
                nothing = "Something may have been entered. Run --check to see what is in force."
            raise CommandError(f"REFUSED. {cause} {nothing}") from None
