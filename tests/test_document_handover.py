"""Direction 788, box 2: asking an author to hand a document over."""
from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, waiting_email_sending
from src.intevia.services import information_requests, library_documents as docs
from src.intevia.services.clock import database_now
from tests import cq_authority_support as boards
from tests import test_law_acts as laws
from tests.ilc_entry_support import appoint_coordinator
from tests.test_library_document_publication import _args
from tests.test_library_document_reads import _publish
from tests.test_personal_study_notes_access import _leave
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class HandOverTests(TransactionTestCase):
    def setUp(self):
        self.home, _, people, _ = boards.ordinary(3, board=True)
        self.ann, self.ben, self.cleo = people[:3]
        self.key = _publish(_args(self.home, self.ann)).document_key
        self.page = reverse("library_document", args=[self.key])
        self.form = reverse("library_document_hand_over", args=[self.key])
        self.author, self.trustee = signed_in(self.ann), signed_in(self.ben)

    def ask(self, note="The fees changed in April."):
        self.assertRedirects(self.trustee.post(self.form, {"note": note}), self.page)
        return models.InformationRequest.objects.latest("pk")

    def say(self, request, answer, client=None):
        return (client or self.author).post(reverse("information_request_answer", args=[request.request_uuid]), {"answer": answer})

    def test_a_trustee_asks_and_one_press_of_the_author_hands_the_document_over(self):
        """A trustee sees the button and the author does not; the request waits on the author's Home, under You and in the email, and one press agrees."""
        self.assertContains(self.trustee.get(self.page), self.form)
        self.assertNotContains(self.author.get(self.page), self.form)
        member = signed_in(laws.add_member(self.home))
        self.assertNotContains(member.get(self.page), self.form)
        self.assertEqual(member.post(self.form, {"note": "Mine"}).status_code, 404)
        request = self.ask()
        self.trustee.post(self.form, {"note": "Again"})
        self.assertEqual(models.InformationRequest.objects.count(), 1, "One request is open at a time.")
        for place in (reverse("shell"), reverse("f0-you") + "?tab=service"):
            self.assertContains(self.author.get(place), "The fees changed in April.")
            self.assertNotContains(self.trustee.get(place), "The fees changed in April.")
        self.assertEqual(len(waiting_email_sending.what_waits(self.ann)[1]), 1)
        self.say(request, "agree", self.trustee)
        self.assertEqual(docs.keeping(self.key)["keeper"], "AUTHOR", "Only the person who was asked can answer.")
        self.say(request, "agree")
        self.assertEqual(docs.keeping(self.key)["keeper"], "ORGANISATION")
        self.assertContains(self.trustee.get(reverse("shell")), "lets the organisation look after")
        self.assertNotContains(self.author.get(reverse("shell")), "The fees changed in April.")

    def test_after_a_no_nobody_can_ask_again_for_thirty_days(self):
        """The author keeps the document, whoever asked is told, and neither the page nor the database takes a new request until 30 days have passed."""
        self.say(self.ask(), "keep")
        self.assertEqual(docs.keeping(self.key)["keeper"], "AUTHOR")
        self.assertContains(self.trustee.get(reverse("shell")), "keeps the document")
        other = signed_in(self.cleo)
        self.assertContains(other.get(self.page), "You can ask again after")
        self.assertRedirects(other.post(self.form, {"note": ""}), self.page)
        home = models.LibraryDocument.objects.get(document_key=self.key)
        row = dict(kind="HAND_OVER", living_organism=self.home, document=home, asked_by=self.cleo, asked=self.ann, asked_at=database_now())
        with self.assertRaisesMessage(DatabaseError, "INFORMATION_REQUEST_TOO_SOON"), transaction.atomic():
            models.InformationRequest.objects.create(**row)
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE public.core_informationrequest DISABLE TRIGGER information_request_input")
            cursor.execute("UPDATE public.core_informationrequest SET ended_at=ended_at - interval '31 days'")
            cursor.execute("ALTER TABLE public.core_informationrequest ENABLE TRIGGER information_request_input")
        self.assertRedirects(other.post(self.form, {"note": ""}), self.page)
        self.assertEqual(models.InformationRequest.objects.filter(outcome="").count(), 1)

    def test_a_request_closes_by_itself(self):
        """An open request ends when the author hands the document over by themselves, and when either person leaves; then the page says what can be done."""
        first = self.ask()
        self.author.post(reverse("library_document_keeper", args=[self.key]), {"keeper": "ORGANISATION"})
        first.refresh_from_db()
        self.assertEqual(first.outcome, "CLOSED")
        self.assertContains(self.trustee.get(reverse("shell")), "lets the organisation look after")
        dee = laws.add_member(self.home)
        appoint_coordinator(self.home, self.ann, dee)
        self.key = _publish(_args(self.home, dee)).document_key
        self.page, self.form = reverse("library_document", args=[self.key]), reverse("library_document_hand_over", args=[self.key])
        second = self.ask()
        _leave(self.home, dee)
        second.refresh_from_db()
        self.assertEqual(second.outcome, "CLOSED")
        page = self.trustee.get(self.page)
        self.assertContains(page, "is no longer a member here")
        self.assertNotContains(page, self.form)
        self.assertEqual(docs.keeping(self.key)["keeper"], "AUTHOR")
