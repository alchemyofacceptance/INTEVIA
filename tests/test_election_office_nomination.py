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

    def _sample(self):
        """The sample organisation, whose Treasurer's office is vacant: its identifier, its Board and that office."""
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
        return org, board, office

    def test_a_trustee_is_nominated_for_the_office_and_accepts_and_each_press_is_safe_twice(self):
        """Direction 173: the office's proposal goes first and alone, the election's act follows, nothing twice.

        The sample organisation's vacant office is the Treasurer's. The page and the commands are the same for
        the Chair.
        """
        org, board, office = self._sample()
        founder, founding, asks = self._signed_in(setup.PEOPLE["founder"][0])
        _, nominee, answers = self._signed_in(setup.PEOPLE["trustee-two"][0])
        _, third, other = self._signed_in(setup.PEOPLE["trustee-three"][0])
        _, _, member = self._signed_in(setup.PEOPLE["later-reader"][0])
        page = reverse("election_nominate", args=(org, office))
        from src.intevia.services import discussion

        def acts(operation):
            found = discussion._rows("SELECT a.authority_source, a.facts FROM public.core_cqact a JOIN public.core_discboard b "
                                     "ON b.board_uuid=a.board_uuid JOIN public.core_circle c ON c.id=b.circle_id "
                                     "WHERE c.circle_uuid=%s AND a.operation=%s ORDER BY a.ordinal", [board, operation])
            return [{key: json.loads(value) if isinstance(value, str) else value for key, value in row.items()}
                    for row in found]

        def proposals(by=None):
            made = models.ContextualRoleAssignmentStateEvent.objects.filter(
                action="PROPOSE", assignment__role_definition__role_uuid=office)
            return (made.filter(actor=by) if by is not None else made).count()

        # Nothing is made by a test helper: the organisation goes the way a person goes (directions 190 and 192).
        # Its Board has no Chair yet, so its founder, the Organisation Coordinator, stands in as the Board's Coordinator.
        self.assertContains(other.get(reverse("circle_page", args=(org, board))),
                            setup.PEOPLE["founder"][1] + ", an Organisation Coordinator, stands in as the Board&#x27;s "
                            "Coordinator until the Board has a Chair.")

        # A member who is not a trustee truly cannot: their page says so, shows no button, and a press records nothing.
        outside = member.get(page)
        self.assertContains(outside, "Only a trustee can open nominations for this office.")
        self.assertNotContains(outside, "Nominate for Treasurer</button>")
        sent = {"key": str(uuid4()), "seen": "none", "last": "none", "person": str(nominee.identity_id)}
        self.assertContains(member.post(page, sent), "Only a trustee can open nominations for this office.", status_code=409)
        self.assertIsNone(election_pages.open_call(credential=founder, organism_uuid=org, code=setup.TREASURER_CODE))

        # A trustee who holds neither office opens the election, by putting their own name forward (VT1). This
        # organisation's own rule is that a person stands, and the Board's Coordinator may name somebody else.
        first = other.get(page)
        self.assertContains(first, "Any trustee can put their own name forward")
        self.assertContains(first, "You can put your own name forward.")
        self.assertNotContains(first, '<option value="%s"' % nominee.identity_id)
        stand = {"key": str(uuid4()), "seen": "none", "last": "none", "person": str(third.identity_id)}
        self.assertEqual(other.post(page, stand).status_code, 303)
        self.assertEqual(other.post(page, stand).status_code, 303)
        called = election_pages.open_call(credential=founder, organism_uuid=org, code=setup.TREASURER_CODE)
        thread = called["thread_uuid"]

        def rows():
            return election_pages.nominations(credential=founder, organism_uuid=org, thread_uuid=thread,
                                              circle_uuid=board)["rows"]

        opened, = acts("INITIATE")
        self.assertEqual((opened["authority_source"]["route"], opened["authority_source"]["kind"]), ("BOARD_TRUSTEE", "MEMBER"),
                         "The record shows the election was opened by a trustee, as a trustee.")
        row, = rows()
        self.assertEqual((row["person"], row["stood"], proposals(third)), (third.identity_id, True, 1))

        # The Board's Coordinator names another trustee. The nomination carries the person alone: no office record
        # is made at this press, however often it is pressed.
        press = {"key": str(uuid4()), "seen": str(thread), "last": str(thread), "person": str(nominee.identity_id), "statement": "Careful with money."}
        self.assertEqual(asks.post(page, press).status_code, 303)
        self.assertEqual(asks.post(page, press).status_code, 303)
        self.assertEqual(asks.post(page, press | {"key": str(uuid4())}).status_code, 303)
        named, = [row for row in rows() if row["person"] == nominee.identity_id]
        self.assertEqual((named["accepted"], named["assignment"], proposals()), (False, None, 1))
        self.assertEqual(acts("ELECT_NOMINATE")[-1]["authority_source"]["as"], "ORGANISATION_COORDINATOR_STANDING_IN",
                         "The record shows who named them, and as what.")
        self.assertContains(asks.get(page), "Asked, and has not answered yet")

        # The nominee accepts, from the election's Topic, and presses twice. Their own acceptance makes the office's
        # record: one proposal, made by them, for them.
        accept = reverse("election_accept", args=(org, board, thread))
        topic = answers.get(reverse("discussion_topic", args=(org, board, thread))).content.decode()
        form = re.search(r'<form[^>]*action="%s".*?</form>' % re.escape(accept), topic, re.S)
        self.assertIsNotNone(form, "The nominee's Accept button is on the election's Topic.")
        command = re.search(r'name="command" value="([^"]+)"', form.group(0)).group(1)
        for _ in range(2):
            self.assertEqual(answers.post(accept, {"command": command}).status_code, 303)
        named, = [row for row in rows() if row["person"] == nominee.identity_id]
        self.assertTrue(named["accepted"])
        self.assertIsNotNone(named["assignment"])
        self.assertEqual((proposals(nominee), proposals()), (1, 2))
        self.assertEqual(acts("ELECT_CONSENT")[-1]["facts"]["assignment"], str(named["assignment"]))
        self.assertContains(asks.get(page), "Accepted")

    def test_two_trustees_at_the_same_moment_make_one_election(self):
        """TAR-1: finding 7 of direction 231, migration 0257. Two trustees put themselves forward while nobody has opened the election. The second press read the page before the first was recorded: it is told, its page is shown afresh with its name still chosen, and pressed again the name goes to the election that is open (direction 325, finding 43). The road from the office's own page leads there too, and the database refuses a second election."""
        from core import election_pages as pages
        from src.intevia.services import discussion

        org, board, office = self._sample()
        page = reverse("election_nominate", args=(org, office))
        _, second, slower = self._signed_in(setup.PEOPLE["trustee-three"][0])
        user, first, faster = self._signed_in(setup.PEOPLE["trustee-two"][0])
        read, replies = pages._context, []

        def another_presses(*args):
            found = read(*args)
            with patch.object(pages, "_context", read):
                replies.append(faster.post(page, {"key": str(uuid4()), "seen": "none", "last": "none", "person": str(first.identity_id)}).status_code)
            return found

        called = """SELECT i.thread_uuid FROM public.core_cqact i JOIN public.core_livingorganism lo ON lo.id=i.organism_id
            WHERE lo.organism_id=%s AND i.operation='INITIATE' AND i.request->'attachment'->>'kind'='ELECTION'"""
        with patch.object(pages, "_context", another_presses):
            told = slower.post(page, {"key": str(uuid4()), "seen": "none", "last": "none", "person": str(second.identity_id)})
        self.assertContains(told, "was opened while your page was open. No name was added by your press.", status_code=409)
        self.assertContains(told, f'<option value="{second.identity_id}" selected>', status_code=409)
        again = {name: str(told.context[name]) for name in ("key", "seen", "last")} | {"person": str(second.identity_id)}
        replies.append(slower.post(page, again).status_code)
        self.assertEqual(replies, [303, 303])
        there, = discussion._rows(called, [org])
        rows = election_pages.nominations(credential=user, organism_uuid=org, thread_uuid=there["thread_uuid"], circle_uuid=board)["rows"]
        self.assertEqual({row["person"] for row in rows}, {first.identity_id, second.identity_id})
        with patch.object(election_pages, "calls", return_value=(None, None)):
            late = slower.post(page, {"key": str(uuid4()), "seen": "none", "last": "none", "person": str(second.identity_id)})
        self.assertContains(late, "An election for this office is already open.", status_code=409)
        self.assertEqual(len(discussion._rows(called, [org])), 1)
