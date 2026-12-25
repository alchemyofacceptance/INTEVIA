"""A trustee is nominated for an office from the real page, accepts, and each press can be made twice."""
from io import StringIO
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import Client, TransactionTestCase
from django.urls import reverse

from core import election_rule, models
from tests import cq_authority_support
from core.management.commands import setup_alpha_trustee as setup
from core.management.commands import setup_election_walk as walk
from core.session import SESSION_ACCESS_EPOCH_KEY, SESSION_IDENTITY_KEY, SESSION_STARTED_AT_KEY
from src.intevia.services import election_pages
from src.intevia.services.clock import database_now


class OfficeNominationTests(TransactionTestCase):
    def _signed_in(self, username):
        user = get_user_model().objects.get(username=username)
        identity = models.Identity.objects.get(credential=user)
        client = Client()
        client.force_login(user)
        session = client.session
        session[SESSION_IDENTITY_KEY] = str(identity.identity_id)
        session[SESSION_ACCESS_EPOCH_KEY] = identity.access_epoch
        session[SESSION_STARTED_AT_KEY] = int(database_now().timestamp())
        session.save()
        return user, identity, client

    def test_a_trustee_is_nominated_for_the_office_and_accepts_and_each_press_is_safe_twice(self):
        """Direction 173: the office's proposal goes first and alone, the election's act follows, nothing twice.

        The sample organisation's vacant office is the Treasurer's. The page and the commands are the same for
        the Chair.
        """
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        inputs = Path(temporary.name) / "inputs.json"
        inputs.write_text(json.dumps({
            "accept_genesis_terms": True, "accept_founding_terms": True,
            "accounts": {key: {"password": token_urlsafe(32), "accept_terms": True}
                         for key in (*setup.ROOT_USERS, *setup.PEOPLE)}}), encoding="utf-8")
        clean = {k: v for k, v in os.environ.items() if k not in walk.HOSTED}
        with patch.dict(os.environ, clean, clear=True):
            call_command("setup_election_walk", owned_database=connection.settings_dict["NAME"], inputs=inputs,
                         stdout=StringIO())
        owner = models.LivingOrganism.objects.get(platform_root=False)
        org = owner.organism_id
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE").circle_uuid
        office, = [row["role_uuid"] for row in election_rule.offices(org) if row["code"] == setup.TREASURER_CODE]
        founder, founding, asks = self._signed_in(setup.PEOPLE["founder"][0])
        _, nominee, answers = self._signed_in(setup.PEOPLE["trustee-two"][0])
        _, _, other = self._signed_in(setup.PEOPLE["trustee-three"][0])
        page = reverse("election_nominate", args=(org, office))
        # Main asks two questions: who may call this election (the Board's Coordinator), and who may put somebody
        # forward for an office (an Organisation Coordinator). The founder is given both. The third trustee has
        # neither: their page says who can, shows no button, and a press sent anyway records nothing.
        cq_authority_support.appoint_board_coordinator(
            owner, models.Circle.objects.get(circle_uuid=board), nominee, founding)
        without = other.get(page)
        self.assertContains(without, "Only the Board&#x27;s Coordinator can open nominations for this office.")
        self.assertContains(without, "Only an Organisation Coordinator can put somebody forward for an office.")
        self.assertContains(without, setup.PEOPLE["founder"][1])
        self.assertNotContains(without, "Nominate for Treasurer</button>")
        refused = other.post(page, {"key": str(uuid4()), "person": str(nominee.identity_id)})
        self.assertEqual(refused.status_code, 409)
        self.assertIsNone(election_pages.open_call(credential=founder, organism_uuid=org, code=setup.TREASURER_CODE))
        # With both roles, the founder is shown the button.
        self.assertContains(asks.get(page), "Nominate for Treasurer</button>")
        press = {"key": str(uuid4()), "person": str(nominee.identity_id), "statement": "Careful with money."}

        # Made: the election is called, the office's proposal is made, and the nomination cites it.
        self.assertEqual(asks.post(page, press).status_code, 303)
        called = election_pages.open_call(credential=founder, organism_uuid=org, code=setup.TREASURER_CODE)
        thread = called["thread_uuid"]

        def rows():
            return election_pages.nominations(credential=founder, organism_uuid=org, thread_uuid=thread,
                                              circle_uuid=board)["rows"]

        def proposals():
            return models.ContextualRoleAssignmentStateEvent.objects.filter(
                action="PROPOSE", assignment__role_definition__role_uuid=office).count()

        row, = rows()
        self.assertEqual((row["person"], row["accepted"]), (nominee.identity_id, False))
        self.assertIsNotNone(row["assignment"])
        self.assertEqual(proposals(), 1)

        # Pressed twice: the same form again, and a fresh one. One nomination and one proposal still.
        self.assertEqual(asks.post(page, press).status_code, 303)
        self.assertEqual(asks.post(page, press | {"key": str(uuid4())}).status_code, 303)
        self.assertEqual((len(rows()), proposals()), (1, 1))
        self.assertContains(asks.get(page), "Asked, and has not answered yet")

        # Accepted, from the election's Topic, and pressed twice.
        accept = reverse("election_accept", args=(org, board, thread))
        topic = answers.get(reverse("discussion_topic", args=(org, board, thread))).content.decode()
        form = re.search(r'<form[^>]*action="%s".*?</form>' % re.escape(accept), topic, re.S)
        self.assertIsNotNone(form, "The nominee's Accept button is on the election's Topic.")
        command = re.search(r'name="command" value="([^"]+)"', form.group(0)).group(1)
        for _ in range(2):
            self.assertEqual(answers.post(accept, {"command": command}).status_code, 303)
        row, = rows()
        self.assertTrue(row["accepted"])
        self.assertEqual(models.OfficeAppointmentConsent.objects.filter(
            assignment__assignment_uuid=row["assignment"], action="CONSENT").count(), 1)
        self.assertContains(asks.get(page), "Accepted")
