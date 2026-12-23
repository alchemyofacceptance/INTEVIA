"""The command that publishes INTEVIA's adopted help pages on a site with no disposable database name."""
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase

from core import models
from core.management.commands import publish_library_help_pages as command
from src.intevia.services import library_how_pages, root_genesis
from tests import root_genesis_support


class LibraryHelpPagesCommandTests(TransactionTestCase):
    def run_command(self, typed):
        out = StringIO()
        with patch("builtins.input", side_effect=typed) as asked:
            call_command("publish_library_help_pages", stdout=out)
        return out.getvalue(), asked.call_count

    def test_the_founder_stewards_typed_acceptance_publishes_the_four_pages_once(self):
        """It refuses with no root organisation and without the typed word, publishes four pages, and reruns safely."""
        with self.assertRaisesMessage(CommandError, command.NO_ORGANISATION):
            self.run_command(AssertionError("Nothing is asked where INTEVIA's own organisation does not exist."))
        root = root_genesis.execute(root_genesis_support.command())
        with self.assertRaisesMessage(CommandError, command.NOT_ACCEPTED):
            self.run_command(["accept"])
        self.assertFalse(models.RootPublicationDeclaration.objects.exists())
        self.assertFalse(models.LibraryDocument.objects.exists())

        first, asked = self.run_command(["ACCEPT"])
        self.assertEqual(asked, 1)
        self.assertIn("I declare, as Human Governor and INTEVIA_FOUNDER_STEWARD", first)
        declaration = models.RootPublicationDeclaration.objects.get()
        self.assertEqual(declaration.actor_id, root.founder_identity.pk)
        self.assertEqual(set(models.LibraryDocument.objects.values_list("document_key", flat=True)),
                         set(library_how_pages.PAGES))
        for key, (title, _, _) in library_how_pages.PAGES.items():
            self.assertIn(f"{title}: {key} (publication ", first)

        again, asked = self.run_command(AssertionError("A recorded declaration is not asked for again."))
        self.assertEqual(asked, 0)
        self.assertIn("The standing declaration is already recorded.", again)
        receipts = [line for line in first.splitlines() if "(publication " in line]
        self.assertEqual([line for line in again.splitlines() if "(publication " in line], receipts)
        self.assertEqual(len(receipts), 4)
        self.assertEqual(models.RootPublicationDeclaration.objects.get().pk, declaration.pk)
        self.assertEqual(models.LibraryDocument.objects.count(), 4)
        self.assertEqual(models.LibraryDocumentVersion.objects.count(), 4)
