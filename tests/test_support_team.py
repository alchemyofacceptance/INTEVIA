"""Support, box S2 (direction 163): the team's list, take, reply, close and reopen, and the person closing their own."""

from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, support
from tests import test_circle_vacancy_episode as vacancy
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in
from datetime import datetime, timedelta, timezone


class TeamFixture:
    def setUp(self):
        """An ordinary active Circle stands in for INTEVIA's Support Circle: its Coordinator is the team, and a member outside it asks."""
        self.fx, self.circle = vacancy.form_with_members()
        self.lo = self.fx.lo
        self.devi = self.fx.fx.founder_member.identity
        self.asker = add_member(self.lo)
        stand_in = patch.object(support, "team_circles", lambda: {support.SUPPORT_CIRCLE: self.circle,
                                                                  support.TECHNOLOGY_CIRCLE: None})
        stand_in.start()
        self.addCleanup(stand_in.stop)
        self.made = support.ask(self.asker, key=uuid4(), kind="QUESTION", about="Can a Circle have two Coordinators?",
                                words="We have two people who want to share it.")
        coordinates = [self.lo.organism_id, self.circle.circle_uuid]
        self.list = reverse("support_team", args=coordinates)
        self.page = reverse("support_team_request", args=[*coordinates, self.made.request_uuid])
        self.own = reverse("support_request", args=[self.made.request_uuid])


@override_settings(ALLOWED_HOSTS=["testserver"])
class SupportTeamTests(TeamFixture, TransactionTestCase):

    def test_the_team_sees_the_request_takes_it_and_replies_and_the_person_reads_the_reply(self):
        """TAR-1: S2 answer. The request is in the team's list as not taken, with its tier; a member takes it and replies; the person reads the reply under a first name and last initial, and the time of the first reply is kept."""
        devi = signed_in(self.devi)
        listed = devi.get(self.list)
        self.assertContains(listed, "Can a Circle have two Coordinators?")
        self.assertContains(listed, "Tier 1: discuss and settle")
        self.assertEqual(devi.post(self.page, {"act": "take"}).status_code, 302)
        self.assertEqual(devi.post(self.page, {"key": str(uuid4()), "words": "Yes. Each is appointed in turn."}).status_code, 302)
        self.made.refresh_from_db()
        self.assertEqual((self.made.status, self.made.taken_by), ("TAKEN", self.devi))
        self.assertIsNotNone(self.made.first_reply_at)
        own = signed_in(self.asker).get(self.own)
        self.assertContains(own, "Yes. Each is appointed in turn.")
        self.assertContains(own, "INTEVIA Support")
        shown = support.said(self.made, self.asker)[-1]["who"]
        self.assertRegex(shown, r"^\S+ \S\., INTEVIA Support$|^\S+, INTEVIA Support$")

    def test_a_person_outside_the_team_is_told_the_list_is_not_there(self):
        """TAR-1: S2 door. The person who asked, a member of the same organisation, cannot open the team's list or the request's team page."""
        asker = signed_in(self.asker)
        self.assertEqual(asker.get(self.list).status_code, 404)
        self.assertEqual(asker.get(self.page).status_code, 404)
        self.assertEqual(asker.post(self.page, {"act": "take"}).status_code, 404)

    def test_a_note_only_support_sees_is_not_shown_to_the_person(self):
        """TAR-1: S2 note. A note kept for Support is on the team's page and not on the person's."""
        devi = signed_in(self.devi)
        devi.post(self.page, {"act": "take"})
        devi.post(self.page, {"key": str(uuid4()), "words": "Checked with the developers.", "note": "1"})
        self.assertContains(devi.get(self.page), "Checked with the developers.")
        self.assertNotContains(signed_in(self.asker).get(self.own), "Checked with the developers.")
        self.made.refresh_from_db()
        self.assertIsNone(self.made.first_reply_at)

    def test_closing_and_reopening_keep_their_times_and_each_reopening_is_a_row(self):
        """TAR-1: S2 close. The team closes with what was done; reopening needs a few words of why, is kept among the request's moves, and the request is open again."""
        devi = signed_in(self.devi)
        devi.post(self.page, {"act": "take"})
        devi.post(self.page, {"act": "close", "why": "Answered."})
        self.made.refresh_from_db()
        self.assertEqual(self.made.status, "CLOSED")
        self.assertIsNotNone(self.made.closed_at)
        self.assertContains(devi.post(self.page, {"act": "reopen", "why": ""}), "Say in a few words why", status_code=400)
        devi.post(self.page, {"act": "reopen", "why": "They wrote again by email."})
        self.made.refresh_from_db()
        self.assertEqual((self.made.status, self.made.moves.count()), ("TAKEN", 2))
        self.assertIsNotNone(self.made.reopened_at)
        self.assertEqual(self.made.moves.last().why, "Reopened: They wrote again by email.")

    def test_the_person_closes_their_own_request(self):
        """TAR-1: S2 own close. The person who asked closes it from their own page, and the team sees it closed."""
        asker = signed_in(self.asker)
        self.assertContains(asker.get(self.own), "Close this request")
        self.assertEqual(asker.post(self.own, {"act": "close"}).status_code, 302)
        self.made.refresh_from_db()
        self.assertEqual(self.made.status, "CLOSED")
        self.assertContains(signed_in(self.devi).get(self.list), "1 request is closed.")

    def test_a_spell_of_work_starts_and_ends_by_a_press_and_a_reply_puts_it_down(self):
        """TAR-1: effort. Taking starts a spell at the request's tier; a reply ends it; "I am working on this" starts another and "Put it down" ends it."""
        devi = signed_in(self.devi)
        devi.post(self.page, {"act": "take"})
        self.assertTrue(support.working(self.made, self.devi))
        devi.post(self.page, {"key": str(uuid4()), "words": "Looking into it."})
        self.assertFalse(support.working(self.made, self.devi))
        devi.post(self.page, {"act": "work"})
        devi.post(self.page, {"act": "rest"})
        spells = list(self.made.spells.order_by("started_at", "pk"))
        self.assertEqual([(spell.tier, spell.ended_at is not None) for spell in spells], [("1", True), ("1", True)])


class HowLongAgoTests(SimpleTestCase):
    def test_a_time_reads_as_how_long_ago(self):
        """TAR-1: WQ5. Ten minutes, three hours and two days ago read so; under a minute reads "just now"."""
        now = datetime(2027, 1, 4, 12, 15, tzinfo=timezone.utc)
        self.assertEqual([support.ago(now - gap, now) for gap in (timedelta(seconds=20), timedelta(minutes=10),
                                                                 timedelta(hours=3, minutes=5), timedelta(days=2))],
                         ["just now", "10 minutes ago", "3 hours ago", "2 days ago"])
        self.assertEqual(support.exact(datetime(2027, 1, 4, 9, 12, tzinfo=timezone.utc)), "4 January 2027 at 09:12")
