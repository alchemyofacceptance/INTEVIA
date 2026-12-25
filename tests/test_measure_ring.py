"""The progress ring on a measure card has INTEVIA's shine and shade (direction 142, box 1; ruling WE3)."""

from django.template.loader import render_to_string
from django.test import SimpleTestCase


class MeasureRingTests(SimpleTestCase):
    def test_a_ring_with_progress_is_drawn_in_three_layers_and_an_empty_ring_in_none(self):
        """TAR-1: WE3. A measure with progress has its arc, a shine and a shade of the same length; a measure at nought has the track alone."""
        figure = {"title": "Articles checked", "value": "12", "cap": "14", "tone": "pending", "ring_tone": "answered",
                  "note": "2 still to check", "percent": "86%", "arc": "86"}
        drawn = render_to_string("core/components/education_measures.html", {"figures": [figure]})
        for layer in ("ring-segment glass answered", "ring-shine", "ring-shade"):
            self.assertEqual(drawn.count(f'class="{layer}"'), 1, layer)
        self.assertEqual(drawn.count('stroke-dasharray="86 100"'), 3)
        empty = render_to_string("core/components/education_measures.html", {"figures": [figure | {"arc": "0", "percent": "0%"}]})
        self.assertNotIn("ring-shine", empty)
        self.assertIn("ring-track", empty)
