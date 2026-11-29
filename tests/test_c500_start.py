"""An independent Policy Suggestion owns its words, origin and durable end."""
from uuid import uuid4, uuid5

from django.test import TransactionTestCase

from src.intevia.services import discussion, discussion_posts, policy_proposals as proposals
from tests.test_c500_signature import reviewed


class StartTests(TransactionTestCase):
    def test_starts_and_alternatives_leave_separate_receipts(self):
        signed = reviewed(self)
        first = proposals.start_revision(title="First revision", **signed)
        self.assertEqual(proposals.start_revision(title="First revision", **signed), first)
        other = proposals.start_revision(title="Another revision", alternative_to=first,
            **(signed | {"wording": "Different wording", "request_uuid": uuid4()}))
        row, = discussion._rows("SELECT alternative_to FROM public.core_policyproposalstart WHERE thread_uuid=%s", [other])
        self.assertEqual(row["alternative_to"], first)
        scope = {k: signed[k] for k in ("credential", "organism_uuid", "circle_uuid")}
        page = discussion_posts.read_thread(**scope, thread_uuid=first)
        self.assertNotIn(signed["wording"], page["posts"][0]["markdown"])
        key = uuid4()
        self.assertEqual(proposals.withdraw_revision(**scope, thread_uuid=first, request_uuid=key), key)
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_policyproposalend WHERE thread_uuid=%s", [other]))

    def test_hide_opening_ends_once_and_restore_keeps_the_ending(self):
        signed = reviewed(self)
        thread = proposals.start_revision(title="Consider these changes", **signed)
        scope = {k: signed[k] for k in ("credential", "organism_uuid", "circle_uuid")}
        page = discussion_posts.read_thread(**scope, thread_uuid=thread)
        coords = dict(**scope, thread_uuid=thread, category_uuid=page["topic"]["category_uuid"])
        reply = uuid4()
        discussion_posts.reply(**coords, post_uuid=reply, request_uuid=uuid4(), markdown="Why now?")
        discussion_posts.set_post_hidden(**coords, post_uuid=reply, request_uuid=uuid4(), hidden=True)
        query = "SELECT reason FROM public.core_policyproposalend WHERE thread_uuid=%s"
        self.assertFalse(discussion._rows(query, [thread]))
        opening = uuid5(signed["request_uuid"], "opening")
        discussion_posts.set_post_hidden(**coords, post_uuid=opening, request_uuid=uuid4(), hidden=True)
        discussion_posts.set_post_hidden(**coords, post_uuid=opening, request_uuid=uuid4(), hidden=False)
        self.assertEqual(discussion._rows(query, [thread]), [{"reason": "HIDE"}])
