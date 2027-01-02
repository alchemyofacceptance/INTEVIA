"""Hidden boundaries of the signed payment-edit confirmation on a selected Policy."""

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse

from core import discussion_edit, policy_suggestions as page, voting_policy_pages
from src.intevia.services import bundled_ballots, discussion


class PaymentEditBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.org, self.circle, self.thread, binding = (uuid4() for _ in range(4))
        self.url = reverse("bundle_policy", args=(self.org, self.circle, self.thread)) + f"?policy={binding}"
        self.actor = SimpleNamespace(pk=7, access_epoch=1)
        self.session = SimpleNamespace(session_key=uuid4().hex)
        self.payment = {"version_uuid": uuid4(), "post_uuid": uuid4(), "markdown": "Repair the door."}
        policy = dict(binding=binding, issuer=self.org, inherited=False, class_name="POLICY",
                      content="[#approval] Ask the Treasurer.", version=1, version_number=1, library_reference="treasurer-duties")
        board = dict(circle_uuid=self.circle, organism_id=self.org)
        self.enterContext(patch.object(page.proposals, "destination", return_value=(self.actor, board)))
        self.enterContext(patch.object(page.proposals, "current_basis", return_value=True))
        self.enterContext(patch.object(page.library_laws, "our_laws", return_value={"laws": [policy]}))
        self.enterContext(patch.object(page.library_laws, "law_display_rows",
                                       return_value=[dict(title="Duties", binding=binding, version_number=1)]))
        self.enterContext(patch.object(page.policy_work, "revision_access", return_value={"author_ids": []}))
        self.enterContext(patch.object(page.policy_work, "contributor_rows", return_value=[]))
        self.enterContext(patch.object(page, "policy_display_parts", return_value=[]))
        # This Policy is not the Board's voting Policy, which has its own draft.
        self.enterContext(patch.object(voting_policy_pages, "instead", return_value=None))
        self.enterContext(patch.object(bundled_ballots, "payment_preview", return_value=self.payment))
        self.form = self.enterContext(patch.object(bundled_ballots, "form"))
        self.gate = self.enterContext(patch.object(discussion_edit, "payment_edit_link", return_value="/editor/"))
        self.enterContext(patch.object(page, "render", side_effect=lambda request, name, ctx, status=200: (status, ctx)))
        self.review = self.visit()[1]["review"]
        self.words = "Ask two trustees.\nRecord the reason."
        status, context = self.visit("edit_payment", self.review)
        self.assertTrue(status == 200 and context.get("confirm_payment"),
                        "A real signed review with changed words must reach the payment confirmation first.")
        self.prompt = context["review"]

    def visit(self, action=None, token=None, words=None):
        factory = RequestFactory()
        request = factory.get(self.url) if not action else factory.post(self.url, {
            "action": action, "review": token, "text_0": self.words if words is None else words,
        })
        request.user, request.session = self.actor, self.session
        return page._compose(request, self.org, self.circle, self.thread, None, "/topic/", bundle=True)

    def test_discard_is_bound_to_the_payment_question_and_words(self):
        """A payment discard cannot be exchanged with a Policy choice or applied to newly changed words."""
        chooser = self.visit("choose", self.review)[1]["review"]
        for action, token in (("discard_payment", chooser), ("discard", self.prompt), ("submit", self.prompt)):
            with self.subTest(action=action):
                with self.assertRaises(discussion.DiscussionRefused,
                                       msg="A different signed action must not authorise this submission."):
                    self.visit(action, token)
        status, changed = self.visit("discard_payment", self.prompt, "Different words")
        self.assertTrue(status == 200 and changed.get("confirm_payment"),
                        "New words need their own confirmation before the payment editor can open.")
        sent = self.visit("discard_payment", self.prompt, self.words.replace("\n", "\r\n"))
        self.assertEqual((sent.status_code, sent.url), (303, "/editor/"),
                         "A matching decision must redirect only to the freshly authorised editor.")
        self.assertFalse(self.form.called, "A confirmation must never form the bundled vote.")

    def test_discard_requires_fresh_edit_authority(self):
        """The previous offer to edit grants no authority after the payment edit gate closes."""
        self.gate.return_value = None
        with self.assertRaises(discussion.DiscussionUnavailable,
                               msg="The editor must be withheld when the author can no longer edit."):
            self.visit("discard_payment", self.prompt)
        self.assertFalse(self.form.called, "Refused editing must never add the Policy change.")

    def test_confirmation_cannot_outlive_the_reviewed_opening(self):
        """Changing only the payment opening invalidates the earlier signed discard."""
        self.payment["version_uuid"] = uuid4()
        denied = self.visit("discard_payment", self.prompt)
        self.assertEqual(denied[0] if isinstance(denied, tuple) else denied.status_code, 409,
                         "A newer payment must stop the old discard before the editor opens.")
        self.assertFalse(self.form.called, "A stale review must leave the vote untouched.")
