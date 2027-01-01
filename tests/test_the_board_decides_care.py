"""Where the Board votes, it decides whether CARE helps; the Organisation Coordinator can turn it off at once (direction 797)."""
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from tests import test_an_office_by_the_boards_vote as votes
from tests.test_uc1_office_page import signed_in

@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class BoardDecidesCareTests(TransactionTestCase):
    seat, carry = votes.OfficeByVoteTests.seat, votes.OfficeByVoteTests.carry

    def test_off_at_once_and_on_by_the_vote(self):
        """The Coordinator turns CARE off alone and cannot turn it on; the Board's vote does, and the page keeps the path."""
        self.seat()
        page, change = (reverse(name, args=[self.org]) for name in ("organisation_settings", "organisation_assistance_change"))
        founder, trustee = signed_in(self.founder), signed_in(self.trustee)
        shown = founder.get(page)
        self.assertContains(shown, "The Board decides this by its vote.")
        form = {"predecessor": shown.context["setting"].get("switch_receipt") or "", "request_uuid": shown.context["request_uuid"]}
        self.assertContains(founder.post(change, form | {"enabled": "off"}, follow=True), "Only the Board's vote can turn it on again.")
        off = founder.get(page).context["setting"]["switch_receipt"]
        self.assertNotContains(founder.get(page), "Turn assistance on</button>")
        self.assertContains(founder.post(change, {"predecessor": off, "request_uuid": uuid4(), "enabled": "on"}),
                            "The Board decides by its vote whether CARE assistance is turned on.", status_code=409)
        asked = trustee.post(change, {"ask": "board", "predecessor": off, "request_uuid": uuid4(), "enabled": "on"})
        self.assertContains(trustee.get(asked.url), "Turn CARE assistance on in ")
        self.assertContains(founder.get(page), "The Board is deciding this now.")
        self.carry(asked)
        now = founder.get(page)
        self.assertTrue(now.context["setting"]["enabled"])
        self.assertNotIn("switched_by", now.context["setting"])
        self.assertEqual([(row["enabled"], row["voted"], bool(row["name"])) for row in now.context["care"]["path"]],
                         [(True, True, False), (False, False, True)])
        event = models.LivingOrganismEvent.objects.get(event_uuid=now.context["setting"]["switch_receipt"])
        self.assertEqual((event.action, event.living_organism_id), ("SET_CARE_ASSISTANCE", self.lo.pk))

    def test_a_carried_vote_that_changed_nothing_says_so(self):
        """Where the Coordinator turned CARE off before the vote ended, the result, the Topic and the minutes say that the carried vote changed nothing."""
        from src.intevia.services import discussion
        self.seat()
        change, page = (reverse(name, args=[self.org]) for name in ("organisation_assistance_change", "organisation_settings"))
        founder, trustee = signed_in(self.founder), signed_in(self.trustee)
        asked = trustee.post(change, {"ask": "board", "predecessor": "", "request_uuid": uuid4(), "enabled": "off"})
        founder.post(change, {"predecessor": "", "request_uuid": uuid4(), "enabled": "off"})
        path = founder.get(page).context["care"]["path"]
        self.carry(asked)
        self.assertEqual(founder.get(page).context["care"]["path"], path, "The vote changed nothing.")
        act, = discussion._rows("SELECT act_uuid,thread_uuid FROM public.core_cqact WHERE organism_id=%s AND operation='SETTLE'", [self.lo.pk])
        result = reverse("discussion_result", args=[self.org, self.board.circle_uuid, act["thread_uuid"], act["act_uuid"]])
        for address in (result, asked.url, reverse("board_minutes", args=[self.org])):
            with self.subTest(address=address):
                self.assertContains(trustee.get(address), "This vote was carried, but it changed nothing.", count=1)
