"""A physical successor gains neither a law address nor an ordinary revision shortcut."""
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import resolve, reverse

from core.models import LibraryResourceVersion
from src.intevia.services import cq, library_policy
from tests import cq_settings_support as ballots, test_cq_clarity as clarity
from tests.test_policy_revision_pages import FIRST_TEXT, board_result
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class StrandedHeadTests(TransactionTestCase):
    def test_draft_then_publication_alone_preserve_the_governing_page(self):
        owner, writer, first, binding, reference, origin, _ = board_result(self)
        org = owner.organism_id
        scope = dict(credential=writer.credential, organism_uuid=org)
        circle = resolve(origin).kwargs["circle"]
        board = dict(**scope, circle_uuid=circle)
        later = "Private proposed successor wording."
        draft = library_policy.draft_policy(**scope, resource_reference=reference, content=later,
            authors=[writer.identity_id], declare_own_authorship=True, predecessor_version_id=first.pk, request_uuid=uuid4())
        client = signed_in(writer)
        law = reverse("organisation_law_version", args=(org, binding, 1))
        old = reverse("policy_revise", args=(org, binding, 1))

        def inspect():
            response = client.get(law)
            self.assertContains(response, FIRST_TEXT.split("] ", 1)[1])
            self.assertNotContains(response, later)
            self.assertNotContains(response, "Suggest a Policy revision")
            self.assertRedirects(client.get(old), law, fetch_redirect_response=False)
            return response

        self.assertContains(inspect(), "Revising this Policy here is not yet available.")
        self.assertContains(client.get(law), "Version 2 has not been adopted.")
        journey, _, topic = clarity.CQClarityTests.topic(self, board, title="Publish this revision", markdown="Publish the revised wording.")
        cq.put_forward(**journey, version_uuid=topic["version"], request_uuid=uuid4(), attachment={
            "kind": "PUBLISH_POLICY", "text": later, "spec": {"organism": str(org), "resource": reference,
                                                               "version": draft.version_number}})
        voters = ballots.voters(board)
        ballot = ballots.open_motion(journey, topic["version"], voters)
        self.assertEqual(ballots.settle(journey, ballot, voters)["disposition"], "APPLIED")
        self.assertContains(inspect(), "Version 1 still governs. Version 2 has not been adopted.")
        self.assertEqual(LibraryResourceVersion.objects.filter(resource=first.resource).count(), 2)

    def test_old_generic_put_forward_cannot_replace_the_held_instrument(self):
        from src.intevia.services import discussion, discussion_posts, policy_proposals
        from tests.test_c500_signature import reviewed

        signature = reviewed(self)
        topic = policy_proposals.start_revision(title="Consider this Policy", **signature)
        board = {k: signature[k] for k in ("credential", "organism_uuid", "circle_uuid")}
        read = discussion_posts.read_thread(**board, thread_uuid=topic)
        with self.assertRaises(cq.CQRefused) as refused:
            cq.put_forward(**board, thread_uuid=topic, request_uuid=uuid4(), version_uuid=read["posts"][0]["version_uuid"])
        self.assertEqual(refused.exception.code, "CQ_ATTACHMENT")
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'", [topic]))
