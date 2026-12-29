"""Decisions outside a meeting, with and without an imported constitution."""
import re
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, outside_meeting as meeting, voting_rules
from src.intevia.services import cq
from tests import test_law_acts as law
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class OutsideMeeting(TransactionTestCase):
    def start(self):
        self.lo, self.person = law.ordinary_birth(offering_choice="FREE", board_seats=3)
        self.org = self.lo.organism_id
        self.client = signed_in(self.person)
        self.scope = dict(credential=self.person.credential, organism_uuid=self.org)
        self.url = meeting.link(self.org)

    def test_two_switches_wait_for_a_person(self):
        """Both switch actions must check an unanswered Board even without an import."""
        self.start()
        self.assertNotContains(self.client.get(self.url), " checked")
        board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        shown = voting_rules.shown_before_on(self.lo, board.circle_uuid, cq.settings(**self.scope)["settings"])[1]
        self.client.post(reverse("board_voting_on", args=[self.org]), {"shown": shown})
        self.assertFalse(cq.settings(**self.scope)["settings"]["enabled"])
        hand = reverse("voting_rules_by_hand", args=[self.org])
        data = self.client.get(hand).context
        sent = dict(key=data["key"], seen=data["seen"], switch_on="on", take_part="DEFAULT",
                    carried="DEFAULT", base="DEFAULT", abstain="DEFAULT")
        self.assertContains(self.client.post(hand, sent), meeting.NEEDED, status_code=409)
        self.assertFalse(cq.settings(**self.scope)["settings"]["enabled"])
        mark = self.client.get(self.url).context["seen"]
        self.assertEqual(self.client.post(self.url, dict(seen=mark, answer="SILENT")).status_code, 302)
        self.assertEqual(self.client.post(hand, sent).status_code, 302)
        self.assertTrue(cq.settings(**self.scope)["settings"]["enabled"])

    def test_hand_and_correction(self):
        """An incorrect answer is corrected by a new dated entry, never by replacing the earlier one."""
        self.start()
        mark = self.client.get(self.url).context["seen"]
        for value in ("", "YES", "NO", "OTHER", ["YES", "NO"]):
            self.assertEqual(self.client.post(self.url, dict(seen=mark, answer=value)).status_code, 409)
        self.assertIsNone(meeting.latest(self.org))
        self.assertEqual(self.client.post(self.url, dict(seen=mark, answer="YES", clause="7(b)")).status_code, 302)
        self.assertContains(self.client.get(self.url),
                            "Your organisation recorded that clause 7(b) lets the trustees decide outside a meeting.")
        self.assertEqual(self.client.post(self.url, dict(seen=mark, answer="SILENT")).status_code, 409)
        now = self.client.get(self.url + "?change=1").context["seen"]
        self.assertEqual(self.client.post(self.url, dict(seen=now, answer="NO", clause="19")).status_code, 302)
        rows = list(meeting.records(self.org))
        self.assertEqual([(r.rule["answer"], r.clause_number) for r in rows], [("NO", "19"), ("YES", "7(b)")])
        self.assertTrue(all(r.checked_at and r.checked_by_id == self.person.pk for r in rows))
        self.assertContains(self.client.get(self.url), "The path here")
        self.assertNotIn(("BOARD", "outside"), voting_rules.checked(self.lo))

    def test_copy_and_authority(self):
        """Only a rules setter can choose an approved clause, whose words travel with the answer."""
        lo, _, people, _ = fixture.board_with_a_confirmed_constitution()
        url = meeting.link(lo.organism_id)
        founder = signed_in(people[0])
        self.assertContains(signed_in(people[1]).get(url), "An Organisation Coordinator can record the answer.")
        mark = founder.get(url).context["seen"]
        clause = voting_rules.clauses_to_name(lo)[0]
        form = dict(answer="YES", clause=clause.pk, seen=mark)
        self.assertEqual(signed_in(people[1]).post(url, form).status_code, 404)
        self.assertEqual(founder.post(url, form | {"clause": -1}).status_code, 409)
        self.assertEqual(founder.post(url, form).status_code, 302)
        row = meeting.latest(lo.organism_id)
        self.assertEqual((row.clause_id, row.clause_words), (clause.pk, clause.words))
        self.assertContains(signed_in(people[1]).get(url), "Read clause 15")

    def test_already_on(self):
        """A legacy Board gets a question, keeps its settings and can answer without another switch."""
        self.start()
        with self.assertRaises(cq.CQRefused) as refused:
            cq.change_settings(**self.scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True})
        self.assertEqual(refused.exception.code, "CQ_OUTSIDE_ANSWER")
        fixture.outside_answer(self.lo, self.person)
        cq.change_settings(**self.scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True})
        # Stand in for a settings act made before 0346, with no corresponding answer.
        meeting.records(self.org).delete()
        page = self.client.get(self.url)
        self.assertContains(page, "Voting is already on.")
        self.assertEqual(self.client.post(self.url, dict(seen=page.context["seen"], answer="NO", clause="7")).status_code, 302)
        self.assertTrue(cq.settings(**self.scope)["settings"]["enabled"])

    def test_members_only(self):
        """An organisation without a Board never gets a trustee question or a new condition on its votes."""
        lo, person = law.ordinary_birth(offering_choice="FREE")
        client = signed_in(person)
        self.assertEqual(client.get(meeting.link(lo.organism_id)).status_code, 404)
        self.assertNotContains(client.get(reverse("voting_rules", args=[lo.organism_id])), meeting.link(lo.organism_id))
        scope = dict(credential=person.credential, organism_uuid=lo.organism_id)
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True})
        self.assertTrue(cq.settings(**scope)["settings"]["enabled"])
        self.assertIsNone(meeting.latest(lo.organism_id))

    def test_path_includes_today_and_keeps_clause_targets(self):
        """Each Topic fragment has exactly one destination and an earlier clause still opens on the path."""
        lo, _, people, _ = fixture.board_with_a_confirmed_constitution()
        url = meeting.link(lo.organism_id)
        founder = signed_in(people[0])
        clause = voting_rules.clauses_to_name(lo)[0]
        for value in ("NO", "SILENT", "YES"):
            seen = founder.get(url).context["seen"]
            self.assertEqual(founder.post(url, dict(seen=seen, answer=value, clause=clause.pk)).status_code, 302)
        html = founder.get(url).content.decode()
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))
        today, middle, first = list(meeting.history(lo.organism_id))
        card, path = html.split("The path here")
        self.assertIn('id="' + today["anchor"] + '"', card)
        entries = path.split('class="office-timeline"')[1].split("</ol>")[0].split("<li>")[1:]
        self.assertEqual(len(entries), 3)
        for entry, item in zip(entries, (today, middle, first), strict=True):
            self.assertIn("<strong>" + item["label"] + "</strong>", entry)
            self.assertIn("<time ", entry)
            self.assertIn(item["by"], entry)
            self.assertIn(item["anchor"], ids)
        self.assertIn(middle["anchor"], entries[1])
        self.assertIn(first["anchor"], entries[2])
        for entry in (entries[0], entries[2]):
            self.assertIn("<summary>Read clause 15</summary>", entry)
            self.assertIn(clause.words, entry)
