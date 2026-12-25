"""A constitution is recorded as the organisation's own document, not as the work of the person recording it."""

from datetime import date
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import answers, governing_document as document
from src.intevia.services import library_policy
from tests import test_law_acts as laws
from tests.test_uc1_office_page import signed_in


def sentences(version_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT declaration FROM public.core_libauthorclaim WHERE version_id=%s", [version_id])
        return [row[0] for row in cursor.fetchall()]


@override_settings(ALLOWED_HOSTS=["testserver"])
class OwnDocumentOriginTests(TransactionTestCase):
    def setUp(self):
        self.lo, self.founder = laws.ordinary_birth(offering_choice="FREE", board_seats=0, board_minimum=None)
        self.scope = dict(credential=self.founder.credential, organism_uuid=self.lo.organism_id)

    def test_the_constitution_page_says_whose_document_it_is(self):
        """The founder records the governing document: its page says who agreed it, when, who entered it, and claims no authorship."""
        models.FoundingAnswers.objects.create(
            living_organism=self.lo, document_title="Alder Beck Constitution", document_date=date(2024, 3, 5),
            agreed_by="BOARD")
        client = signed_in(self.founder)
        client.post(reverse("founding-record-document", args=[self.lo.organism_id]))
        binding = document._names(self.lo)["binding"]
        page = client.get(reverse("organisation_law_version", args=[self.lo.organism_id, binding, 1]))
        # Direction 143: the sentence became the lines of "How it was agreed".
        self.assertContains(page, "How it was agreed")
        self.assertRegex(page.content.decode(), r"<dt>Agreed by</dt><dd>The Board of Trustees of [^<]+</dd>")
        self.assertContains(page, "<dt>On</dt><dd>5 March 2024</dd>")
        self.assertContains(page, "<dt>Resolution</dt><dd>Not given</dd>")
        self.assertRegex(page.content.decode(), r"<dt>Entered in INTEVIA</dt><dd>\d{1,2} \w+ \d{4}, by ")
        self.assertContains(page, "This is our organisation&#x27;s own document. I am recording it; I do not claim "
                                  "to have written it. To the best of my knowledge it was agreed as I say here.")
        self.assertNotContains(page, "I declare my authorship")

    def test_a_policy_somebody_wrote_cannot_take_the_recording_sentence(self):
        """An ordinary Policy draft keeps the authorship sentence, and the database refuses the recording sentence for it."""
        written = library_policy.draft_policy(
            **self.scope, resource_reference="policy-" + uuid4().hex, content="We meet monthly.",
            authors=[self.founder.identity_id], request_uuid=uuid4(), declare_own_authorship=True)
        self.assertEqual(sentences(written.pk), [library_policy.AUTHOR_DECLARATION])
        self.assertIsNone(library_policy.recorded_as_own(written.pk))
        unclaimed = library_policy.draft_policy(
            **self.scope, resource_reference="policy-" + uuid4().hex, content="We meet weekly.",
            authors=[self.founder.identity_id], request_uuid=uuid4())
        with self.assertRaises(IntegrityError), transaction.atomic():
            library_policy._claim(unclaimed.pk, self.founder.pk, self.founder, library_policy._now(), own=True)
        self.assertEqual(sentences(unclaimed.pk), [])

    def test_an_own_document_is_recorded_once_in_one_name(self):
        """The organisation's own document takes the recording sentence alone, and cannot be a later version of something else."""
        own = library_policy.draft_own_document(
            **self.scope, resource_reference="own-" + uuid4().hex, content="Our rules as we already have them.",
            request_uuid=uuid4(), agreed_by="UNKNOWN", agreed_on=None)
        self.assertEqual(sentences(own.pk), [library_policy.OWN_DOCUMENT])
        self.assertIn("We do not know who agreed it, or when. Entered in INTEVIA by ",
                      library_policy.recorded_as_own(own.pk)["facts"])
        with self.assertRaises(library_policy.PolicyRefused):
            library_policy.draft_own_document(
                **self.scope, resource_reference="own-" + uuid4().hex, content="Other rules.",
                request_uuid=uuid4(), agreed_by="A former trustee by name", agreed_on=None)
        with self.assertRaises(library_policy.PolicyRefused):
            library_policy.draft_policy(
                **self.scope, resource_reference="own-" + uuid4().hex, content="A later version.",
                authors=[self.founder.identity_id], request_uuid=uuid4(), declare_own_authorship=True,
                predecessor_version_id=own.pk, origin=library_policy.OWN, agreed_by="BOARD")

    def test_answers_kept_before_the_question_are_asked_and_never_answered_for(self):
        """A founder whose answers were kept before "Who agreed it?" existed is asked when recording; nothing is recorded until they say."""
        models.FoundingAnswers.objects.create(
            living_organism=self.lo, document_title="Alder Beck Constitution", document_date=date(2024, 3, 5))
        client = signed_in(self.founder)
        back = reverse("founding-continue", args=[self.lo.organism_id])
        press = reverse("founding-record-document", args=[self.lo.organism_id])
        self.assertContains(client.get(back), "Who agreed your governing document?")
        unanswered = client.post(press, follow=True)
        self.assertContains(unanswered, answers.AGREED)
        self.assertContains(unanswered, document.BUTTON)
        answered = client.post(press, {"agreed": "MEMBERS"}, follow=True)
        self.assertContains(answered, "Your governing document is recorded.")
        self.assertEqual(models.FoundingAnswers.objects.get(living_organism=self.lo).agreed_by, "MEMBERS")
        binding = document._names(self.lo)["binding"]
        page = client.get(reverse("organisation_law_version", args=[self.lo.organism_id, binding, 1]))
        self.assertRegex(page.content.decode(), r"<dt>Agreed by</dt><dd>The members of [^<]+, at a meeting</dd>")
        self.assertContains(page, "<dt>On</dt><dd>5 March 2024</dd>")

    def test_an_own_document_cannot_be_kept_without_saying_who_agreed_it(self):
        """Direction 132, point 5. The table's own check names the answer as required: an empty answer is refused, "We do not know" is an answer."""
        with connection.cursor() as cursor:
            cursor.execute("""SELECT pg_get_constraintdef(oid) FROM pg_constraint
                WHERE conrelid='public.core_libpolicyversion'::regclass AND conname='lib_origin'""")
            (definition,), = cursor.fetchall()
        self.assertIn("agreed_by IS NOT NULL", definition)
        self.assertIn("UNKNOWN", definition)
