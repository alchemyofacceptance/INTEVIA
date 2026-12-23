"""Protect personal Reading List access, explicit actions and unchanged public reading."""

from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, reading_list_pages
from src.intevia.services import organism_membership_service as memberships
from src.intevia.services import personal_library as commands
from src.intevia.services import root_genesis, root_publication
from tests import cq_authority_support, s015_0021_support as support, test_c1b_departure
from tests import root_genesis_support
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as library
from tests.test_personal_library_records import published_source, request_for
from tests.test_uc1_office_page import signed_in


def _add(saved, address="latest"):
    return dict(document=str(saved.document_key), publication=str(saved.version_number), address=address)


class ReadingListPageTests(TransactionTestCase):
    def test_document_actions(self):
        """U6-PAGE-01. Only explicit Add changes the list, preserves the address and survives a retry."""
        org, person, first, _ = published_source()
        client = signed_in(person)
        latest = reverse("library_document", args=[first.document_key])
        exact = reverse("library_document_version", args=[first.document_key, 1])
        add = reverse("reading_list_add")
        for url in (latest, exact):
            response = client.get(url)
            for target in (add, reverse("study_note_write", args=[first.document_key, 1]),
                           reverse("document_study_notes", args=[first.document_key])):
                self.assertContains(response, target, msg_prefix="Actions must use this document and publication.")
            self.assertEqual(client.head(url).content, b"", "Document HEAD must return no body.")
        for method in (client.get, client.head):
            self.assertEqual(method(add).status_code, 405, "A safe method cannot add a document.")
        self.assertFalse(models.ReadingListEntry.objects.exists(), "Reading alone must leave no personal entry.")
        for address, url in (("latest", latest), ("exact", exact)):
            response = client.post(add, _add(first, address))
            self.assertEqual(response["Location"], url + "#reading-result", "Stay at the initiating address.")
            counts = models.LibraryDocumentViewCount.objects.filter(document__document_key=first.document_key)
            before = counts.get().views
            result = client.get(url)
            self.assertEqual(counts.get().views, before, "The return from Add is not a reading.")
            self.assertContains(result, "Added to your Reading List.", msg_prefix="Confirm the completed addition.")
            self.assertContains(result, reverse("my_reading_list"), msg_prefix="Link to the personal destination.")
            again = client.get(url)
            self.assertEqual(counts.get().views, before + 1, "The next ordinary GET still counts.")
            self.assertNotContains(again, "Added to your Reading List.", msg_prefix="Do not repeat an old result.")
            self.assertContains(again, "This document is on your Reading List.", msg_prefix="Keep showing the saved state.")
            self.assertNotContains(again, "Add to my Reading List", msg_prefix="Do not offer duplicate additions.")
        entry = models.ReadingListEntry.objects.get()
        self.assertEqual((entry.owner_id, entry.status, entry.added_version_id), (person.pk, "NOT_STARTED", first.version_id),
                         "Both posts must leave one unchanged personal entry.")
        self.assertContains(signed_in(laws.add_member(org)).get(latest), "Add to my Reading List",
                            msg_prefix="The same publication must show another reader their own state.")

    def test_personal_bottom_bar(self):
        """C1-929 captures AA and X. Personal Library pages show the bottom bar; Library opens the member's Library."""
        org, person, first, source = published_source()
        client = signed_in(person)
        entry = reverse("library_entry")
        key = commands.add_to_list(request_for(person), **source)
        invalid = client.post(reverse("reading_status", args=[key]), {"status": "NOT_A_STATUS"})
        self.assertEqual(invalid.status_code, 400, "An invalid status renders the list again.")
        for url, response in ((reverse("my_reading_list"), None), (reverse("my_study_notes"), None),
                              (reverse("document_study_notes", args=[first.document_key]), None),
                              ("invalid status", invalid)):
            with self.subTest(url=url):
                html = (response or client.get(url)).content.decode()
                self.assertIn('<nav class="domain-nav" aria-label="Domains">', html,
                              "Show the bottom bar on personal pages.")
                self.assertIn(f'<a class="domain-item" href="{entry}">', html, "Library opens the member's Library.")
                self.assertIn(f'<a class="nav-item" href="{reverse("f0-you")}" aria-current="page">', html,
                              "Personal Library pages sit under You.")
                self.assertIn(f'<a class="domain-item" href="{reverse("education_home")}">', html,
                              "Education opens the member's Education (unit 7); the others behave as on the You page.")
        self.assertRedirects(client.get(entry), reverse("organisation_library", args=[org.organism_id]),
                             fetch_redirect_response=False)
        css = (Path(__file__).resolve().parents[1] / "core/static/core/f0.css").read_text(encoding="utf-8")
        for rule, why in (('[tabindex="-1"]:not(a,button,input,select,textarea,summary):focus{outline:none}',
                           "Page-focused headings and notices draw no outline; controls keep their ring (capture U)."),
                          (":is(.card,.notice)>.button-row.removal-row:last-child{margin-block:var(--space-xl) 0}",
                           "The red removal keeps its wider gap inside a card (capture Y2).")):
            self.assertIn(rule, css, why)

    def test_public_document(self):
        """U6-PAGE-02. Public opens keep the anonymous count without exposing or creating personal actions."""
        root = root_genesis.execute(root_genesis_support.command())
        founder = root.founder_identity
        root_publication.declare(credential=founder.credential, organism_uuid=root.organism_id,
                                 request_uuid=uuid4(), accept_declaration=True,
                                 access_posture="PRIVATE_DECLARING_ACTOR")
        saved = library._publish(publishing._args(root, founder))
        url = reverse("library_document", args=[saved.document_key])
        public = self.client.get(url)
        self.assertContains(public, saved.draft.title, msg_prefix="The fixture must publish a public root document.")
        self.assertContains(public, "Public", msg_prefix="The root declaration must admit anonymous readers.")
        self.assertNotContains(public, "My reading", msg_prefix="Visitors see no personal controls.")
        self.assertEqual(self.client.head(url).content, b"", "HEAD must be empty.")
        self.assertEqual(models.LibraryDocumentViewCount.objects.get(document__document_key=saved.document_key).views,
                         1, "Only the public GET must increment the aggregate.")
        self.assertFalse(models.ReadingListEntry.objects.exists(), "Public reads must create no personal record.")

    def test_status_and_removal(self):
        """U6-PAGE-03. Status requires POST and confirmed removal preserves independent Study Notes."""
        org, owner, saved, source = published_source()
        client = signed_in(owner)
        mine = request_for(owner)
        index = reverse("my_reading_list")
        key = commands.add_to_list(mine, **source)
        note = commands.create_note(mine, note_key=uuid4(), words="Keep this", **source)
        library._publish(publishing._args(org, owner), saved)
        status = reverse("reading_status", args=[key])
        remove = reverse("reading_list_remove", args=[key])
        listing = client.get(index)
        self.assertContains(listing, "Added at Version 1. Current version: 2.", msg_prefix="Name the correction.")
        self.assertContains(listing, f'<div class="button-row removal-row"><a class="button danger" id="remove-{key}" '
                            f'href="{remove}">Remove from my Reading List</a></div>',
                            msg_prefix="Removal is a red button, spaced below Save status (capture Y2).")
        self.assertContains(listing, reverse("library_document", args=[saved.document_key]),
                            msg_prefix="The list must open the latest version.")
        confirm = client.get(remove)
        self.assertContains(confirm, "Your Study Notes will stay in", msg_prefix="Explain retention.")
        self.assertContains(confirm, '<button class="button command danger" type="submit">Remove from my Reading List</button>',
                            html=True, msg_prefix="The confirmation matches the button that opened it (capture AC).")
        for url in (index, remove):
            head = client.head(url)
            self.assertEqual((head.status_code, head.content), (200, b""), "HEAD must give no personal body.")
            for directive in ("private", "no-store"):
                self.assertIn(directive, head["Cache-Control"], "Personal reads must not be cached.")
        for method in (client.get, client.head):
            self.assertEqual(method(status).status_code, 405, "GET or HEAD must not change status.")
        self.assertEqual(client.post(remove, {}).status_code, 404, "Removal must require confirmation.")
        self.assertContains(client.post(status, {"status": "AUTO"}), "Choose a listed reading status.",
                            status_code=400, msg_prefix="Refuse an unlisted status.")
        self.assertEqual(models.ReadingListEntry.objects.get(pk=key).status, "NOT_STARTED",
                         "All safe reads and failed forms must preserve the initial state.")
        for value in ("READING", "FINISHED"):
            self.assertEqual(client.post(status, {"status": value}).status_code, 302, "Redirect after saving.")
            confirmation = client.get(index)
            self.assertContains(confirmation, "Reading status saved. " + saved.draft.title,
                                msg_prefix="The status result must identify its entry.")
            self.assertContains(confirmation, "Reading status saved.", msg_prefix="Confirm the status.")
            self.assertEqual(models.ReadingListEntry.objects.get(pk=key).status, value, "Save only the chosen status.")
        self.assertEqual(client.post(remove, {"confirm": "remove"}).status_code, 302, "Confirm removal once.")
        result = client.get(index)
        for text in ("Removed from your Reading List.", "Your Study Notes are still in", "Your Reading List is empty."):
            self.assertContains(result, text, msg_prefix="The final removal must explain what remains.")
        self.assertFalse(models.ReadingListEntry.objects.filter(pk=key).exists(), "The entry must be gone.")
        self.assertEqual(models.StudyNoteBody.objects.get(pk=note).words, "Keep this", "Keep the writing.")
        self.assertEqual(models.StudyNoteAct.objects.filter(note_id=note).count(), 1, "No progress or removal act.")

    def test_foreign_addresses(self):
        """U6-PAGE-04. Foreign entries and inaccessible document keys cannot disclose or change personal data."""
        _, owner, saved, source = published_source()
        key = commands.add_to_list(request_for(owner), **source)
        outsider = laws.ordinary_birth()[1]
        client = signed_in(outsider)
        forged = {"owner": owner.pk, "entry": str(key)}
        page = client.get(reverse("my_reading_list"), forged)
        self.assertContains(page, "Your Reading List is empty.", msg_prefix="Ignore forged owner fields.")
        self.assertNotContains(page, str(key), msg_prefix="Do not echo foreign identifiers.")
        malformed = client.get(reverse("my_reading_list") + "invalid/remove/")
        self.assertContains(malformed, "Item unavailable", status_code=404,
                            msg_prefix="Malformed entry addresses must use the neutral fallback.")
        for name, data in (("reading_status", {"status": "READING"}), ("reading_list_remove", {"confirm": "remove"})):
            target = reverse(name, args=[key])
            absent = reverse(name, args=[uuid4()])
            for method in (client.get, client.head, client.post):
                response = method(target, data | forged)
                missing = method(absent, data | forged)
                self.assertIn(response.status_code, (404, 405), "A foreign entry cannot be acted upon.")
                self.assertEqual((response.status_code, response.content), (missing.status_code, missing.content),
                                 "Foreign and absent entries must answer alike.")
        for document in (str(saved.document_key), str(uuid4())):
            refused = client.post(reverse("reading_list_add"), _add(saved) | forged | dict(document=document))
            self.assertContains(refused, "This document is unavailable.", status_code=400,
                                msg_prefix="Source admission is mandatory.")
            self.assertNotContains(refused, saved.draft.title, status_code=400, msg_prefix="Never repeat the title.")
        entry = models.ReadingListEntry.objects.get()
        self.assertEqual((entry.pk, entry.owner_id, entry.status), (key, owner.pk, "NOT_STARTED"),
                         "No foreign request may remove, add or update a row.")

    def test_no_memberships(self):
        """U6-PAGE-05. After final departure You keeps both destinations and the source becomes neutral."""
        org, _, saved, source = published_source()
        reader = laws.add_member(org)
        key = commands.add_to_list(request_for(reader), **source)
        membership = models.OrganismMembership.objects.get(living_organism=org, identity=reader)
        service = memberships.OrganismMembershipService(authority=cq_authority_support.authority(),
                                                        clock=support.database_now)
        service.leave_organism(test_c1b_departure.DepartureTests().command(membership))
        client = signed_in(reader)
        you = client.get(reverse("f0-you"), {"tab": "library"})
        for name in ("my_reading_list", "my_study_notes"):
            self.assertContains(you, reverse(name), msg_prefix="A membership must not gate either personal page.")
        for url in (reverse("my_reading_list"), reverse("reading_list_remove", args=[key])):
            response = client.get(url)
            self.assertContains(response, "Document unavailable", msg_prefix="Hide the lost publication.")
            self.assertContains(response, "Added ", msg_prefix="Retain the owner's own date.")
            for hidden in (saved.draft.title, str(saved.document_key), "Current version:"):
                self.assertNotContains(response, hidden, msg_prefix="No unavailable source detail may escape.")

    def test_request_boundary(self):
        """U6-PAGE-06. Invalid requests and missing CSRF cannot reach personal mutations."""
        _, owner, saved, source = published_source()
        client = signed_in(owner)
        entry = commands.add_to_list(request_for(owner), **source)
        targets = [(reverse("reading_list_add"), _add(saved)),
                   (reverse("reading_status", args=[entry]), {"status": "FINISHED"}),
                   (reverse("reading_list_remove", args=[entry]), {"confirm": "remove"})]
        for url, data in targets:
            ended = self.client.post(url, data)
            self.assertContains(ended, "Your sign-in could not be verified.", status_code=403,
                                msg_prefix="An expired sign-in needs the sign-in card on every action.")
            self.assertContains(ended, reverse("login"), status_code=403, msg_prefix="Offer sign-in directly.")
        client.handler.enforce_csrf_checks = True
        with patch.object(reading_list_pages.commands, "_writing", side_effect=AssertionError("Unexpected write")):
            for url, data in targets:
                self.assertEqual(client.post(url, data).status_code, 403, "Reject the missing CSRF token.")
                with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=8):
                    with self.assertLogs(reading_list_pages._log, level="WARNING") as logs:
                        refusal = client.post(url, data)
                self.assertEqual(refusal.status_code, 400, "The parser must refuse before the command.")
                self.assertEqual(logs.records[0].getMessage(), "Reading List refused. The request could not be parsed.",
                                 "No submitted values belong in the parser cause.")
        with override_settings(DATA_UPLOAD_MAX_NUMBER_FIELDS=1):
            with patch.object(reading_list_pages.reads, "reading_list", side_effect=AssertionError("Unexpected read")):
                for method in (client.get, client.head):
                    rejected = method(reverse("my_reading_list"), {"page": "1", "size": "10"})
                    self.assertEqual(rejected.status_code, 400, "Refuse malformed paging before any list read.")
                    self.assertIn("no-store", rejected["Cache-Control"], "Parser refusals must remain private.")
        self.assertEqual(models.ReadingListEntry.objects.get(pk=entry).status, "NOT_STARTED",
                         "Refused requests must preserve the original entry.")
