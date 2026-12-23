"""Publish INTEVIA's four adopted help pages on a site, with the Founder Steward's own typed declaration."""
from django.core.management.base import BaseCommand, CommandError

from core import models
from core.management.commands.setup_alpha_trustee import library_drafts, publish_library_pages
from core.root_publication_contract import DECLARATION_TEXT

NO_ORGANISATION = "INTEVIA's own organisation does not exist on this site."
NO_STEWARD = "INTEVIA's own organisation has no Founder Steward who can sign in on this site."
NOT_ACCEPTED = "The standing declaration was not accepted."
ASK = "{name} must type ACCEPT to make this declaration: "


def stop(reason, next_step):
    return CommandError(f"The help pages command stopped. {reason} {next_step} "
                        "Pages already published stay published.")


class Command(BaseCommand):
    help = ("Publish the four adopted help pages under their fixed keys, in INTEVIA's own organisation. "
            "The Founder Steward types ACCEPT to the standing declaration the first time. Safe to run again.")

    def handle(self, *args, **options):
        root = models.RootGenesis.objects.select_related("founder__credential").first()
        if root is None or not models.LivingOrganism.objects.filter(
                organism_id=root.organism_uuid, platform_root=True).exists():
            raise stop(NO_ORGANISATION, "This command founds no organisation. Found INTEVIA's own organisation first.")
        credential = getattr(root.founder, "credential", None)
        if credential is None or not credential.is_active:
            raise stop(NO_STEWARD, "Check the Founder Steward's account.")
        # Every source is checked against its pin before anything is asked or written.
        drafts = library_drafts(stop)
        declared = models.RootPublicationDeclaration.objects.filter(
            living_organism__organism_id=root.organism_uuid).exists()
        if not declared:
            name = root.founder.display_name.strip() or credential.get_username()
            self.stdout.write(f"Standing declaration of {name} ({credential.get_username()}), "
                              "Founder Steward of INTEVIA's own organisation:")
            self.stdout.write("")
            self.stdout.write(DECLARATION_TEXT)
            self.stdout.write("")
            try:
                answer = input(ASK.format(name=name))
            except EOFError:
                answer = ""
            if answer != "ACCEPT":
                raise stop(NOT_ACCEPTED, "Nothing was recorded or published. Run the command again "
                                         "when the Founder Steward is ready to type ACCEPT.")
        else:
            self.stdout.write("The standing declaration is already recorded. It is not asked again.")
        for receipt in publish_library_pages(root, drafts, declare=not declared, stop=stop):
            self.stdout.write(receipt)
        self.stdout.write(self.style.SUCCESS("The four help pages are published."))
