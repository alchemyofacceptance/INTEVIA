"""Direction 488, part 2: which budgets a press spends. No database: the counter itself is stood in for."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, SimpleTestCase

from core.accounts import common


class WhichBudgetsAPressSpendsTests(SimpleTestCase):
    def spent(self, purpose):
        taken = []
        with patch.object(common, "take", side_effect=lambda key, budget, now, until: taken.append(
                (budget, round((until - now).total_seconds() / 60))) or True), \
             patch.object(common, "database_now", return_value=datetime(2026, 12, 28, tzinfo=timezone.utc)), \
             patch.object(common, "transaction", MagicMock()):
            self.assertIsNone(common.entry_wait(RequestFactory().post("/"), purpose, account="one",
                                                destination="one@example.invalid"))
        return sorted(taken)

    def test_joining_spends_no_hour_or_day_of_the_shared_address(self):
        """One address is everybody behind it. It keeps its 15 minutes. The email address keeps its hour and day."""
        self.assertEqual(self.spent("join"), [(8, 15), (8, 15), (10, 60), (25, 1440), (30, 15)])

    def test_applying_is_unchanged(self):
        """An applicant is signed in and has their own budget beside the address's."""
        self.assertEqual(self.spent("apply"), [(10, 60), (25, 1440), (60, 60), (200, 1440)])
