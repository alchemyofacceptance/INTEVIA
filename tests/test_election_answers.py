"""An election for a Board office: the nominee's own answers, its dates, and what it says will count (direction 213)."""
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connection
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import reverse

from core import board_offices, election_pages, election_rule, models, voting_rules_page
from core.management.commands import setup_alpha_trustee as setup
from core.management.commands import setup_election_walk as walk
from intevia.test_postgresql_backend import clock
from src.intevia.services import discussion
from src.intevia.services import election_pages as reads
from tests import cq_authority_support
from tests import test_election_office_nomination as nomination
from tests import test_election_rule_beside as beside
from tests import test_election_rule_form as rule_form
from tests.test_uc1_office_page import signed_in


class NomineesOwnAnswerTests(TransactionTestCase):
    _signed_in = nomination.OfficeNominationTests._signed_in

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        inputs = Path(temporary.name) / "inputs.json"
        inputs.write_text(json.dumps({
            "accept_genesis_terms": True, "accept_founding_terms": True,
            "accounts": {key: {"password": token_urlsafe(32), "accept_terms": True}
                         for key in (*setup.ROOT_USERS, *setup.PEOPLE)}}), encoding="utf-8")
        with patch.dict(os.environ, {k: v for k, v in os.environ.items() if k not in walk.HOSTED}, clear=True):
            call_command("setup_election_walk", owned_database=connection.settings_dict["NAME"], inputs=inputs,
                         stdout=StringIO())
        owner = models.LivingOrganism.objects.get(platform_root=False)
        self.org = owner.organism_id
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        self.board = board.circle_uuid
        self.office, = [row["role_uuid"] for row in election_rule.offices(self.org) if row["code"] == setup.TREASURER_CODE]
        self.founder, founding, self.asks = self._signed_in(setup.PEOPLE["founder"][0])
        _, self.nominee, self.answers = self._signed_in(setup.PEOPLE["trustee-two"][0])
        self.third = self._signed_in(setup.PEOPLE["trustee-three"][0])[1]
        cq_authority_support.appoint_board_coordinator(owner, board, self.nominee, founding)
        self.page = reverse("election_nominate", args=(self.org, self.office))
        self.asks.post(self.page, {"key": str(uuid4()), "person": str(self.nominee.identity_id)})
        self.thread = reads.open_call(credential=self.founder, organism_uuid=self.org,
                                      code=setup.TREASURER_CODE)["thread_uuid"]
        self.topic = reverse("discussion_topic", args=(self.org, self.board, self.thread))

    def election(self):
        return reads.nominations(credential=self.founder, organism_uuid=self.org, thread_uuid=self.thread,
                                 circle_uuid=self.board)

    def press(self, page, name, label):
        """Press the nominee's own button, with whatever its form sends."""
        address = reverse(name, args=(self.org, self.board, self.thread))
        html = self.answers.get(page).content.decode()
        form = next((found for found in re.findall(r"<form.*?</form>", html, re.S) if address in found and label in found), "")
        self.assertTrue(form, f"{label} is offered on this page.")
        command = re.search(r'name="command" value="([^"]+)"', form).group(1)
        return self.answers.post(address, {"command": command}, follow=True), (address, command)

    def said(self, assignment):
        return list(models.OfficeAppointmentConsent.objects.filter(
            assignment__assignment_uuid=assignment).order_by("pk").values_list("action", flat=True))

    def test_a_nominee_can_accept_where_they_are_nominated_and_then_withdraw(self):
        """Asked and not yet answered, they are never told they are a candidate. Accept stands on the nomination
        page. Having accepted, Withdraw my name takes them off the list and off the office's own record."""
        again = self.answers.post(self.page, {"key": str(uuid4()), "person": str(self.nominee.identity_id)})
        self.assertNotIn(b"You are a candidate.", again.content)
        self.assertNotContains(self.answers.get(self.page), f'<option value="{self.nominee.identity_id}"')
        row, = self.election()["rows"]
        self.press(self.page, "election_accept", "Accept nomination")
        self.assertEqual(self.said(row["assignment"]), ["CONSENT"])
        done, _ = self.press(self.topic, "election_decline", "Withdraw my name")
        self.assertContains(done, "You are no longer a candidate.")
        self.assertTrue(self.election()["rows"][0]["withdrawn"])
        self.assertEqual(self.said(row["assignment"]), ["CONSENT", "WITHDRAW"])

    def test_after_nominations_close_no_form_is_offered_and_an_old_press_records_nothing(self):
        """The database's own clock decides. An old Accept leaves no consent, and an old Nominate no proposal."""
        row, = self.election()["rows"]
        accept = reverse("election_accept", args=(self.org, self.board, self.thread))
        html = self.answers.get(self.topic).content.decode()
        command = re.search(r'action="%s".*?name="command" value="([^"]+)"' % re.escape(accept), html, re.S).group(1)
        proposals = models.ContextualRoleAssignmentStateEvent.objects.filter(action="PROPOSE")
        before = proposals.count()
        clock.advance_to(self.election()["deadline"] + timedelta(minutes=1))
        _, self.nominee, self.answers = self._signed_in(setup.PEOPLE["trustee-two"][0])
        _, _, self.asks = self._signed_in(setup.PEOPLE["founder"][0])
        self.assertNotContains(self.answers.get(self.page), "Accept nomination")
        self.assertNotContains(self.asks.get(self.page), "Nominate for Treasurer</button>")
        self.answers.post(accept, {"command": command})
        self.asks.post(self.page, {"key": str(uuid4()), "person": str(self.third.identity_id)})
        self.assertEqual((self.said(row["assignment"]), proposals.count()), ([], before))

    def test_the_topic_says_who_can_nominate(self):
        """The Topic stays on the record, so it names the person who can: an Organisation Coordinator."""
        words, = discussion._rows("SELECT b.markdown FROM public.discp_posts p JOIN public.core_discbody b USING(version_uuid) "
                                  "WHERE p.thread_uuid=%s AND p.post_number=1", [self.thread])
        self.assertEqual(words["markdown"], "Nominations for Treasurer are open. An Organisation Coordinator can nominate "
                                            "a trustee from the Board's page.")


BOARD_SHARE = {"quorum_form": "ABSOLUTE", "quorum_value": 2, "waive_minimum": True, "quorum_share_numerator": 1,
               "quorum_share_denominator": 3, "quorum_share_rounding": "NEAREST", "threshold_base": "VOTES_CAST",
               "threshold": "MAJORITY", "abstention": True, "preparation_days": 7, "vote_days": 3}


class WhatWillCountTests(SimpleTestCase):
    def quorum(self, counting):
        plan = {"type": "OFFICE", "body": "GOVERNANCE", "counting": counting}
        return dict(election_pages.rule_facts(plan, BOARD_SHARE, "Bylaw 9"))["Quorum"]

    def test_an_offices_own_quorum_is_shown_without_the_boards_share(self):
        """The office asks for five. The Board's "or one third" belongs to the Board's rule, and is not said here."""
        self.assertEqual(self.quorum({"quorum_form": "ABSOLUTE", "quorum_value": 5}),
                         "At least 5 of those who may vote must take part.")
        self.assertIn("one third", self.quorum({"threshold": "MAJORITY"}), "With no quorum of its own the Board's applies.")

    def test_a_vote_the_board_was_too_small_for_says_so(self):
        """The Board fell below the smallest its constitution allows: the page says why, and shows no totals."""
        words = election_pages.result_words({"kind": "NO_DECISION_BOARD_BELOW_SMALLEST", "eligible": 3, "participated": 3,
                                             "board_seated": 2, "board_smallest": 3, "totals": {"QUALIFIED": 3}}, {}, "Chair")
        self.assertEqual((words["valid"], words["totals"]), (False, []))
        self.assertIn("the Board had 2 trustees. Your constitution asks for at least 3.", words["outcome"])

    def test_one_rule_for_the_members_is_not_called_more_than_one(self):
        """One rule names the office and gives it to the members. The page says that, and not that there are several."""
        with patch.object(board_offices.election_reads, "office_rules", return_value=[{"rule": {"body": "LO_MEMBERSHIP"}}]):
            words = board_offices.step(None, uuid4(), {"code": "CHAIR", "label": "Chair"}, [], "")["words"]
        self.assertIn("the members elect it", words)

    def test_the_page_names_the_day_voting_can_open(self):
        """The rule's notice ends after nominations do: the later day is the one shown."""
        closes = datetime(2027, 1, 7, 12, tzinfo=timezone.utc)
        for notice, expected in ((closes + timedelta(days=7), "14 January 2027"), (closes - timedelta(days=3), None)):
            election = {"plan": {"place": "CHAIR", "nomination": "C", "type": "OFFICE"}, "reader": uuid4(), "rows": [], "people": [],
                        "phase": "PREPARATION", "open": True, "deadline": closes, "voting_from": notice, "holds_office": False}
            with patch.object(election_pages.election_pages, "nominations", return_value=election):
                panel = election_pages.nominations_panel(SimpleNamespace(user=None), uuid4(), uuid4(), uuid4())
            page = render_to_string("core/components/election_nominations.html", {"election": panel})
            if expected:
                self.assertIn("voting can open from <time", page)
                self.assertIn(expected, page)
                self.assertNotIn("Voting opens when nominations close", page)
            else:
                self.assertIn("Voting opens when nominations close", page)


class SentOnlyAsReadTests(TransactionTestCase):
    def test_a_rule_that_changed_since_the_page_was_drawn_is_not_sent_unread(self):
        """The check page showed no difference. How the organisation votes then changed: a press sends nothing, and
        the page comes back with the rule as it is now. Pressed again from that page, it is sent."""
        lo, people, board = beside.a_chair_from_clause_nine()
        founder = signed_in(people[0])
        answers = {**rule_form.ANSWERS, "clause": "9", "office": "CHAIR", "term_length": "1", "key": str(uuid4())}
        address = reverse("election_rule", args=[lo.organism_id])
        page = founder.post(address, {**answers, "do": "check"})
        self.assertEqual(page.context["differs"], [])
        changed = [dict(line, words="At least 4 people") if number == 0 else line
                   for number, line in enumerate(page.context["voting_lines"])]
        with patch.object(voting_rules_page, "for_election", return_value=(changed, "/votes/")):
            old = founder.post(address, {**answers, "do": "vote", "shown": page.context.get("shown") or ""})
            self.assertEqual(old.status_code, 409)
            self.assertFalse(models.LawParticulars.objects.filter(law_class="BYLAW").exists())
            self.assertContains(old, "At least 4 people", status_code=409)
            sent = founder.post(address, {**answers, "do": "vote", "shown": old.context["shown"]})
            self.assertEqual(sent.status_code, 303)
