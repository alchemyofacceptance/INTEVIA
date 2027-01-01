"""One published document, its author and another member, for the tests of its next version. No test stands here."""

from django.test import TransactionTestCase
from django.urls import reverse

from tests import test_law_acts as laws
from tests.test_library_document_publication import _args
from tests.test_library_document_reads import _publish
from tests.test_uc1_office_page import signed_in

WORDS = {"action": "add", "title": "Fees", "own_work": "on"}


class NewVersionCase(TransactionTestCase):
    def setUp(self):
        self.home, self.author = laws.ordinary_birth()
        self.saved = _publish(_args(self.home, self.author))
        self.key = self.saved.document_key
        self.member = laws.add_member(self.home)
        self.writer, self.reader = signed_in(self.author), signed_in(self.member)
        self.page = reverse("library_document", args=[self.key])
        self.review = reverse("library_document_review", args=[self.home.organism_id, self.key])

    def address(self, number=1):
        return reverse("library_document_new_version", args=[self.home.organism_id, self.key, number])

    def post(self, address, words):
        state = self.writer.get(address).context_data["authoring_state"]
        return self.writer.post(address, dict(WORDS, content=words, authoring_state=state))

    def publish(self, line):
        state = self.writer.get(self.review).context["review_state"]
        return self.writer.post(self.review, {"action": "publish", "review_state": state, "what_changed": line})
