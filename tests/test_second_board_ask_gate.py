"""The wider asking place is confined to the laws the database recognises."""
from unittest.mock import patch

from django.test import SimpleTestCase

from core import policy_add


class SecondBoardAskGateTests(SimpleTestCase):
    def test_a_coordinator_without_a_seat_uses_only_the_allowed_laws(self):
        """A Policy and a recognised election rule pass; an unrelated Bylaw does not."""
        with patch.object(policy_add, "board_place", return_value=None), \
             patch.object(policy_add.first_laws, "question", side_effect=[{"title": "Election"}, None]):
            self.assertTrue(policy_add._again_allowed(None, None, {"law_class": "POLICY"}))
            self.assertTrue(policy_add._again_allowed(None, None, {"law_class": "BYLAW", "reference": "election"}))
            self.assertFalse(policy_add._again_allowed(None, None, {"law_class": "BYLAW", "reference": "other"}))

    def test_a_coordinator_with_a_seat_keeps_the_existing_route(self):
        """A seated Coordinator may still put another Bylaw back to the Board."""
        with patch.object(policy_add, "board_place", return_value=("board", "category")):
            self.assertTrue(policy_add._again_allowed(None, None, {"law_class": "BYLAW"}))
