"""Publish INTEVIA's six adopted help pages on a site, with the Founder Steward's own typed declaration."""
from django.core.management.base import BaseCommand, CommandError

from core import models
from core.management.commands.setup_alpha_trustee import library_drafts, scenario_id
from src.intevia.services import library_documents, library_document_reads, library_how_pages, root_publication
from core.root_publication_contract import DECLARATION_TEXT

NO_ORGANISATION = "INTEVIA's own organisation does not exist on this site."
NO_STEWARD = "INTEVIA's own organisation has no Founder Steward who can sign in on this site."
RELEASE_NOT_ACCEPTED = "The exact release was not confirmed."
NOT_ACCEPTED = "The standing declaration was not accepted."
ASK = "{name} must type ACCEPT to make this declaration: "


def stop(reason, next_step):
    return CommandError(f"The help pages command stopped. {reason} {next_step} "
                        "Pages already published stay published.")


class Command(BaseCommand):
    help = ("Publish the six adopted help pages under their fixed keys, in INTEVIA's own organisation. "
            "Confirm PUBLISH 699 every run and ACCEPT to the standing declaration the first time.")

    def handle(self, *args, **options):
        root = models.RootGenesis.objects.select_related("founder__credential").first()
        if root is None or not models.LivingOrganism.objects.filter(
                organism_id=root.organism_uuid, platform_root=True).exists():
            raise stop(NO_ORGANISATION, "This command founds no organisation. Found INTEVIA's own organisation first.")
        credential = getattr(root.founder, "credential", None)
        if credential is None or not credential.is_active:
            raise stop(NO_STEWARD, "Check the Founder Steward's account.")
        # Every source is checked against its pin before anything is asked or written.
        library_drafts(stop)  # Older approved bytes remain pinned as well.
        drafts = library_drafts(stop, pages=library_how_pages.RELEASE_PAGES)
        who = {"credential": credential, "organism_uuid": root.organism_uuid}
        try:
            plan = library_documents.guide_release(**who, drafts=drafts)
        except library_documents.DocumentRefused as error:
            raise stop(str(error), "No release was recorded. Check the adopted pages and root inventory.") from None
        self.stdout.write(f"INTEVIA root {root.organism_uuid} — release {library_how_pages.RELEASE}")
        for key, state, circle, version in plan:
            title, filename, pin = library_how_pages.RELEASE_PAGES[key]
            self.stdout.write(f"{title}: {key} | {filename} | SHA-256 {pin} | "
                              f"{state} | current version {version or 'none'} | "
                              f"{'Support Circle ' + str(circle) if circle else 'Organisation Library'}")
        try:
            answer = input("Founder Steward: type PUBLISH 699 to confirm these exact editions: ")
        except EOFError:
            answer = ""
        if answer != "PUBLISH 699":
            raise stop(RELEASE_NOT_ACCEPTED, "No release was recorded.")
        declared = models.RootPublicationDeclaration.objects.filter(
            living_organism__organism_id=root.organism_uuid).exists()
        if not declared:
            name = root.founder.display_name.strip() or credential.get_username()
            self.stdout.write(f"Standing declaration of {name}, "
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
        try:
            if not declared:
                root_publication.declare(**who, request_uuid=scenario_id("library-standing"),
                                         accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR")
            for key in library_how_pages.RELEASE_ORDER:
                preview = library_documents.guide_release(**who, drafts=drafts, key=key)
                receipt = library_documents.document(**who, root=True, action="publish", preview=preview,
                    accept=True, operation_uuid=library_how_pages.release_operation(key))
                number = library_document_reads.publication_number(receipt.version_id)
                self.stdout.write(f"{drafts[key].title}: {key} (publication {receipt.publication}; edition {number})")
        except (library_documents.DocumentRefused, root_publication.PublicationRefused) as error:
            raise stop(str(error), "Check the source and recorded editions before running the command again.") from None
        self.stdout.write(self.style.SUCCESS("The six help pages are published."))
