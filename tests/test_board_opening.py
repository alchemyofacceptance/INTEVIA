"""After the trustees are seated: what the Board's page says is still needed, and the Board opened on a real database."""

from datetime import date, datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4, uuid5

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase

from core import board_seats, models
from core.management.commands import setup_alpha_trustee as setup
from core.management.commands import setup_election_walk as walk

ORG = uuid4()
WHEN = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


class BoardOpeningWordsTests(SimpleTestCase):
    def test_the_page_says_what_is_still_needed_before_the_board_can_vote(self):
        """With too few trustees nothing is offered; with enough, voting is switched on first, then the Board is opened."""
        self.assertEqual(board_seats.next_step(2, 7, 3, None, False, False, ["trustee-2"]), ([], None))
        lines, press = board_seats.next_step(3, 7, 3, None, False, False, ["trustee-3"])
        self.assertEqual(press, "voting")
        self.assertIn("Voting is still off", lines[0])
        self.assertEqual(board_seats.next_step(3, 7, 3, None, True, False, ["trustee-3"])[1], "open")
        self.assertEqual(board_seats.next_step(3, 7, 3, None, True, True, ["trustee-3"]),
                         (["The Board is open and can vote."], None))

    def test_the_constitutions_smallest_and_largest_board_each_have_a_plain_sentence(self):
        """A constitution asking for five is not offered the opening at three, and a full Board says no seat is left."""
        self.assertEqual(board_seats.headline(3, 5, 5),
                         "Your Board has 3 of 5 trustees. It can vote once five have taken their seats.")
        lines, press = board_seats.next_step(3, 5, 5, 5, True, False, ["trustee-3"])
        self.assertEqual((lines, press), (["Your constitution asks for at least 5 trustees."], None))
        full, _ = board_seats.next_step(5, 5, 5, 5, True, True, [])
        self.assertIn("Every seat is filled or offered.", full)

    def test_a_trustee_the_members_chose_is_said_to_be_chosen_by_the_members(self):
        """Where the members chose the person, the page says so with the day, and never that the Coordinator appointed them."""
        board = {"org": ORG, "headline": "Your Board has 3 of 7 trustees.", "lines": [],
                 "chosen": [{"name": "Mira Alder", "by": "Chosen by the members on", "on": date(2026, 12, 12),
                             "until": False, "url": None}]}
        page = render_to_string("core/components/board_seats.html", {"board": board})
        self.assertIn("Mira Alder", page)
        self.assertIn("Chosen by the members on", page)
        self.assertIn("12 December 2026", page)
        self.assertNotIn("appointed by", page.lower())

    def test_a_declined_seat_is_shown_as_free_to_offer_again(self):
        """The Coordinator reads who declined and that the seat can be offered again; only they see the opening buttons."""
        board = {"org": ORG, "headline": "", "lines": [], "coordinator": True, "full": False, "press": "voting",
                 "voting_all": board_seats.VOTING_ALL, "people": [{"membership": 9, "name": "Kit Vale"}],
                 "apply_url": "/apply/", "declined": [{"name": "Kit Vale", "on": WHEN}], "offers": []}
        page = render_to_string("core/components/board_seats.html", {"board": board})
        self.assertIn("Kit Vale declined a seat on", page)
        self.assertIn("It can be offered again.", page)
        self.assertIn(">Kit Vale</option>", page)
        self.assertIn("Switch voting on", page)
        full = render_to_string("core/components/board_seats.html", {"board": dict(board, full=True)})
        self.assertIn("It can be offered again once a seat is free.", full)
        reader = render_to_string("core/components/board_seats.html", {"board": {"org": ORG, "headline": "", "lines": []}})
        self.assertNotIn("Switch voting on", reader)


class BoardOpeningJourneyTests(TransactionTestCase):
    def test_from_birth_two_more_trustees_are_seated_and_the_board_opens(self):
        """From the sample born with one trustee: two members are offered seats, accept and are seated; voting is switched on and the Board opens."""
        from src.intevia.services import circle_commands, cq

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
                         until="birth", stdout=StringIO())
        owner = models.LivingOrganism.objects.get(platform_root=False)
        users = get_user_model().objects

        def person(label):
            user = users.get(username=setup.PEOPLE[label][0])
            return user, models.Identity.objects.get(credential=user)

        chair, founder = person("founder")
        self.assertEqual(len(board_seats._board(owner)["held"]), 1)
        for label in ("trustee-two", "trustee-three"):
            user, identity = person(label)
            member = models.OrganismMembership.objects.get(living_organism=owner, identity=identity)
            offer = board_seats.offer_seat(founder, owner, member.pk, no_term=True)
            board = board_seats._board(owner)
            board_seats.accept(user, owner, board, offer)
            (_, request), = board_seats._open_offers(owner, board)
            board_seats.seat(chair, owner, offer, request)
        board = board_seats._board(owner)
        self.assertEqual(len(board["held"]), 3)
        scope = dict(credential=chair, organism_uuid=owner.organism_id)
        current = cq.settings(**scope)
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=current["version"], changes={"enabled": True}, request_uuid=uuid4())
        circle_commands.activate(**scope, circle_uuid=board["circle"].circle_uuid,
                                 request_uuid=uuid5(board["circle"].circle_uuid, "open-board"))
        board["circle"].refresh_from_db()
        self.assertEqual(board["circle"].state, "ACTIVE")
