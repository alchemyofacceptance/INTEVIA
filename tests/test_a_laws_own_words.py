"""A law's page never shows words that are not the law (direction 239, point 1), and a charter's line belongs to its own text alone."""
from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import resolve, reverse

from core import board_confirmation, law_pages
from src.intevia.services import charter_entry, inherited_laws, library_laws, root_genesis
from tests import root_genesis_support

STAMP = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
WORDS = "A Board has at least three people."
MINIMUM = {"board_makeup": {"minimum": 3}, "title": "The minimum of three", "words": WORDS}
# An approved minimum, as release 1 pins the real one: its name, its class and its exact text (direction 248).
APPROVED = inherited_laws.ApprovedLaw("a-rule-for-the-board", "sample.json", len(json.dumps(MINIMUM)),
                                      sha256(json.dumps(MINIMUM).encode()).hexdigest(), "ARTICLE", "0" * 64)


class ALawsOwnWords(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(inherited_laws, "PLATFORM_MINIMUM", APPROVED))
        self.root = root_genesis.execute(root_genesis_support.command()).organism_id

    def law(self, issuer, document):
        return dict(binding=uuid4(), issuer=issuer, scope_kind="PLATFORM", version_number=1, library_reference="a-rule-for-the-board", class_name="ARTICLE",
                    display_class="Article", content=json.dumps(document), decision_route="CQ_GOVERNANCE_CIRCLE",
                    in_force_from=STAMP, adoption_recorded_at=STAMP)

    def page(self, law):
        # The version page itself, with only the reads around the law answered here.
        org = uuid4()
        mark, = library_laws.law_display_rows(org, [law])
        request = RequestFactory().get(reverse("organisation_law_version", args=[org, law["binding"], 1]))
        request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Test reader")
        request.intevia_identity = SimpleNamespace(colour_mode="light", display_name="Test reader")
        match = request.resolver_match = resolve(request.path)
        with patch.object(law_pages, "_add_policy", return_value=None), \
             patch.object(law_pages.first_laws, "line_for_binding", return_value=None), \
             patch.object(board_confirmation, "status", return_value=None), \
             patch.object(board_confirmation, "corrected", return_value=None), \
             patch.object(board_confirmation, "wrong_here", return_value=None), \
             patch.object(law_pages.transaction, "atomic", return_value=nullcontext()), \
             patch.object(law_pages.member_navigation, "member_organisation_name",
                          return_value={"organism_uuid": org, "full_name": "Alder Beck Community Trust", "short_label": "Alder Beck"}), \
             patch.object(law_pages, "adoption_disclosure", return_value=dict(
                 body="Board", route="Board vote", in_force_from=STAMP, recorded=STAMP)), \
             patch.object(library_laws, "our_law_version_page", return_value=dict(
                 law=law, status="In force now", display=mark, earlier=[], end_at=None, current_version=None, evaluated_at=STAMP)):
            return mark, match.func(request, **match.kwargs).content.decode()

    def test_only_the_single_platform_provision_can_be_replaced(self):
        """An identical local act and a newly pinned text with a second provision retain their wording."""
        local = self.law(self.root, MINIMUM) | {"scope_kind": "LIVING_ORGANISM"}
        self.assertIn("board_makeup", self.page(local)[1])
        from dataclasses import replace
        for extra in ({"quorum": "Two."}, {"board_makeup": {"minimum": 4}},
                      {"board_makeup": {"minimum": 3, "maximum": 7}}):
            row = self.law(self.root, MINIMUM | extra)
            data = row["content"].encode()
            slot = replace(APPROVED, size=len(data), digest=sha256(data).hexdigest())
            with self.subTest(extra=extra), patch.object(inherited_laws, "PLATFORM_MINIMUM", slot):
                display, html = self.page(row)
                self.assertEqual(display["short"], "")
                self.assertIn("board_makeup", html)

    def test_another_organisations_law_is_shown_whole(self):
        """An organisation's own law that looks like INTEVIA's minimum, and holds another rule beside its words, is shown whole on its page. The laws list takes no line from it."""
        for document in (MINIMUM, MINIMUM | {"quorum": "The Chair alone may close a vote."}):
            with self.subTest(document=document):
                law = self.law(uuid4(), document)
                mark, page = self.page(law)
                self.assertEqual((mark["words"], mark["short"]), ("", ""))
                self.assertIn("board_makeup", page)
                self.assertEqual("The Chair alone may close a vote." in page, "quorum" in document)

    def test_intevias_own_minimum_reads_as_its_words_and_only_while_it_holds_nothing_else(self):
        """INTEVIA's own minimum reads as the words the Human Governor approved. If its text ever held another rule, or another number, the whole text would stand."""
        mark, page = self.page(self.law(self.root, MINIMUM))
        self.assertEqual((mark["words"], mark["short"]), (WORDS, WORDS))
        self.assertIn(WORDS, page)
        self.assertNotIn("board_makeup", page)
        for more in ({"quorum": "Two."}, {"board_makeup": {"minimum": 3, "maximum": 5}}, {"board_makeup": {"minimum": 4}}):
            with self.subTest(more=more):
                mark, page = self.page(self.law(self.root, MINIMUM | more))
                self.assertEqual(mark["short"], "")
                self.assertIn("board_makeup", page)

    def test_another_of_intevias_laws_with_the_same_shape_is_shown_whole(self):
        """Direction 248. The words stand in for the text of the one approved law alone. INTEVIA's own law by another name, or of another class, is shown whole."""
        for change in ({"library_reference": "sample:committee:rules"}, {"class_name": "BYLAW"}):
            with self.subTest(change=change):
                mark, page = self.page(self.law(self.root, MINIMUM) | change)
                self.assertEqual((mark["words"], mark["short"]), ("", ""))
                self.assertIn("board_makeup", page)


class ACharterLine(SimpleTestCase):
    def test_a_later_version_does_not_keep_the_line(self):
        """Each charter's line is for the exact ratified text, kept under its own reference. A later version, or the same text under another reference, has no line."""
        self.assertTrue(charter_entry.CHARTERS)
        for charter in charter_entry.CHARTERS:
            text = (Path(charter_entry._DOCUMENTS) / charter.filename).read_bytes().decode("utf-8")
            with self.subTest(charter=charter.resource):
                self.assertEqual(charter_entry.in_short(charter.resource, text), charter.short)
                self.assertIsNone(charter_entry.in_short(charter.resource, text + "\nA later version."))
                self.assertIsNone(charter_entry.in_short("intevia:charter:another", text))

    def test_charters_draw_headings_lists_and_quotes_without_changing_the_source(self):
        """Both charter texts render with their words and stay unchanged."""
        from core.templatetags.law_render import law_formatted
        for charter in charter_entry.CHARTERS:
            source = (Path(charter_entry._DOCUMENTS) / charter.filename).read_text(encoding="utf-8")
            original = source[:]
            with self.subTest(charter=charter.resource):
                result = str(law_formatted(source))
                self.assertIn('<h2>', result)
                self.assertIn('<li>', result)
                self.assertIn('<blockquote>', result)
                self.assertEqual(source, original)

    def test_a_sum_and_a_sign_before_an_amount_stay_as_recorded(self):
        """Direction 543. No star of a sum and no "more than" sign is taken for a mark of the text."""
        from core.templatetags.law_render import law_formatted
        for source in ("A fee of 5*3*2 pounds.", "**Fees**\n\n2*3*4 pounds.", "> 50% of the trustees must agree.",
                       "# Fees\n\n> £50 needs two trustees."):
            self.assertEqual(law_formatted(source), source)
        self.assertIn("<blockquote>", str(law_formatted("> The Board decides.")))

    def test_literal_star_and_clause_number_remain_visible(self):
        """A literal star and an opening clause number survive formatting."""
        from core.templatetags.law_render import law_formatted
        from tests.test_f0_ui import Markup
        result = str(law_formatted('# A policy\n\n1. Keep the star * here.'))
        # The number stands in an element of its own. A person reads one line.
        self.assertEqual([item["text"] for item in Markup(result).select("li")], ['1. Keep the star * here.'])
