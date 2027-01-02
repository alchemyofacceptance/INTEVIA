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

    def answer_outside(self, client, answer):
        address = reverse("outside_meeting", args=[self.org])
        shown = client.get(address, {"change": "1"})
        self.assertTrue(shown.context["show"])
        clauses = shown.context["clauses"]
        clause = str(clauses[0][0].pk) if clauses else "18"
        self.assertRedirects(client.post(address, {"seen": shown.context["seen"], "answer": answer, "clause": clause}), address)

    def test_a_meeting_only_board_coordinator_turns_care_off_and_on_by_service(self):
        """The ordinary service keeps both entries from the office, and a trustee without that office cannot turn CARE on."""
        from src.intevia.services import care_assistance as care
        self.seat()
        founder = signed_in(self.founder)
        self.answer_outside(founder, "NO")
        scope = dict(credential=self.founder.credential, organism_uuid=self.org)
        def set_choice(enabled, predecessor):
            return care.set_assistance(**scope, enabled=enabled, predecessor=predecessor, request_uuid=uuid4())
        off = set_choice(False, None)["act_uuid"]
        self.assertFalse(care.read_organisation_assistance(**scope)["enabled"])
        with self.assertRaises(care.SettingRefused) as refused:
            care.set_assistance(credential=self.trustee.credential, organism_uuid=self.org, enabled=True,
                                predecessor=off, request_uuid=uuid4())
        self.assertEqual(refused.exception.code, "CARE_SETTING_AUTHORITY")
        on = set_choice(True, off)["act_uuid"]
        shown = care.read_organisation_assistance(**scope)
        self.assertTrue(shown["enabled"])
        self.assertEqual(shown["switch_receipt"], on)
        path = care.deciding(**scope)["path"]
        self.assertEqual([(r["enabled"], r["voted"], r["name"]) for r in path],
                         [(True, False, shown["switched_by_name"]), (False, False, shown["switched_by_name"])])
        self.assertTrue(shown["switched_by_name"])

    def test_meeting_only_page_and_later_board_vote_leave_the_path_intact(self):
        """The two presses are offered to the Coordinator only; a page drawn before the answer changes cannot turn CARE on."""
        from src.intevia.services import care_assistance as care
        self.seat()
        founder, trustee = signed_in(self.founder), signed_in(self.trustee)
        self.answer_outside(founder, "NO")
        page, change = (reverse(name, args=[self.org]) for name in ("organisation_settings", "organisation_assistance_change"))
        def form(shown, enabled):
            return {"predecessor": shown.context["setting"].get("switch_receipt") or "",
                    "request_uuid": shown.context["request_uuid"], "enabled": enabled}
        shown = founder.get(page)
        self.assertContains(shown, "The Organisation Coordinator turns assistance on and off.")
        self.assertContains(shown, "A Board meeting cannot decide this in INTEVIA yet.")
        self.assertContains(shown, "Turn assistance off</button>")
        self.assertNotContains(shown, "The Board decides this by its vote.")
        self.assertNotContains(trustee.get(page), "Turn assistance off</button>")
        off = founder.post(change, form(shown, "off"), follow=True)
        self.assertContains(off, "Turn assistance on</button>")
        self.assertNotContains(trustee.get(page), "Turn assistance on</button>")
        self.assertNotContains(trustee.get(page), "Ask the Board to turn assistance on")
        on = founder.post(change, form(off, "on"), follow=True)
        self.assertContains(on, "Turn assistance off</button>")
        self.assertContains(on, "as Organisation Coordinator", count=2)
        off = founder.post(change, form(on, "off"), follow=True)
        kept = off.context["care"]["path"]
        stale = form(off, "on")
        self.answer_outside(founder, "YES")
        now = founder.get(page)
        self.assertEqual(now.context["care"]["path"], kept)
        self.assertContains(now, "Only the Board's vote can turn it on again.")
        self.assertNotContains(now, "Turn assistance on</button>")
        self.assertContains(founder.post(change, stale), "The Board decides by its vote whether CARE assistance is turned on.", status_code=409)
        with self.assertRaises(care.SettingRefused) as refused:
            care.set_assistance(credential=self.founder.credential, organism_uuid=self.org, enabled=True,
                                predecessor=off.context["setting"]["switch_receipt"], request_uuid=uuid4())
        self.assertEqual(refused.exception.code, "CARE_SETTING_VOTE")
        self.assertEqual(founder.get(page).context["care"]["path"], kept)
        asked = trustee.post(change, {"ask": "board", **form(now, "on")})
        self.carry(asked)
        final = founder.get(page)
        self.assertTrue(final.context["setting"]["enabled"])
        self.assertTrue(final.context["care"]["path"][0]["voted"])
        self.assertEqual(final.context["care"]["path"][1:], kept)
