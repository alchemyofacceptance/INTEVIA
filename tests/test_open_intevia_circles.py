"""Direction 158: INTEVIA's own ten Circles open on a founded and born root, with its founder as Coordinator of each, once."""

from django.db import connection
from django.test import TransactionTestCase

from core import models
from core.management.commands import open_intevia_circles as opening
from src.intevia.services import root_circles
from tests import s015_0021_support as fixtures
from tests import test_root_organism as roots


class OpenInteviaCirclesTests(TransactionTestCase):
    successful = roots.RootOrganismTests.successful
    inventory_args = roots.RootOrganismTests.inventory_args

    def test_the_ten_open_with_the_founder_as_coordinator_of_each_and_a_second_press_opens_no_more(self):
        """TAR-1: WN3. INTEVIA's own born organisation opens its ten Circles, Support among them, with its Founder and Steward as the first Circle Coordinator of each. Pressing again opens no more and gives the first receipt."""
        lo, founder, _ = self.inventory_args()
        first = opening.open_circles(founder, lo)
        circles = models.Circle.objects.filter(parent_organism=lo)
        self.assertEqual([entry["name"] for entry in first.circles], [name for name, _ in root_circles.INVENTORY])
        self.assertEqual(circles.count(), 10)
        cut = fixtures.database_now()
        with connection.cursor() as cur:
            for circle in circles:
                cur.execute("SELECT ARRAY(SELECT person FROM public.circle_holders(%s,%s,%s))", [circle.pk, cut, cut])
                self.assertEqual(cur.fetchone()[0], [founder.pk], "The founder is the one Coordinator of each Circle.")
        again = opening.open_circles(founder, lo)
        self.assertEqual((again.batch_uuid, circles.count(), models.RootCircleBatch.objects.count()),
                         (first.batch_uuid, 10, 1))
