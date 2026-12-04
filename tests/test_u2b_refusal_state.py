"""Check the evidence behind private and uncertain Board responses."""

from contextlib import nullcontext
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse

from core import bundle_pages, independent_pages, policy_pages, policy_suggestions
from core import discussion_forms as forms, discussion_vote as vote
from src.intevia.services import discussion, library_laws, library_policy, policy_proposals, policy_work


class RefusalStateTests(SimpleTestCase):
    def setUp(self):
        self.org, self.circle, self.thread = uuid4(), uuid4(), uuid4()

    def request(self, name):
        url = reverse(name, args=(self.org, self.circle, self.thread))
        request = RequestFactory().post(url, {"vote_command": "reviewed"})
        request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
        request.resolver_match = resolve(url)
        return request

    def test_policy_write_state_does_not_grant_a_destination(self):
        """A false write flag remains a read failure and the final destination alone identifies a Board return."""
        request = self.request("discussion_put_forward")
        board = dict(board_org=self.org, board_circle=self.circle, policy_vote_intent="publish")
        topic = dict(topic={"thread_uuid": self.thread})
        board_url = reverse("board_discussion", args=(self.org, self.circle))
        topic_url = reverse("discussion_topic", args=(self.org, self.circle, self.thread))
        with patch.object(forms, "render", side_effect=lambda r, template, context, status: context):
            for flag in ({}, {"policy_vote_writing": False}):
                neutral = forms.refusal(request, "unknown", board | flag)
                self.assertEqual((neutral["effect"], neutral["next_url"], neutral["in_card_board"],
                                  neutral["neutral_return"]),
                                 ("This request started no vote.", reverse("f0-organisation"), False, True),
                                 "A failed read without its Topic must keep the sole neutral destination.")
                released = forms.refusal(request, "unknown", board | topic | flag)
                self.assertEqual((released["next_url"], released["in_card_board"]), (topic_url + "#vote", False),
                                 "The existing authorised Topic must remain the vote destination.")
            unknown = forms.refusal(request, "unknown", board | {"policy_vote_writing": True})
            self.assertEqual((unknown["effect"], unknown["next_url"], unknown["in_card_board"]),
                             ("A vote action may already be recorded.", board_url, True),
                             "An uncertain write must retain its warning and the admitted Board return.")

    def test_private_refusal_after_due_work_makes_no_claim_of_no_change(self):
        """Lost access after a due sweep cannot release the old Topic or deny prior work."""
        request = self.request("discussion_record_result")
        envelope = {"window": "reviewed"}
        before = ({"topic": {"title": "Withheld opening"}}, {"due_action": True, "due_head": "reviewed"})
        with patch.object(forms, "_envelope", return_value=envelope), \
             patch.object(forms, "_back_organisation", return_value=None), \
             patch.object(vote.cq, "catch_up") as sweep, \
             patch.object(vote, "_admitted_due", side_effect=[
                 vote.discussion.DiscussionUnavailable(), before, vote.discussion.DiscussionUnavailable()]):
            early = vote.submit(request, self.org, self.circle, self.thread, "RECORD_DUE")
            self.assertFalse(sweep.called, "A refused initial read must stop before due work.")
            late = vote.submit(request, self.org, self.circle, self.thread, "RECORD_DUE")
        self.assertEqual(sweep.call_count, 1, "Only the second request may reach the sweep.")
        self.assertContains(early, "This request changed nothing.", status_code=404,
                            msg_prefix="The refused initial check must report a known refusal.")
        self.assertNotContains(late, "changed nothing.", status_code=404,
                               msg_prefix="The private response after a sweep cannot rule out recorded work.")
        self.assertNotContains(late, "Withheld opening", status_code=404,
                               msg_prefix="Loss of access must not release the earlier Topic.")
        self.assertContains(late, "To protect privacy", status_code=404,
                            msg_prefix="An unavailable recheck must still give the private response.")

    def test_recovery_source_excludes_other_fields_and_preserves_literal_lines(self):
        """Recovery exposes only escaped member words, excluding submitted metadata and quotation identifiers."""
        from tests.test_f0_ui import Markup

        request = self.request("discussion_reply")
        words = "\n  <example> &amp; \n\nNext line  \n"
        quote, kind = str(uuid4()), "Excluded field value"
        response = forms.refusal(request, "unknown", entered={"markdown": words, "quote": quote, "type": kind})
        page = Markup(response.content.decode())
        sources = page.select("div", classes=("submission-text",))
        self.assertEqual([node["text"] for node in sources], [words],
                         "Leading, blank and trailing lines must survive without the surrounding notice.")
        self.assertFalse(page.select("example"), "Typed markup must remain literal text.")
        for withheld in (quote, kind):
            self.assertNotContains(response, withheld, status_code=503,
                                   msg_prefix="No other submitted field belongs in the recovery page.")


class PrivateFormTests(SimpleTestCase):
    def setUp(self):
        self.org, self.circle, self.thread = uuid4(), uuid4(), uuid4()
        self.topic = (self.org, self.circle, self.thread)
        self.revision = (self.org, uuid4(), 1)
        self.factory = RequestFactory()
        # These cases stop before a writer. The receipt journey separately
        # exercises a real write and rollback under the page transaction.
        for module in (policy_pages, policy_suggestions):
            self.enterContext(patch.object(module, "transaction", SimpleNamespace(atomic=nullcontext)))

    def check_denial(self, name, args, *writers):
        url = reverse(name, args=args)
        match = resolve(url)
        opening = "Opening this page changed nothing."
        refused = "This request changed nothing."
        sent = self.factory.post(url, {"action": "save", "words": "Withheld proposal"})
        for request, expected, other in ((self.factory.get(url), opening, refused),
                                         (self.factory.head(url), opening, refused),
                                         (self.factory.post(url, {}), refused, opening),
                                         (sent, refused, opening)):
            with self.subTest(route=name, args=args, method=request.method, size=len(request.body)):
                request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
                request.resolver_match = match
                response = unwrap(match.func)(request, **match.kwargs)
                for writer in writers:
                    writer.assert_not_called()
                self.assertContains(response, expected, count=1, status_code=404,
                                    msg_prefix=f"{name} must report the confirmed private outcome once.")
                for text in (other, "Withheld proposal"):
                    self.assertNotContains(response, text, status_code=404,
                                           msg_prefix=f"{name} must withhold the other effect and submitted words.")

    def test_bundle_edit_denied_before_change(self):
        """Neither refused part of a bundle can reach the editor or release its words."""
        with patch.object(policy_proposals, "_admit", side_effect=discussion.DiscussionUnavailable()), \
             patch.object(bundle_pages.bundles, "edit") as writer:
            for part in ("payment", "policy"):
                self.check_denial("bundle_edit", (*self.topic, part), writer)

    def test_split_denied_before_division(self):
        """A refused split leaves the pair together even when the submitted form is empty."""
        with patch.object(policy_proposals, "_admit", side_effect=discussion.DiscussionUnavailable()), \
             patch.object(bundle_pages.bundles, "divide") as writer:
            self.check_denial("bundle_split", self.topic, writer)

    def test_independent_action_denied_before_command(self):
        """An inaccessible personal Suggestion cannot be changed, copied or put forward."""
        with patch.object(policy_proposals, "_admit", side_effect=discussion.DiscussionUnavailable()), \
             patch.object(independent_pages.independent, "put_forward") as forward, \
             patch.object(independent_pages.independent, "suggest") as suggest:
            for operation in ("change", "copy", "forward"):
                self.check_denial("independent_action", (*self.topic, operation), forward, suggest)

    def revision_page(self, access):
        page = {"law": {}, "status": "In force now"}
        self.enterContext(patch.object(library_laws, "our_law_version_page", return_value=page))
        self.enterContext(patch.object(policy_work, "revision_access", return_value=access))
        return self.enterContext(patch.object(library_policy, "draft_policy"))

    def test_revision_denied_before_legacy_lookup(self):
        """A withheld revision cannot look up a receipt or create a draft."""
        writer = self.revision_page(None)
        with patch.object(policy_pages, "_legacy_receipt") as lookup:
            self.check_denial("policy_revise", self.revision, writer, lookup)

    def test_revision_denied_at_destination(self):
        """A refused Board destination cannot turn a retired submission into a new version."""
        writer = self.revision_page({"reader": 1})
        with patch.object(policy_pages, "_legacy_receipt", return_value=None), \
             patch.object(policy_proposals, "destination", side_effect=discussion.DiscussionUnavailable()) as gate:
            self.check_denial("policy_revise", self.revision, writer)
            self.assertEqual(gate.call_count, 4, "Both visits and both submissions must reach the Board gate.")

    def test_unavailable_receipt_never_declares(self):
        """A private draft read denial stops the declaration before any claim is made."""
        with patch.object(policy_work, "draft_receipt", side_effect=library_laws.LawReadUnavailable()), \
             patch.object(library_policy, "declare_authorship") as writer:
            self.check_denial("policy_draft_receipt", (self.org, "draft", 2), writer)

    def test_suggestion_denied_before_either_writer(self):
        """Every refused entry to the composer leaves both the standalone and joint records alone."""
        with patch.object(policy_proposals, "destination", side_effect=discussion.DiscussionUnavailable()), \
             patch.object(policy_proposals, "start_revision") as start, \
             patch.object(bundle_pages.bundles, "form") as form:
            for name, args in (("policy_suggestion", (self.org,)), ("bundle_policy", self.topic),
                               ("alternative_policy_suggestion", self.topic),
                               ("result_policy_suggestion", (*self.topic, uuid4()))):
                self.check_denial(name, args, start, form)
