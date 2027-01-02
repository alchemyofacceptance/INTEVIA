"""Protected service witnesses for owner-only reads, publication admission and unchanged records."""

from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.db import connection, transaction
from django.test import RequestFactory, TransactionTestCase
from django.urls import reverse

from core import models
from src.intevia.services import organism_membership_service as memberships
from src.intevia.services import personal_library as commands
from src.intevia.services import personal_library_reads as reads
from tests import cq_authority_support, s015_0021_support as support, test_c1b_departure
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as library
from tests.test_personal_library_records import published_source, request_for
from tests.test_uc1_office_page import signed_in


def _request(person, method="get", **params):
    request = getattr(RequestFactory(), method)("/", params)
    request.user = person.credential
    return request


class PersonalReadTests(TransactionTestCase):
    def refused(self, code, read, request, **kwargs):
        with self.assertLogs(commands._log, level="WARNING") as lines:
            with self.assertRaises(commands.PersonalLibraryRefused, msg="Private access must fail closed.") as caught:
                read(request, **kwargs)
        self.assertEqual(caught.exception.code, code, "The intended personal guard must refuse the request.")
        return str(caught.exception), lines.output

    def test_owner_only(self):
        """U6-READ-01. Owner-only reading protects keys, aliases, bodies, revisions, counts and paging on GET and HEAD."""
        org, owner, saved, source = published_source()
        second = laws.add_member(org)
        mine = request_for(owner)
        key = commands.create_note(mine, note_key=uuid4(), words="Only mine", **source)
        entry = commands.add_to_list(mine, **source)
        other = commands.create_note(request_for(second), note_key=uuid4(), words="Only theirs", **source)
        act = models.StudyNoteAct.objects.get(note_id=key)
        for method in ("get", "head"):
            request = _request(second, method, owner=owner.pk, credential=owner.credential.pk,
                               note_key=key, entry_key=entry, page="2", size="all")
            page = reads.reading_list(request)
            self.assertEqual((page["total"], list(page["rows"]), page["retained"]), (0, [], []),
                             "Neither the other list nor forged fields may enter paging.")
            index = reads.my_study_notes(request)
            self.assertEqual((index["total"], index["retained"], index["pages"]), (1, [], 1),
                             "Forged identifiers must neither select nor be echoed by the personal index.")
            self.assertEqual([(n["note_key"], n["opening"]) for n in index["rows"]], [(other, "Only theirs")],
                             "The index must return only the authenticated person's keys and words.")
            groups = reads.notes_on_document(request, document_key=saved.document_key)
            self.assertEqual((groups["total"], groups["groups"][0]["count"]), (1, 1),
                             "Only the signed-in person's live notes may enter either count.")
            self.assertEqual([n["note_key"] for n in groups["groups"][0]["notes"]], [other],
                             "No other person's key may be returned.")
            self.assertEqual([n["opening"] for n in groups["groups"][0]["notes"]], ["Only theirs"],
                             "Each note opens with only the signed-in person's own words (C1-929, capture AA).")
            self.assertEqual(reads.read_note(request, note_key=other)["words"], "Only theirs",
                             "A forged login must not replace the authenticated person.")
            missing = self.refused("UNAVAILABLE", reads.read_note, request, note_key=uuid4())
            for alias in (key, entry, act.pk, saved.document_key, saved.version_id, str(key)):
                self.assertEqual(self.refused("UNAVAILABLE", reads.read_note, request, note_key=alias), missing,
                                 "A foreign or alternate address must behave like an unknown key.")
            for alias in (key, entry, act.pk, uuid4()):
                self.assertEqual(reads.notes_on_document(request, document_key=alias), dict(total=0, groups=[]),
                                 "A note, list entry or receipt cannot select another person's groups.")

    def test_login(self):
        """U6-READ-02. Anonymous and severed credentials cannot open any personal read."""
        _, owner, saved, source = published_source()
        key = commands.create_note(request_for(owner), note_key=uuid4(), words="Still private", **source)
        for read, args in ((reads.reading_list, {}), (reads.my_study_notes, {}), (reads.read_note, dict(note_key=key)),
                           (reads.notes_on_document, dict(document_key=saved.document_key))):
            request = RequestFactory().head("/")
            request.user = AnonymousUser()
            self.refused("LOGIN", read, request, **args)
            with transaction.atomic():
                publishing._sql("INSERT INTO public.core_identityresolutionsevered (identity_id) VALUES (%s)", [owner.pk])
                self.refused("LOGIN", read, _request(owner), **args)
                transaction.set_rollback(True)

    def test_page(self):
        """U6-READ-03. Stable personal paging batches latest admitted publications and keeps the original version."""
        org, owner, first, source = published_source()
        args = publishing._args(org, owner)
        request = request_for(owner)
        commands.add_to_list(request, **source)
        library._publish(args, first)
        for _ in range(10):
            saved = library._publish(args)
            commands.add_to_list(request, document_key=saved.document_key, version_number=1)
        batches = []

        def observe(execute, sql, params, many, context):
            if "core_libdocumentpublicationfact" in sql.lower():
                batches.append(True)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            page = reads.reading_list(_request(owner))
        self.assertEqual(len(batches), 1, "One publication query must serve the whole page.")
        tail = reads.reading_list(_request(owner, page="2"))
        whole = reads.reading_list(_request(owner, size="all"))
        self.assertEqual((page["total"], len(page["rows"]), len(tail["rows"])), (11, 10, 1),
                         "The default page must contain ten owner entries.")
        self.assertEqual(page["rows"] + tail["rows"], whole["rows"], "Pages must concatenate in stable order.")
        expected = models.ReadingListEntry.objects.filter(owner=owner).order_by("-added_at", "entry_key")
        self.assertEqual([r["entry_key"] for r in whole["rows"]], list(expected.values_list("pk", flat=True)),
                         "The entry key must break added-date ties.")
        address = reverse("library_document", args=[first.document_key])
        self.assertEqual([r["notice"] for r in whole["rows"] if r["address"] != address], [""] * 10,
                         "No version notice may appear when the added publication is still current.")
        row = next(r for r in whole["rows"] if r["address"] == address)
        self.assertEqual((row["added_version"], row["current_version"], row["notice"]),
                         (1, 2, "Added at Version 1. Current version: 2."),
                         "The latest address must preserve the original publication notice.")

        client = signed_in(owner)
        url = reverse("my_reading_list")
        final = client.get(url, {"page": "2"})
        self.assertContains(final, "Showing entries 11 to 11 of 11", msg_prefix="Return the last owner page.")
        self.assertContains(final, address, msg_prefix="Keep the oldest document reachable on page two.")
        self.assertContains(client.get(url, {"size": "all"}), "Showing entries 1 to 11 of 11",
                            msg_prefix="All must cover exactly the signed-in owner's rows.")
        self.assertContains(client.get(address), url + "?page=2&amp;size=10#entry-",
                            msg_prefix="The presence check must include later list pages.")
        remove = reverse("reading_list_remove", args=[tail["rows"][0]["entry_key"]])
        result = client.post(remove + "?page=2&size=10", {"confirm": "remove"})
        self.assertEqual(result.status_code, 302, "Return to a list after removing the only last-page entry.")
        self.assertContains(client.get(result["Location"].split("#")[0]), "Showing entries 1 to 10 of 10",
                            msg_prefix="The remaining entries must be reachable after page two disappears.")

    def test_groups(self):
        """U6-READ-04. Live note groups, private rendering and revision counts follow exact publications without writes."""
        org, owner, first, source = published_source()
        request = request_for(owner)
        old = commands.create_note(request, note_key=uuid4(), words="First", **source)
        commands.edit_note(request, note_key=old, words="**Edited**", expected_revision=1)
        library._publish(publishing._args(org, owner), first)
        for _ in range(3):
            key = commands.create_note(request, note_key=uuid4(), words="New", document_key=first.document_key,
                                       version_number=2)
        commands.remove_note(request, note_key=key)
        library._set_views(first, 7)
        for method in ("get", "head"):
            reader = _request(owner, method)
            result = reads.notes_on_document(reader, document_key=first.document_key)
            self.assertEqual(result["total"], 3, "Removed notes cannot inflate the live count.")
            self.assertEqual([(g["group_key"], g["count"], g["open"]) for g in result["groups"]],
                             [(2, 2, True), (1, 1, False)], "Only the current version opens by default.")
            self.assertEqual(result["groups"][1]["notes"][0]["revision"], 2,
                             "The edit revision must count this owner's acts on just this note.")
            with patch.object(reads, "render_text", wraps=reads.render_text) as render:
                note = reads.read_note(reader, note_key=old)
            render.assert_called_once_with("**Edited**", grammar="simple Markdown 1", public=False,
                                           credential=reader.user)
            self.assertIn("<strong>Edited</strong>", note["html"], "The stored grammar must render the owner's text.")
            url = reverse("library_document_version", args=[first.document_key, 2])
            self.assertEqual((note["source"]["newer_address"], note["source"]["document_key"], note["opening"]),
                             (url, first.document_key, "Edited"),
                             "Supply the exact admitted link, group key and removal opening without notice HTML.")
            self.refused("UNAVAILABLE", reads.read_note, reader, note_key=key)
        self.assertEqual(models.LibraryDocumentViewCount.objects.get(document__document_key=first.document_key).views,
                         7, "No personal read may increment the document count.")
        self.assertEqual(models.StudyNoteAct.objects.filter(actor=owner).count(), 6,
                         "No private read may append a receipt.")
        self.assertFalse(models.ReadingListEntry.objects.filter(owner=owner).exists(),
                         "Reading a note may not add the source to a list.")

    def test_departure(self):
        """U6-READ-05. Departure keeps personal dates and writing but reveals no source metadata or version."""
        org, owner, saved, source = published_source()
        person = laws.add_member(org)
        request = request_for(person)
        entry = commands.add_to_list(request, **source)
        key = commands.create_note(request, note_key=uuid4(), words="Keep me", **source)
        before, = reads.my_study_notes(_request(person))["rows"]
        self.assertEqual(before["source"]["title"], saved.draft.title,
                         "The owner must see the admitted title before leaving.")
        library._publish(publishing._args(org, owner), saved)
        membership = models.OrganismMembership.objects.get(living_organism=org, identity=person)
        service = memberships.OrganismMembershipService(authority=cq_authority_support.authority(),
                                                        clock=support.database_now)
        service.leave_organism(test_c1b_departure.DepartureTests().command(membership))
        reader = _request(person)
        row, = reads.reading_list(reader)["rows"]
        added = models.ReadingListEntry.objects.get(pk=entry).added_at
        self.assertEqual(row, dict(entry_key=entry, added_at=added, status="NOT_STARTED",
                                   title="Document unavailable", available=False),
                         "Only the owner's date, status and entry address may distinguish an unavailable entry.")
        commands.remove_from_list(request, entry_key=entry)
        self.refused("UNAVAILABLE", commands.remove_from_list, request, entry_key=entry)
        after, = reads.my_study_notes(reader)["rows"]
        self.assertEqual(after, dict(note_key=key, created_at=before["created_at"], opening="Keep me",
                                     source=dict(available=False, title="Document unavailable")),
                         "The index must retain the opening and date without disclosing a lost source.")
        note = reads.read_note(reader, note_key=key)
        self.assertEqual((note["words"], note["revision"], note["source"]),
                         ("Keep me", 1, dict(available=False, title="Document unavailable")),
                         "Removal and departure must preserve the words without revealing the source.")
        group, = reads.notes_on_document(reader, document_key=saved.document_key)["groups"]
        self.assertEqual((group["group_key"], group["count"], group["open"]), (None, 1, False),
                         "An unavailable group must disclose no edition or current-version hint.")

    def test_my_study_notes(self):
        """U6-READ-06. Only live owner notes enter pages, dates and openings across sources without list entries."""
        org, owner, first, source = published_source()
        other = laws.add_member(org)
        writer = request_for(owner)
        second = library._publish(publishing._args(org, owner))
        commands.create_note(request_for(other), note_key=uuid4(), words="Another learner", **source)
        removed = commands.create_note(writer, note_key=uuid4(), words="Removed", **source)
        commands.remove_note(writer, note_key=removed)
        self.assertEqual(reads.my_study_notes(_request(owner))["total"], 0,
                         "Neither a removed body nor someone else's note may enter the empty total.")
        pinned = commands.create_note(writer, note_key=uuid4(), words="**My**   words\n" + "x" * 130, **source)
        library._publish(publishing._args(org, owner), first)
        for i in range(10):
            commands.create_note(writer, note_key=uuid4(), words=f"Reflection {i}",
                                 document_key=second.document_key, version_number=1)
        front = reads.my_study_notes(_request(owner))
        tail = reads.my_study_notes(_request(owner, page="2"))
        whole = reads.my_study_notes(_request(owner, size="all"))
        self.assertEqual((front["total"], len(front["rows"]), tail["start"], len(tail["rows"])), (11, 10, 10, 1),
                         "Only live owner notes may determine page boundaries.")
        self.assertEqual(front["rows"] + tail["rows"], whole["rows"], "Paging must preserve the complete order.")
        expected = models.StudyNote.objects.filter(owner=owner, body__isnull=False).order_by("-created_at", "note_key")
        self.assertEqual([(r["note_key"], r["created_at"]) for r in whole["rows"]],
                         list(expected.values_list("note_key", "created_at")), "Dates and tie-breaks must be stable.")
        row = next(r for r in whole["rows"] if r["note_key"] == pinned)
        self.assertEqual(row["opening"], "My words " + "x" * 110 + "…",
                         "Return a bounded plain opening of the owner's rendered words.")
        self.assertEqual((row["source"]["title"], row["source"]["version"], row["source"]["address"]),
                         (first.draft.title, 1, reverse("library_document_version", args=[first.document_key, 1])),
                         "An admitted source must still name the exact earlier publication.")
        self.assertEqual({r["source"]["address"] for r in whole["rows"] if r["note_key"] != pinned},
                         {reverse("library_document_version", args=[second.document_key, 1])},
                         "Each note must keep its own source across mixed pages.")
        self.assertFalse(models.ReadingListEntry.objects.filter(owner=owner).exists(),
                         "The index must neither require nor create a Reading List entry.")

    def test_document_membership(self):
        """U6-READ-07. Document presence and the confirmation lookup are scoped to the current person."""
        org, owner, saved, source = published_source()
        second = laws.add_member(org)
        entry = commands.add_to_list(request_for(owner), **source)
        for method in ("get", "head"):
            mine = _request(owner, method)
            theirs = _request(second, method, owner=owner.pk, credential=owner.credential.pk, entry=entry)
            self.assertTrue(reads.on_document(mine, document_key=saved.document_key)["status"],
                            "The owner must find the document on the whole list.")
            self.assertFalse(reads.on_document(theirs, document_key=saved.document_key)["status"],
                             "A fellow member may see the document but not who added it.")
            self.assertEqual(reads.reading_entry(mine, entry_key=entry)["title"], saved.draft.title,
                             "The owner must see the freshly admitted title.")
            self.assertEqual(self.refused("UNAVAILABLE", reads.reading_entry, theirs, entry_key=entry),
                             self.refused("UNAVAILABLE", reads.reading_entry, theirs, entry_key=uuid4()),
                             "A foreign removal key cannot reveal existence.")
        anonymous = RequestFactory().get("/")
        anonymous.user = AnonymousUser()
        self.refused("LOGIN", reads.on_document, anonymous, document_key=saved.document_key)
        self.refused("LOGIN", reads.reading_entry, anonymous, entry_key=entry)

    def test_opening_without_link_resolution(self):
        """U6-READ-08. A private opening stays bounded and resolves no embedded destinations."""
        _, owner, saved, source = published_source()
        address = reverse("library_document", args=[saved.document_key])
        commands.create_note(request_for(owner), note_key=uuid4(), words=f"[My label]({address}) " + "x" * 8000,
                             **source)
        with patch.object(reads, "render_text", side_effect=AssertionError("Full render")), \
                patch.object(reads.text_display, "admitted_document_links", side_effect=AssertionError("Link lookup")):
            row, = reads.my_study_notes(_request(owner))["rows"]
        self.assertEqual(row["opening"], "My label " + "x" * 110 + "…",
                         "The plain opening must contain the label and fit 120 characters including the ellipsis.")
