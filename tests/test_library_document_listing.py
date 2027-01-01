from django.db import DatabaseError, transaction
from django.test import override_settings
from django.urls import reverse

from core import models
from src.intevia.services import library_document_listing as listing, library_document_reads as reads
from src.intevia.services.clock import database_now
from tests.library_new_version_support import NewVersionCase
from tests import test_law_acts as laws
from tests.ilc_entry_support import appoint_coordinator


@override_settings(ALLOWED_HOSTS=["testserver"])
class DocumentListingTests(NewVersionCase):
    def test_holder_unlists_and_restores_without_changing_versions(self):
        """An author alone removes and restores a published document without changing its version, and members cannot read its words while off the list."""
        doc = models.LibraryDocument.objects.get(document_key=self.key)
        path = reverse("library_document_listing", args=[self.key])
        self.assertContains(self.writer.get(self.page), "Take off the list")
        self.assertNotContains(self.reader.get(self.page), "Take off the list")
        self.assertEqual(self.reader.post(path, {"action": "unlist", "predecessor": 0, "reason": "Review"}).status_code, 404)
        self.assertEqual(self.writer.post(path, {"action": "unlist", "predecessor": 0, "reason": "Review"}).status_code, 302)
        step = models.LibraryDocumentListing.objects.get(document=doc)
        self.assertContains(self.writer.get(self.page), "Review")
        self.assertContains(self.reader.get(self.page), "This document was taken off the list.", status_code=404)
        self.assertFalse(reads.list_documents(organism_uuid=self.home.organism_id, credential=self.author.credential)["rows"])
        self.assertEqual(self.writer.post(path, {"action": "restore", "predecessor": step.pk}).status_code, 302)
        self.assertEqual(self.reader.get(self.page).status_code, 200)
        self.assertEqual(doc.resource.versions.count(), 1)
        self.assertEqual(list(models.LibraryDocumentListing.objects.filter(document=doc).order_by("pk").values_list("listed", flat=True)), [False, True])

    def test_database_enforces_keeper_and_immutable_history(self):
        """The database rejects a non-holder and mutation of a listing step and permits the current office only after handover."""
        doc = models.LibraryDocument.objects.get(document_key=self.key)
        def append(actor):
            return models.LibraryDocumentListing.objects.create(document=doc, actor=actor, listed=False,
                                                                reason="Review", changed_at=database_now())
        with self.assertRaises(DatabaseError), transaction.atomic():
            append(self.member)
        office = laws.add_member(self.home)
        appoint_coordinator(self.home, self.author, office)
        with self.assertRaises(DatabaseError), transaction.atomic():
            append(office)
        from src.intevia.services import library_documents
        library_documents.choose_keeper(credential=self.author.credential, document_key=self.key, keeper="ORGANISATION")
        step = append(office)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.LibraryDocumentListing.objects.filter(pk=step.pk).update(reason="Changed")
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.LibraryDocumentListing.objects.filter(pk=step.pk).delete()

    def test_personal_records_survive_unlisting(self):
        """A reader's own Reading List entry and Study Note keep their source and display the off-list notice."""
        from uuid import uuid4
        from src.intevia.services import personal_library, personal_library_reads
        from tests.test_personal_library_records import request_for
        request = request_for(self.member)
        source = dict(document_key=self.key, version_number=1)
        entry = personal_library.add_to_list(request, **source)
        note = personal_library.create_note(request, note_key=uuid4(), words="My own words.", **source)
        listing.change(credential=self.author.credential, document_key=self.key, listed=False, predecessor=0, reason="Review")
        self.assertIn("taken off the list", personal_library_reads.reading_entry(request, entry_key=entry)["notice"])
        own = personal_library_reads.read_note(request, note_key=note)
        self.assertTrue(own["source"]["off_list"])
        self.assertEqual(own["words"], "My own words.")

    def test_own_notes_on_an_unlisted_document_stay_on_one_page(self):
        """A member's page of their own notes on a document opens while the document is off the list, and another member without a note gets no name from it."""
        from uuid import uuid4
        from src.intevia.services import personal_library
        from tests.test_personal_library_records import request_for
        from tests.test_uc1_office_page import signed_in
        personal_library.create_note(request_for(self.member), note_key=uuid4(), words="My own words.",
                                     document_key=self.key, version_number=1)
        other = signed_in(laws.add_member(self.home))
        listing.change(credential=self.author.credential, document_key=self.key, listed=False, predecessor=0, reason="Review")
        address = reverse("document_study_notes", args=[self.key])
        page = self.reader.get(address)
        self.assertContains(page, "My own words.")
        self.assertContains(page, "This document was taken off the list.")
        self.assertNotContains(page, 'id="write-note"')
        self.assertEqual(other.get(address).status_code, 404)


from django.test import SimpleTestCase


class StandingDeclarationWordsTests(SimpleTestCase):
    def test_missing_declaration_names_the_founder_steward_and_support(self):
        """Both service and database refusals direct the reader to the actual declaration holder and Support."""
        from types import SimpleNamespace
        from src.intevia.services import library_documents as docs
        code = "LIBRARY_DOCUMENT_ROOT_DECLARATION_REQUIRED"
        with self.assertRaises(docs.DocumentRefused) as raised:
            docs._refuse("ROOT_DECLARATION_REQUIRED")
        error = SimpleNamespace(__cause__=SimpleNamespace(diag=SimpleNamespace(message_primary=code)))
        other = docs._failure(error)
        self.assertEqual((other.code, other.cause, other.next_step),
                         (raised.exception.code, raised.exception.cause, raised.exception.next_step))
        self.assertIn("Founder Steward", other.cause)
        self.assertIn("Ask INTEVIA Support", other.next_step)
        self.assertNotIn("check the latest version", str(other))


from django.test import TransactionTestCase
from tests import test_education_circle_authority as course_authority


class CourseUseTests(TransactionTestCase):
    setUp = course_authority.CircleAuthorityTests.setUp
    save = course_authority.CircleAuthorityTests.save

    def test_course_reading_refuses_unlisting(self):
        """A Course reading keeps its document available, including when a caller bypasses the listing service."""
        from uuid import uuid4
        from src.intevia.services import education_curriculum_commands, education_session_commands, library_documents
        from src.intevia.services.education_releases import Reading
        from tests.test_library_document_publication import _args
        from tests.test_library_document_reads import _publish
        doc = _publish(_args(self.lo, self.actor))
        first = education_curriculum_commands.save_course(**self.save())
        heads = education_session_commands.Heads(first.course, None, None)
        education_session_commands.save_reading_list(scope=self.scope, heads=heads, request=uuid4(),
            reason="Read the document", readings=(Reading(doc.document_key, "REQUIRED"),))
        with self.assertRaises(library_documents.DocumentRefused) as refused:
            listing.change(credential=self.actor.credential, document_key=doc.document_key, listed=False,
                           predecessor=0, reason="Review")
        self.assertEqual(refused.exception.code, "LISTING_COURSE")
        document = models.LibraryDocument.objects.get(document_key=doc.document_key)
        with self.assertRaises(DatabaseError) as denied, transaction.atomic():
            models.LibraryDocumentListing.objects.create(document=document, actor=self.actor,
                listed=False, reason="Review", changed_at=database_now())
        self.assertIn("LIBRARY_DOCUMENT_LISTING_COURSE", str(denied.exception))
        self.assertFalse(models.LibraryDocumentListing.objects.filter(document=document).exists())

    def test_a_reading_list_of_before_is_said_as_of_before(self):
        """Where only an earlier reading list of a Course holds the document, the refusal does not say that a Course uses it now."""
        from dataclasses import replace
        from uuid import uuid4
        from src.intevia.services import education_curriculum_commands, education_session_commands, library_documents
        from src.intevia.services.education_releases import Reading
        from tests.test_library_document_publication import _args
        from tests.test_library_document_reads import _publish
        doc = _publish(_args(self.lo, self.actor))
        first = education_curriculum_commands.save_course(**self.save())
        heads = education_session_commands.Heads(first.course, None, None)
        kept = education_session_commands.save_reading_list(scope=self.scope, heads=heads, request=uuid4(),
            reason="Read the document", readings=(Reading(doc.document_key, "REQUIRED"),))
        education_session_commands.save_reading_list(scope=self.scope, heads=replace(heads, collection=kept.reference),
            request=uuid4(), reason="It is out of date", readings=())
        with self.assertRaises(library_documents.DocumentRefused) as refused:
            listing.change(credential=self.actor.credential, document_key=doc.document_key, listed=False,
                           predecessor=0, reason="Review")
        self.assertIn("A Course uses this document, or used it before.", refused.exception.cause)
