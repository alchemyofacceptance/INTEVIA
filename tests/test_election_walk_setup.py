"""The election walk's sample organisation: where it refuses, and that an election can be called in it."""
from io import StringIO
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase

from core import models
from core.management.commands import setup_alpha_trustee as setup
from core.management.commands import setup_election_walk as walk
from src.intevia.services import cq, election_pages, elections
from src.intevia.services import organism_role_definition_service as definitions


class ElectionWalkBoundaryTests(SimpleTestCase):
    def test_it_refuses_on_a_hosted_site(self):
        """On the test site or Production the command stops before it reads or writes anything."""
        with patch.dict(os.environ, {"FLY_APP_NAME": "intevia-alpha-test"}):
            with self.assertRaisesMessage(CommandError, "never runs on the test site or on Production"):
                call_command("setup_election_walk", owned_database="x", inputs=Path("none.json"), stdout=StringIO())

    def test_it_refuses_a_database_that_is_not_disposable(self):
        """A database outside the disposable families is refused before anything is made."""
        name = "intevia_production"
        clean = {k: v for k, v in os.environ.items() if k not in walk.HOSTED}
        with patch.dict(os.environ, clean, clear=True), patch.dict(connection.settings_dict, NAME=name):
            with self.assertRaisesMessage(CommandError, "named disposable database does not qualify"):
                call_command("setup_election_walk", owned_database=name, inputs=Path("none.json"), stdout=StringIO())


class ElectionWalkSetupTests(TransactionTestCase):
    def test_the_sample_is_ready_for_the_board_to_elect_its_treasurer(self):
        """One run leaves three trustees, a vacant Treasurer's office and a rule the election planner accepts; a second run changes nothing."""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        inputs = Path(temporary.name) / "inputs.json"
        inputs.write_text(json.dumps({
            "accept_genesis_terms": True, "accept_founding_terms": True,
            "accounts": {key: {"password": token_urlsafe(32), "accept_terms": True}
                         for key in (*setup.ROOT_USERS, *setup.PEOPLE)}}), encoding="utf-8")

        def run():
            out = StringIO()
            call_command("setup_election_walk", owned_database=connection.settings_dict["NAME"],
                         inputs=inputs, stdout=out)
            return out.getvalue()

        def made():
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM public.core_organismlawbinding")
                return models.OrganismCommandReceipt.objects.count(), cursor.fetchone()[0]

        clean = {k: v for k, v in os.environ.items() if k not in walk.HOSTED}
        with patch.dict(os.environ, clean, clear=True):
            self.assertIn("Ready.", run())
            counts = made()
            self.assertIn("Ready.", run())
        self.assertEqual(made(), counts)

        owner = models.LivingOrganism.objects.get(platform_root=False)
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        founder = get_user_model().objects.get(username=setup.PEOPLE["founder"][0])
        scope = dict(credential=founder, organism_uuid=owner.organism_id)
        vacancy, = definitions.board_office_vacancies(owner.organism_id)
        self.assertFalse(vacancy.filled)
        settings = cq.settings(**scope)["settings"]
        self.assertEqual((settings["enabled"], settings["preparation_days"], settings["vote_days"]), (True, 1, 1))
        rule, = election_pages.office_rules(**scope, code=setup.TREASURER_CODE)
        proposal = elections.attachment(organism_uuid=owner.organism_id, binding_uuid=rule["binding_uuid"],
                                        version_id=rule["version_id"], provision=rule["provision"],
                                        place=setup.TREASURER_CODE)
        plan = election_pages.plan(**scope, circle_uuid=board.circle_uuid, proposal=proposal)["plan"]
        self.assertNotIn("reason", plan)
        self.assertEqual((plan["body"], plan["type"], plan["nomination"]), ("GOVERNANCE", "OFFICE", "C"))
