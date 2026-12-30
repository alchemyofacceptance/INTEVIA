"""Hidden admission and exact-version boundaries for December unit 2a."""

from datetime import datetime, timezone
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, SimpleTestCase

from core import discussion_forms as forms, law_pages


class ReaderBoundaries(SimpleTestCase):
    def test_unreachable_board_releases_no_occupancy(self):
        """U2A-03. A probationary reader outside the Board cannot learn whether either office is occupied."""
        user, org, circle = SimpleNamespace(pk=3), uuid4(), uuid4()
        scope = (SimpleNamespace(pk=7), 9, object(), "PROBATIONARY")
        with patch.object(forms, "atomic", nullcontext), \
             patch.object(forms.member_navigation, "_admitted_scope", return_value=scope), \
             patch.object(forms.member_navigation, "_probation_destinations", return_value={}), \
             patch.object(forms.discussion, "_rows", return_value=[{"id": 11, "circle_uuid": circle,
                                                                   "present": True}]) as rows:
            for chair in (True, False):
                with self.subTest(chair=chair):
                    rows.reset_mock()
                    self.assertFalse(forms._occupied(user, org, circle, chair=chair),
                                     "Withheld Board membership must not expose office availability.")
                    self.assertEqual(rows.call_count, 1, "Stop before reading an unreleased office.")

    def test_no_partial_or_rounded_law(self):
        """U2A-04. Ambiguous, mixed or inexact limits cannot be presented as a complete adopted rule."""
        cases = (
            '{"board_makeup":{"minimum":1,"minimum":3}}',
            '{"board_makeup":{"minimum":3},"board_makeup":{"maximum":5}}',
            '{"board_makeup":{"minimum":3},"committee_work":{}}',
            '{"board_makeup":{"minimum":3,"other":5}}',
            '{"board_makeup":{"minimum":true}}',
            '{"board_makeup":{"minimum":null}}',
            '{"board_makeup":{"minimum":0}}',
            '{"board_makeup":{"minimum":1.0000000000000000001}}',
            '{"board_makeup":{"minimum":4,"maximum":3}}',
            '{"board_makeup":{"minimum":1e9999999}}',
            '{"board_makeup":{"minimum":NaN}}',
            '{"board_makeup":{"minimum":3}',
            '{"board_makeup":{"minimum":3},}',
            '[1, 2,]',
            "[" * 2048 + "0" + "]" * 2048,
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertIs(law_pages._version_words(source, [(None, source)]), False,
                              "A partial reading would misstate the version and hide recorded words.")
        # Preserve exact bound identity, including equality, before the page
        # decides whether to show the recorded text expanded or collapsed.
        for bounds, expected in (
            ('"maximum":7', "This version sets a maximum of 7 trustees for the Board."),
            ('"minimum":3,"maximum":7', "This version sets a minimum of 3 and a maximum of 7 trustees for the Board."),
            ('"minimum":5,"maximum":5', "This version sets the Board size at 5 trustees."),
            ('"minimum":1', "This version sets a minimum of 1 trustee for the Board."),
        ):
            source = '{"board_makeup":{' + bounds + '}}'
            with self.subTest(bounds=bounds):
                self.assertEqual(law_pages._version_words(source, [(None, source)]), expected,
                                 "The reading must preserve which exact limits the law sets.")
        exact = '{"board_makeup":{"minimum":9007199254740993.0}}'
        self.assertEqual(law_pages._version_words(exact, [(None, exact)]),
                         "This version sets a minimum of 9007199254740993 trustees for the Board.",
                         "A whole number must survive beyond binary floating-point precision.")

    def test_a_withheld_payment_cannot_drive_the_explanation(self):
        """U2A-05. Protected payment text cannot alter the summary or be exposed by the law disclosure."""
        body = '{"board_makeup":{"maximum":7}}'
        for value in (body, "A private payment"):
            source = "[#payment-result] " + value
            with self.subTest(value=value), patch.object(law_pages.policy_work, "cited_payment", return_value=None):
                parts = law_pages.law_display_parts(object(), uuid4(), source)
                self.assertEqual(parts, [("payment-result", None)], "Withheld wording must stay out of released parts.")
                self.assertIsNone(law_pages._version_words(source, parts),
                                  "A protected clause must not even select a different explanation.")
        self.assertIs(law_pages._version_words("# Policy\n" + body, [(None, body)]), False,
                      "Removing a heading for display cannot turn a mixed document into a machine law.")

    def test_refused_proposal_is_not_a_form_error(self):
        """U2A-07. A refused Suggestion retains its reason, effect and help without a form correction."""
        from inspect import unwrap

        from core import independent_pages as pages

        org, circle, thread = uuid4(), uuid4(), uuid4()
        request = RequestFactory().post("/", {"review": "reviewed", "text_0": "New wording.", "affirm": "yes"})
        request.user = SimpleNamespace(pk=7, is_authenticated=True, get_full_name=lambda: "Reader")
        request.resolver_match = None
        row = dict(eligible=True, is_current=True, alternative=False, purpose="POLICY",
                   show_words=True, wording="Current wording.", credits=[])
        envelope = dict(version=str(uuid4()), request=str(uuid4()), confirmation={"from_law": False})
        reason = "The Policy has changed. Open its current version to start a revision."
        help_line = "Ask the Chair for help."
        with patch.object(pages.policy_proposals, "_admit", return_value=(request.user, {})), \
             patch.object(pages.independent, "read", return_value=row), \
             patch.object(pages.policy_work, "contributor_rows", return_value=[]), \
             patch.object(pages, "_envelope", return_value=envelope), \
             patch.object(pages, "reader_help", return_value=help_line), \
             patch.object(pages.independent, "suggest", side_effect=pages.policy_proposals.ProposalRefused(reason)):
            response = unwrap(pages.action)(request, org, circle, thread, "change")
        for text in (reason, "This request recorded no Suggestion.", help_line, "New wording."):
            self.assertContains(response, text, status_code=400)
        self.assertNotContains(response, "Correct the form", status_code=400)
        self.assertNotContains(response, "The form needs your attention.", status_code=400)

    def test_numbered_prose_has_no_machine_warning(self):
        """U2A-08. A numbered prose law keeps its wording without a machine warning or repeated title."""
        org, binding = uuid4(), uuid4()
        request = RequestFactory().get("/")
        request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
        # A signed-in request carries the reader, as the session's middleware gives it.
        request.intevia_identity = SimpleNamespace(pk=None, display_name="Reader")
        request.resolver_match = None
        owner = dict(organism_uuid=org, short_label="River Trust")
        body = "[1] The trustees decide together.\n[ ] Record the vote.\n{Organisation name} keeps the record."
        law = dict(issuer=org, binding=binding, version_number=1, content="# Decisions\n" + body,
                   library_reference="decisions", class_name="POLICY")
        mark = dict(title="Decisions", reference="decisions", display_class="Policy", class_name="POLICY")
        page = dict(law=law, display=mark, status="In force now", earlier=[], end_at=None, current_version=None)
        with patch.object(law_pages.transaction, "atomic", return_value=nullcontext()), \
             patch.object(law_pages.library_laws, "our_law_version_page", return_value=page), \
             patch.object(law_pages.member_navigation, "member_organisation_name", return_value=owner), \
             patch.object(law_pages.policy_work, "revision_access", return_value=None), \
             patch.object(law_pages, "adoption_disclosure", return_value=None), \
             patch.object(law_pages, "board_publication", return_value=None), \
             patch.object(law_pages, "office_return", return_value=None), \
             patch("core.service_project_review.law_page", return_value=None), \
             patch.object(law_pages, "_add_policy", return_value=None), \
             patch("src.intevia.services.record_check.open_laws", return_value=set()), \
             patch("core.founding.constitution_words.lineage", return_value=None), \
             patch("core.founding.constitution_words.for_founder", return_value=None), \
             patch("core.board_confirmation.status", return_value=None), \
             patch("core.board_confirmation.wrong_here", return_value=None), \
             patch("core.board_confirmation.corrected", return_value=None), \
             patch("core.templatetags.law_path.database_now", return_value=datetime(2026, 12, 29, tzinfo=timezone.utc)), \
             patch.object(law_pages.first_laws, "line_for_binding", return_value=None):
            # A Policy that is no constitution: no review, no Board confirmation, no lineage, and a reader who
            # records no Policy. The record of the law is not open to them. Each is what the page reads for such a law.
            response = law_pages.law_version(request, org, binding, 1)
        self.assertContains(response, body)
        self.assertContains(response, '<h1 class="record-heading page-title">Policy: Decisions</h1>', html=True)
        self.assertNotContains(response, "INTEVIA cannot show all of this law in plain words.")
        self.assertNotContains(response, "# Decisions")

    def test_prose_markers_do_not_mask_machine_records(self):
        """A prose marker releases no summary and cannot hide a later malformed machine provision."""
        for line in ("Trustees meet monthly.", "[1] Minutes", "[01] The Board meets monthly.",
                     "[-] item", "[1a] text", "[true story] text"):
            with self.subTest(line=line):
                parts = law_pages.law_text_parts(line)
                self.assertIsNone(law_pages._version_words(line, parts),
                                  "Prose must select neither a machine warning nor a summary.")
                self.assertEqual(parts, [(None, line)], "The recorded prose must remain intact.")
                for record in ('{"board_makeup":', '[1, 2,]', '[1, 2]', '{"board_makeup":{"minimum":3}}'):
                    mixed = line + "\r\n" + record
                    self.assertIs(law_pages._version_words(mixed, law_pages.law_text_parts(mixed)), False,
                                  "A later machine line must still prevent a partial reading.")
        for record in ("[01]", "[-]", "[1a]", "[true story]", "[1,] Minutes", "[1a", "[1]"):
            with self.subTest(record=record):
                self.assertIs(law_pages._version_words(record, [(None, record)]), False,
                              "A bare array or damaged record must retain its warning.")

    def test_line_endings_preserve_the_board_makeup_sentence(self):
        """U2A-09. A complete Board provision reads the same with stored or normalised line endings."""
        lines = ("{", '  "board_makeup": {"minimum": 3}', "}")
        expected = "This version sets a minimum of 3 trustees for the Board."
        for ending in ("\r\n", "\r"):
            source = ending.join(lines)
            stored = law_pages.law_text_parts(source)
            self.assertEqual(stored, [(None, source)], "The unmarked source must reach the reader unchanged.")
            for label, parts in (("LF projection", [(None, "\n".join(lines))]), ("stored source", stored)):
                with self.subTest(ending=ending, projection=label):
                    self.assertEqual(law_pages._version_words(source, parts), expected,
                                     "A line ending alone must not turn a complete version into mixed text.")

    def test_policy_read_failure_before_topic_release(self):
        """U2A-10. A failed Policy read before Topic release reports no vote and offers only a neutral return."""
        from django.db import DatabaseError
        from django.urls import resolve, reverse

        from core import discussion_vote
        from tests.test_f0_ui import Markup

        org, circle, thread = uuid4(), uuid4(), uuid4()
        path = reverse("discussion_put_forward", args=(org, circle, thread))
        request = RequestFactory().post(path, {"vote_command": "reviewed"})
        request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
        request.resolver_match = resolve(path)
        envelope = {"request": str(uuid4()), "confirmation": {"intent": "publish"}}
        with patch.object(forms, "_envelope", return_value=envelope), \
             patch.object(discussion_vote.transaction, "atomic", return_value=nullcontext()), \
             patch.object(discussion_vote.discussion, "_actor"), \
             patch.object(discussion_vote.cq, "_lock"), \
             patch.object(forms, "_read_page", side_effect=DatabaseError()) as read:
            response = discussion_vote.submit(request, org, circle, thread, "INITIATE")
        read.assert_called_once_with(request.user, org, circle, thread)
        self.assertEqual(response.status_code, 503)
        page = Markup(response.content.decode())
        self.assertEqual([h["text"] for h in page.select("h1")], ["The page could not be shown."])
        card, = page.select("div", role="alert")
        self.assertEqual([p["text"].strip() for p in page.select("p", within=card)], [
            "The record could not be read just now.", "This request started no vote.",
            "Your organisations in INTEVIA", "If you need help, contact an Organisation Coordinator.",
        ], "A failed read must not suggest that a vote might have been recorded.")
        link, = page.select("a", within=card)
        self.assertEqual(link["attrs"]["href"], reverse("f0-organisation"))
        self.assertFalse(any(str(thread) in a["attrs"].get("href", "") for a in page.select("a")),
                         "The address cannot supply a Topic link.")
