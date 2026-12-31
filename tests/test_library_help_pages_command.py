"""Witnesses for the exact approved Library editions and explicit release command."""
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import reverse

from core import glossary, models
from core.management.commands import publish_library_help_pages as command, setup_alpha_trustee as setup
from src.intevia.services import library_documents as documents, library_document_reads as reads
from src.intevia.services import library_how_pages as pages, root_circles, root_genesis
from tests import root_genesis_support


class GuideSourceTests(SimpleTestCase):
    def test_changed_adopted_source_refuses_all_drafts(self):
        """699-01. A changed source prevents the batch even being prepared."""
        with TemporaryDirectory() as path:
            directory = Path(path)
            for _, filename, _ in pages.RELEASE_PAGES.values():
                (directory / filename).write_bytes((setup.LIBRARY_DIRECTORY / filename).read_bytes())
            last = directory / pages.RELEASE_PAGES[pages.GLOSSARY][1]
            last.write_bytes(last.read_bytes() + b"\n")
            with patch.object(setup, "LIBRARY_DIRECTORY", directory):
                with self.assertRaisesMessage(CommandError, "differs from its issued bytes"):
                    setup.library_drafts(command.stop, pages=pages.RELEASE_PAGES)

    def test_exact_catalogue_pins_and_relative_links(self):
        """699-02. Each approved source pin and relative navigation destination resolves."""
        for catalogue in (pages.PAGES, pages.RELEASE_PAGES):
            for _, filename, pin in catalogue.values():
                self.assertEqual(sha256((setup.LIBRARY_DIRECTORY / filename).read_bytes()).hexdigest(), pin)
        for key, links in pages.LINKS.items():
            source = (setup.LIBRARY_DIRECTORY / pages.RELEASE_PAGES[key][1]).read_text()
            result = pages.index_links(key, source)
            for path, target in links.items():
                self.assertTrue((setup.LIBRARY_DIRECTORY / path).is_file())
                self.assertIn(f"]({path})", source)
                self.assertIn(f"]({reverse('library_document', args=[target])})", result)

    def test_public_request_words_distinguish_intake_from_display(self):
        """701. The two guides must not promise new requests during the slowdown."""
        expected = ("Where INTEVIA is accepting new requests for public reading, "
                    "a subscribing organisation can ask for a document to be made public.")
        for key in (pages.INDEX, pages.LIBRARY):
            content = (setup.LIBRARY_DIRECTORY / pages.RELEASE_PAGES[key][1]).read_bytes().decode()
            self.assertIn(expected, content)
            self.assertNotIn("Where INTEVIA has opened public reading", content)

    def test_guide_words_do_not_promise_access_to_taken_back_documents(self):
        """701. Publication alone is not current public permission."""
        content = (setup.LIBRARY_DIRECTORY / pages.RELEASE_PAGES[pages.LIBRARY][1]).read_bytes().decode()
        self.assertIn("A document may also be public.", content)
        self.assertIn("Signing in is not necessary to read guides that are public.", content)
        self.assertNotIn("INTEVIA's own published guides are public", content)

    def test_old_index_retains_link_rendering(self):
        """699-03. The original pinned index still resolves its original three links."""
        source = (setup.LIBRARY_DIRECTORY / pages.PAGES[pages.INDEX][1]).read_bytes().decode()
        contents = pages.index_links(pages.INDEX, source)
        for key in (pages.LIBRARY, pages.SCRIPTS, pages.TWO_FACTOR):
            self.assertIn(reverse("library_document", args=[key]), contents)

    def test_other_content_has_no_guide_translation(self):
        """699-04. A different key or different source is not an approved guide."""
        source = (setup.LIBRARY_DIRECTORY / pages.RELEASE_PAGES[pages.INDEX][1]).read_text()
        for key, text in ((uuid4(), source), (pages.INDEX, source + "\n")):
            self.assertEqual(pages.index_links(key, text), text)

    def test_fingerprint_exact_definition(self):
        """699-05. Both glossary surfaces carry the exact approved definition."""
        expected = ("A fingerprint is a value calculated from a record that helps INTEVIA check whether the record has changed. "
                    "Where there is a public list holding that fingerprint, INTEVIA can also compare with the earlier list. "
                    "A match does not tell you whether the words were true when they were recorded.")
        entry, = [row for row in glossary.ENTRIES if row.anchor == "fingerprint"]
        self.assertEqual(entry.text, expected)
        self.assertIn(expected, (setup.LIBRARY_DIRECTORY.parent / "public/GLOSSARY.md").read_text())
        public = (setup.LIBRARY_DIRECTORY / pages.RELEASE_PAGES[pages.GLOSSARY][1]).read_text()
        for sentence in expected.split(". "):
            self.assertIn(sentence, public)


class LibraryHelpPagesCommandTests(TransactionTestCase):
    def run_command(self, typed):
        out = StringIO()
        with patch("builtins.input", side_effect=typed) as asked:
            call_command("publish_library_help_pages", stdout=out)
        return out.getvalue(), asked.call_count

    def root(self, *, inventory=True):
        lo = root_genesis.execute(root_genesis_support.command())
        root = models.RootGenesis.objects.get(organism_uuid=lo.organism_id)
        root_genesis_support.prepare_root_beta(lo, root.founder)
        if inventory:
            root_circles.birth_inventory(credential=root.founder.credential, organism_uuid=lo.organism_id,
                                         request_uuid=uuid4())
        return root

    def test_missing_circle_inventory_stops_before_writes(self):
        """699-06. A missing root or required Circle inventory prevents the release."""
        with self.assertRaisesMessage(CommandError, command.NO_ORGANISATION):
            self.run_command(AssertionError("No confirmation without a root."))
        self.root(inventory=False)
        with self.assertRaises(CommandError):
            self.run_command(AssertionError("No confirmation without the inventory."))
        self.assertFalse(models.RootPublicationDeclaration.objects.exists())
        self.assertFalse(models.LibraryDocument.objects.exists())

    def test_confirmation_required(self):
        """699-07. No release or declaration is written without both necessary confirmations."""
        self.root()
        with self.assertRaisesMessage(CommandError, command.RELEASE_NOT_ACCEPTED):
            self.run_command(["later"])
        with self.assertRaisesMessage(CommandError, command.NOT_ACCEPTED):
            self.run_command(["PUBLISH 699", "later"])
        self.assertFalse(models.RootPublicationDeclaration.objects.exists())
        self.assertFalse(models.LibraryDocument.objects.exists())

    def test_fresh_release_and_replay(self):
        """699-08. A fresh approved release yields exactly six public first editions, unchanged on replay."""
        root = self.root()
        first, asked = self.run_command(["PUBLISH 699", "ACCEPT"])
        self.assertEqual(asked, 2)
        self.assertEqual(models.RootPublicationDeclaration.objects.get().actor_id, root.founder_id)
        self.assertEqual(set(models.LibraryDocument.objects.values_list("document_key", flat=True)),
                         set(pages.RELEASE_PAGES))
        for key, (title, filename, pin) in pages.RELEASE_PAGES.items():
            row = reads.read_document(document_key=key)
            self.assertEqual((row["title"], row["version_number"], row["audience"]), (title, 1, "Public"))
            self.assertEqual(sha256(row["content"].encode()).hexdigest(), pin)
            self.assertIn(f"{title}: {key} (publication ", first)
        # The normal reader, not the source mapper alone, admits the linked editions.
        for key, links in pages.LINKS.items():
            response = self.client.get(reverse("library_document", args=[key]))
            self.assertEqual(response.status_code, 200)
            for target in links.values():
                self.assertContains(response, f'href="{reverse("library_document", args=[target])}"')
        before = list(models.LibraryPublicRelease.objects.order_by("pk").values_list("pk", "version_id"))
        again, asked = self.run_command(["PUBLISH 699"])
        self.assertEqual(asked, 1)
        self.assertEqual(models.LibraryDocumentVersion.objects.count(), 6)
        self.assertEqual(before, list(models.LibraryPublicRelease.objects.order_by("pk").values_list("pk", "version_id")))
        self.assertEqual([line for line in first.splitlines() if "(publication " in line],
                         [line for line in again.splitlines() if "(publication " in line])

    def test_support_documents_have_the_recorded_circle_home(self):
        """699-09. Only the new two documents have the root inventory's actual Support Circle home."""
        root = self.root()
        self.run_command(["PUBLISH 699", "ACCEPT"])
        batch = models.RootCircleBatch.objects.get(living_organism__organism_id=root.organism_uuid)
        support = next(item["circle_uuid"] for item in batch.circles if item["name"] == "INTEVIA Support")
        for item in models.LibraryDocument.objects.select_related("owning_circle"):
            self.assertEqual(str(item.owning_circle.circle_uuid) if item.owning_circle else None,
                             support if item.document_key in pages.SUPPORT_PAGES else None)

        for key in pages.SUPPORT_PAGES:
            for route, args in (("library_document", [key]), ("library_public_document", [key, 1])):
                with self.subTest(key=key, route=route):
                    response = self.client.get(reverse(route, args=args))
                    self.assertContains(response, "<dt>Circle</dt>")
                    self.assertContains(response, "<dt>Added by</dt>")

    def test_earlier_editions_keep_their_addresses(self):
        """699-10. Publishing successors preserves the earlier exact public editions at their old addresses."""
        root = self.root()
        setup.publish_library_pages(root, setup.library_drafts(), declare=True)
        self.run_command(["PUBLISH 699"])
        for key, (_, _, pin) in pages.PAGES.items():
            old = reads.read_document(document_key=key, version_number=1)
            latest = reads.read_document(document_key=key)
            self.assertEqual(sha256(old["content"].encode()).hexdigest(), pin)
            self.assertEqual(latest["version_number"], 2)
            self.assertEqual(sha256(latest["content"].encode()).hexdigest(), pages.RELEASE_PAGES[key][2])
        self.assertEqual(models.LibraryDocumentVersion.objects.count(), 10)

    def test_interrupted_release_resumes_the_same_draft(self):
        """699-11. A saved approved draft after an interruption is published once on retry."""
        self.root()
        publish = documents.document
        def interrupt(**kwargs):
            if kwargs["action"] == "publish" and kwargs["preview"].document_key == pages.SCRIPTS:
                raise documents.DocumentRefused("TEST", "Interrupted")
            return publish(**kwargs)
        with patch.object(documents, "document", side_effect=interrupt):
            with self.assertRaises(CommandError):
                self.run_command(["PUBLISH 699", "ACCEPT"])
        saved = models.LibraryDocument.objects.get(document_key=pages.SCRIPTS).resource.current_version_id
        self.run_command(["PUBLISH 699"])
        self.assertEqual(models.LibraryDocument.objects.get(document_key=pages.SCRIPTS).resource.current_version_id, saved)
        self.assertEqual(models.LibraryDocumentVersion.objects.count(), 6)

    def test_unrelated_draft_is_not_overwritten(self):
        """699-12. A human-added successor draft prevents the whole approved batch."""
        root = self.root()
        setup.publish_library_pages(root, setup.library_drafts(), declare=True)
        doc = models.LibraryDocument.objects.get(document_key=pages.INDEX)
        who = dict(root=True, credential=root.founder.credential, organism_uuid=root.organism_uuid)
        draft = replace(setup.library_drafts()[pages.INDEX], content="Fictional additional draft")
        saved = documents.document(**who, action="add", draft=draft, document_key=doc.document_key,
                                   version_id=doc.resource.current_version_id)
        with self.assertRaises(CommandError):
            self.run_command(AssertionError("Preflight must refuse before asking."))
        self.assertEqual(models.LibraryDocument.objects.get(document_key=pages.INDEX).resource.current_version_id,
                         saved.version_id)
        self.assertEqual(models.LibraryDocumentVersion.objects.count(), 5)
