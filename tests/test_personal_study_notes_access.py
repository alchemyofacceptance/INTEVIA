"""Protect Study Note access, owner paging and changes of membership."""

from uuid import uuid4

from django.test import TransactionTestCase
from django.urls import reverse

from core import models
from src.intevia.services import organism_membership_service as memberships
from src.intevia.services import personal_library as commands
from tests import cq_authority_support, s015_0021_support as support, test_c1b_departure
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as library
from tests.test_personal_library_records import published_source, request_for
from tests.test_personal_study_notes import _preview, _save, _write
from tests.test_uc1_office_page import signed_in


def _leave(org, person):
    membership = models.OrganismMembership.objects.get(living_organism=org, identity=person)
    service = memberships.OrganismMembershipService(authority=cq_authority_support.authority(),
                                                    clock=support.database_now)
    service.leave_organism(test_c1b_departure.DepartureTests().command(membership))


class StudyNotePageTests(TransactionTestCase):
    def test_unavailable(self):
        """U6-NOTE-04. Lost, never admitted, missing and malformed sources give identical private answers."""
        org, owner, first, source = published_source()
        person = laws.add_member(org)
        key = commands.create_note(request_for(person), note_key=uuid4(), words="My retained words", **source)
        other = library._publish(publishing._args(*laws.ordinary_birth()))
        _leave(org, person)
        client = signed_in(person)
        index = client.get(reverse("my_study_notes"))
        detail = client.get(reverse("study_note", args=[key]))
        for response in (index, detail):
            self.assertContains(response, "Document unavailable", msg_prefix="Keep the neutral source label.")
            self.assertContains(response, "My retained words", msg_prefix="Keep a route to the owner's writing.")
            for value in (str(first.document_key), first.draft.title, "Version 1"):
                self.assertNotContains(response, value, msg_prefix="Never disclose lost publication details.")
        missing = reverse("document_study_notes", args=[uuid4()])
        baseline = client.get(missing)
        self.assertContains(baseline, "Document unavailable", status_code=404, msg_prefix="Use one neutral answer.")
        for url in (reverse("document_study_notes", args=[first.document_key]),
                    reverse("document_study_notes", args=[other.document_key]),
                    missing.rsplit("/", 2)[0] + "/malformed/"):
            response = client.get(url)
            self.assertEqual((response.status_code, response.content), (404, baseline.content),
                             "No refused source address may reveal why it was refused.")
            head = client.head(url)
            self.assertEqual((head.status_code, head.content), (404, b""), "No body on refused HEAD.")
            self.assertIn("no-store", head["Cache-Control"], "Do not cache a refusal.")
        edit = reverse("study_note_edit", args=[key])
        self.assertEqual(client.post(edit, _save(_preview(client, edit, "Still mine"))).status_code, 302,
                         "Departure cannot prevent an owner edit.")
        self.assertEqual(models.StudyNoteBody.objects.get(pk=key).words, "Still mine", "Keep the edited words.")

    def test_other_owner(self):
        """U6-NOTE-05. Foreign note keys disclose nothing on GET, HEAD, preview, edit, save or removal."""
        org, owner, first, source = published_source()
        foreign = signed_in(laws.add_member(org))
        key = commands.create_note(request_for(owner), note_key=uuid4(), words="Hidden original", **source)
        malformed = foreign.get(reverse("my_study_notes") + "bad/")
        self.assertEqual(malformed.status_code, 404, "Malformed note addresses have no item.")
        for name in ("study_note", "study_note_edit", "study_note_remove"):
            path = reverse(name, args=[key])
            absent = foreign.get(reverse(name, args=[uuid4()]))
            response = foreign.get(path, {"owner": owner.pk})
            self.assertEqual((response.status_code, response.content), (404, absent.content),
                             "Unknown and foreign items must be indistinguishable.")
            self.assertNotContains(response, "Hidden original", status_code=404, msg_prefix="Do not expose words.")
            self.assertEqual(foreign.head(path).content, b"", "HEAD has no private body.")
            if name != "study_note":
                for action in ("preview", "save"):
                    data = dict(owner=owner.pk, action=action, content="Replacement", confirm="remove")
                    self.assertEqual(foreign.post(path, data).status_code, 404, "Refuse another person's key.")
        self.assertEqual(models.StudyNoteBody.objects.get(pk=key).words, "Hidden original", "Keep the owner's words.")
        self.assertEqual(models.StudyNoteAct.objects.count(), 1, "No foreign request may add an act.")

    def test_paging(self):
        """U6-NOTE-08. The owner's paged index offers only their live notes and preserves the return page."""
        org, owner, _, source = published_source()
        other = laws.add_member(org)
        commands.create_note(request_for(other), note_key=uuid4(), words="Foreign marker", **source)
        for i in range(11):
            commands.create_note(request_for(owner), note_key=uuid4(), words=f"Reflection {i}", **source)
        client = signed_in(owner)
        url = reverse("my_study_notes")
        front = client.get(url)
        self.assertContains(front, "Showing notes 1 to 10 of 11", msg_prefix="Count only the owner's notes.")
        last = client.get(url, {"page": "2"})
        self.assertContains(last, "Showing notes 11 to 11 of 11", msg_prefix="Show the final owner row.")
        self.assertNotContains(last, "Foreign marker", msg_prefix="No other person's opening may enter paging.")
        self.assertContains(last, "?page=2&amp;size=10", msg_prefix="Return to the same page from the detail.")

    def test_access_changed_before_save(self):
        """U6-NOTE-09. Departure refuses a fresh save but acknowledges an exact retry of an earlier save."""
        org, _, saved, _ = published_source()
        reader = laws.add_member(org)
        client = signed_in(reader)
        url = _write(saved)
        prior = _save(_preview(client, url, "Already saved"))
        pending = _save(_preview(client, url, "My unsaved words"))
        original = client.post(url, prior)
        self.assertEqual(original.status_code, 302, "The first save must precede departure.")
        _leave(org, reader)
        client = signed_in(reader)
        refused = client.post(url, pending)
        self.assertContains(refused, "My unsaved words", status_code=400, msg_prefix="Keep the owner's submission.")
        self.assertNotContains(refused, saved.draft.title, status_code=400, msg_prefix="Drop the lost source title.")
        self.assertEqual(client.post(url, prior).url, original.url, "A retry after departure must find the saved note.")
        self.assertEqual(models.StudyNoteAct.objects.filter(actor=reader).count(), 1,
                         "The denied creation and exact retry cannot add any acts.")
