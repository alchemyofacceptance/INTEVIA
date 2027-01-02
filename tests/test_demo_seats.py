from dataclasses import replace
from unittest.mock import patch
from django.test import TransactionTestCase
from core import demonstration as demo, models
from tests import test_law_acts as law


class DemoSeatTests(TransactionTestCase):
    def test_nine(self):
        service = law.formation.OrganismFormationService
        native = service.found_living_organism
        with patch.object(service,"found_living_organism",lambda svc,cmd:native(svc,replace(cmd,demonstration=True))):
            owner, founder = law.ordinary_birth(board_seats=9,offering_choice="FREE")
        with patch.object(demo,"panel",return_value={"total":9,"over":False}):
            demo.seat_all(owner,founder)
            demo.seat_all(owner,founder)
        self.assertEqual(models.CircleParticipation.objects.filter(circle__parent_organism=owner,
                         circle__kind="GOVERNANCE").count(),9)
        print("Nine seated including founder. Repeated press left nine.")
