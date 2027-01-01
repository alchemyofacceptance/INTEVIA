"""Check what opening INTEVIA's own ten Circles on this website, or on the Alpha on one PC, needs, or open them, once, by its Founder and Steward."""

from uuid import uuid5

from django.core.management.base import BaseCommand, CommandError

from core import models
from core.management.commands import found_intevia as founding
from core.management.commands import issue_platform_terms as site
from src.intevia.services import circle_commands, root_circles

USAGE = ("Invalid options. Use --stage test, --stage production or --stage pc, exactly one of --check or --open, "
         "and --founder USERNAME.")
READY, MISSING = founding.READY, founding.MISSING


def key(root):
    # One key for one organisation, so a second run asks for the same opening and is given the first receipt.
    return uuid5(root.organism_id, "open_intevia_circles")


def open_circles(person, root):
    """Open INTEVIA's ten Circles with this person as the first Circle Coordinator of each. A second call opens no more."""
    done = models.RootCircleBatch.objects.filter(living_organism=root).first()
    if done is not None:
        return done
    return root_circles.birth_inventory(credential=person.credential, organism_uuid=root.organism_id,
                                        request_uuid=key(root))


def _examine(stage, founder):
    lines = [(True, "This is the Alpha on this PC, on its own disposable database, with this code's schema."
              if stage == founding.PC else
              f"This is the live {stage} website, on its approved database, with this image's schema.")]
    root = models.LivingOrganism.objects.filter(platform_root=True).first()
    lines.append((root is not None, "INTEVIA's own organisation is founded here." if root
                  else "INTEVIA's own organisation is not founded here yet. Found it first with found_intevia."))
    account, person = founding._account(founder)
    lines += account
    steward = bool(root and person and models.RootGenesis.objects.filter(
        organism_uuid=root.organism_id, founder=person).exists())
    lines.append((steward, "This account is its Founder and Steward." if steward
                  else "This account is not the Founder and Steward of INTEVIA's own organisation."))
    born = bool(root and models.LivingOrganismEvent.objects.filter(living_organism=root, action="BIRTHING").exists())
    lines.append((born, "INTEVIA's own organisation is born." if born
                  else "INTEVIA's own organisation is founded and not born yet. Its Circles open after Birth."))
    done = models.RootCircleBatch.objects.filter(living_organism=root).first() if root else None
    return lines, person, root, done


def _names():
    return "\n".join(f"  {number}. {name}" for number, (name, _) in enumerate(root_circles.INVENTORY, 1))


def _receipt(stage, app, root, person, receipt, fresh):
    return "\n".join([
        f"{'OPENED' if fresh else 'ALREADY OPEN'}  stage={stage}  app={app}",
        f"Organisation {root.organism_id}",
        f"Founder and first Circle Coordinator of each {person.canonical_username if person else ''}".rstrip(),
        "Circles:", *(f"  {number}. {entry['name']}" for number, entry in enumerate(receipt.circles, 1)),
        f"Recorded UTC {receipt.effective_at.isoformat()}",
        "Nothing was written by this run." if not fresh else "A second run changes nothing.",
    ])


class Command(BaseCommand):
    help = "Check what opening INTEVIA's own ten Circles needs, or open them once, by the Founder and Steward."
    requires_system_checks = []

    def create_parser(self, prog_name, subcommand, **kwargs):
        parser = super().create_parser(prog_name, subcommand, allow_abbrev=False, **kwargs)
        report = parser.error
        parser.error = lambda message: report("REFUSED. Nothing was read or written. " + USAGE)
        return parser

    def add_arguments(self, parser):
        parser.add_argument("--stage", required=True, choices=["test", "production", founding.PC])
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--check", action="store_true", help="Read what the opening needs. Writes nothing.")
        action.add_argument("--open", action="store_true", help="Open the ten Circles, once.")
        parser.add_argument("--founder", default="")

    def handle(self, *args, **options):
        stage, opening = options["stage"], options["open"]
        nothing = "Nothing was opened." if opening else "Nothing was written."
        asked, done = False, None
        try:
            with founding.reading(stage) as app:
                lines, person, root, done = _examine(stage, options["founder"].strip())
            if done is not None:
                # Said before anything else: the Circles are there, and this run leaves them as they are.
                return _receipt(stage, app, root, person, done, False)
            missing = [text for ok, text in lines if not ok]
            will = ("It opens these ten Circles, with the founder as the first Circle Coordinator of each:\n"
                    + _names())
            if not opening:
                body = "\n".join((READY if ok else MISSING) + text for ok, text in lines)
                verdict = (f"NOT READY  stage={stage}  First missing: {missing[0]}" if missing
                           else f"READY  stage={stage}  Run --open to open INTEVIA's own Circles.\n{will}")
                return f"{body}\n{verdict}\nNothing was written."
            if missing:
                raise site.Refusal(missing[0])
            self.stdout.write(will)
            founding.confirm("Type OPEN to open INTEVIA's own ten Circles on this site: ",
                             "OPEN", "The opening was not accepted.")
            founding.prove(person, self.stdout)
            asked = True
            done = open_circles(person, root)
            return _receipt(stage, app, root, person, done, True)
        except circle_commands.CircleAccessRefused as refusal:
            raise CommandError(f"REFUSED. {refusal} {nothing}") from None
        except (Exception, KeyboardInterrupt) as error:
            if done is not None or asked and founding._uncertain(error):
                status = "OPENED. The ten Circles are on the record." if done is not None else "NOT CONFIRMED."
                raise CommandError(f"{status} The receipt was interrupted. Run --check to see the record.") from None
            cause = (str(error).strip() if isinstance(error, site.Refusal)
                     else "You stopped the command." if isinstance(error, KeyboardInterrupt)
                     else f"The command failed while working. {founding._review(stage)}")
            raise CommandError(f"REFUSED. {cause} {nothing}") from None
