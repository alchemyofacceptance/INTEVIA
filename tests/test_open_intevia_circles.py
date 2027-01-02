"""Direction 158: INTEVIA's own ten Circles open on a founded and born root, with its founder as Coordinator of each, once."""

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TransactionTestCase

from core import models
from core.management.commands import found_intevia, open_intevia_circles as opening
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

    def test_interrupted_receipt_does_not_deny_the_opening(self):
        """An interrupted receipt still acknowledges the committed batch of ten Circles."""
        lo, founder, _ = self.inventory_args()
        # Stopped at the code, before anything was asked: he is told so, and no operator is named.
        with patch.object(found_intevia, "_this_pc"), patch.object(found_intevia, "_pc_session"), \
                patch.object(opening, "_examine", return_value=([], founder, lo, None)), \
                patch.object(found_intevia, "confirm"), patch.object(found_intevia, "prove", side_effect=KeyboardInterrupt), \
                self.assertRaisesMessage(CommandError, "REFUSED. You stopped the command. Nothing was opened."):
            call_command("open_intevia_circles", "--stage", "pc", "--open", "--founder",
                         founder.canonical_username, stdout=StringIO())
        with patch.object(found_intevia, "_this_pc"), patch.object(found_intevia, "_pc_session"), \
                patch.object(opening, "_examine", return_value=([], founder, lo, None)), \
                patch.object(found_intevia, "confirm"), patch.object(found_intevia, "prove"), \
                patch.object(opening, "_receipt", side_effect=KeyboardInterrupt), self.assertRaises(CommandError) as caught:
            call_command("open_intevia_circles", "--stage", "pc", "--open", "--founder",
                         founder.canonical_username, stdout=StringIO())
        self.assertEqual(models.Circle.objects.filter(parent_organism=lo).count(), 10)
        self.assertTrue(str(caught.exception).startswith("OPENED."), str(caught.exception))

    def test_the_alpha_on_one_pc_opens_the_ten_by_the_same_command(self):
        """Direction 248. On the Alpha on one PC the command checks, asks for OPEN and the founder's proof, and opens the ten once. Anywhere else the PC's stage is refused."""
        lo, founder, _ = self.inventory_args()

        def run(action, *answers):
            out = StringIO()
            with patch("builtins.input", side_effect=answers):
                try:
                    call_command("open_intevia_circles", "--stage", "pc", action, "--founder", founder.canonical_username, stdout=out)
                except CommandError as refusal:
                    return out.getvalue() + str(refusal)
            return out.getvalue()

        circles = models.Circle.objects.filter(parent_organism=lo)
        self.assertIn(found_intevia.NOT_THIS_PC, run("--open", "OPEN"))
        ready = [(True, "The founder's account is ready.")]
        with patch.object(found_intevia, "_this_pc"), patch.object(found_intevia, "_pc_session"), \
                patch.object(found_intevia, "_account", return_value=(ready, founder)), \
                patch.object(found_intevia, "prove") as proved:
            self.assertIn("This is the Alpha on this PC", run("--check"))
            self.assertIn("READY  stage=pc", run("--check"))
            self.assertIn("The opening was not accepted.", run("--open", "open", "open", "open"))
            self.assertEqual((circles.count(), proved.call_count), (0, 0))
            self.assertIn("OPENED  stage=pc  app=intevia-alpha-on-this-pc", run("--open", "OPNE", "OPEN"))
            self.assertEqual((circles.count(), proved.call_count), (10, 1))
            self.assertIn("ALREADY OPEN  stage=pc", run("--open"))
            self.assertEqual(circles.count(), 10)
