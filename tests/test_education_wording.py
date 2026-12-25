"""Education wording and message cards: short card descriptions and one sentence per paragraph."""

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core import education_display as ui


class WordingTests(SimpleTestCase):
    def test_card_description(self):
        """U8B-W-01. A course card's description is plain words, cut at a whole word within 180 characters."""
        self.assertEqual(ui.summary("Read **this** [guide](/documents/1/) first."), "Read this guide first.")
        cut = ui.summary("word " * 60)
        self.assertTrue(cut.endswith("word…") and len(cut) <= 181, cut)

    def test_message_sentences(self):
        """U8B-W-02. A message card gives each sentence its own paragraph and can take a form's width."""
        html = render_to_string("core/components/notice.html", dict(
            kind="refusal", message="It may have been recorded. Check before trying again.",
            lines=["It may have been recorded.", "Check before trying again."], form_width=True))
        self.assertIn('class="notice refusal form-width" role="alert"', html)
        self.assertIn("<p>It may have been recorded.</p>", html)
        self.assertIn("<p>Check before trying again.</p>", html)
