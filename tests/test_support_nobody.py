"""Support before INTEVIA's own organisation is founded: nobody is on the team, and no page fails or promises an answer (direction 221)."""

from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models, support
from tests import test_circle_vacancy_episode as vacancy
from tests import test_law_acts as law
from tests.test_uc1_office_page import signed_in

NOBODY, NO_OFFICE = support.NOBODY[0], support.NOBODY_PRIVACY[0]


@override_settings(ALLOWED_HOSTS=["testserver"])
class NobodyOnTheTeamTests(TransactionTestCase):
    def setUp(self):
        """One organisation and no INTEVIA of its own, as on a site before the founding."""
        self.lo, self.founder = law.ordinary_birth(offering_choice="FREE")
        self.me = signed_in(self.founder)

    def test_a_request_is_kept_and_the_pages_say_that_nobody_is_there_yet(self):
        """TAR-1: with no root the form, the request, the list and You open and say nobody is on the team; the request is kept."""
        self.assertFalse(models.LivingOrganism.objects.filter(platform_root=True).exists())
        form = self.me.get(reverse("support_ask"))
        self.assertContains(form, NOBODY)
        self.assertNotContains(form, "A person at INTEVIA reads every request.")
        sent = self.me.post(reverse("support_ask"), {"key": str(uuid4()), "kind": "QUESTION", "about": "Who is there?",
                                                     "words": "Hello."})
        self.assertEqual(sent.status_code, 302)
        own = self.me.get(sent["Location"])
        self.assertContains(own, NOBODY)
        self.assertContains(own, "Your request is kept, and the team will see it as soon as somebody joins.")
        for name in ("support_requests", "f0-you"):
            self.assertEqual(self.me.get(reverse(name)).status_code, 200)
        self.assertEqual(models.SupportRequest.objects.get().status, "NOT_TAKEN")

    def test_a_removal_request_says_nobody_holds_the_office_yet(self):
        """TAR-1: with no Privacy Coordinator the removal form and the request say so, the last day still stands, and the list does not say it is with anybody."""
        self.assertContains(self.me.get(reverse("support_removal")), NO_OFFICE)
        sent = self.me.post(reverse("support_removal"), {"key": str(uuid4())})
        own = self.me.get(sent["Location"])
        self.assertContains(own, NO_OFFICE)
        self.assertContains(own, "Your request has been sent, and is kept.")
        self.assertContains(own, "INTEVIA must answer by")
        self.assertNotContains(own, "This request is with the INTEVIA Privacy Coordinator.")
        self.assertContains(self.me.get(reverse("support_requests")), "Waiting for a Privacy Coordinator")

    def test_a_refused_rule_is_kept_for_support_and_the_words_change_once_there_is_a_team(self):
        """TAR-1: a fault reported with no team is kept, and the refusal says so; with a team it says Support has been told."""
        told = [support.refused_voting_rule(self.lo, rule="A rule", clause="15", reason="CODE")]
        self.assertTrue(told[0])
        self.assertEqual(models.SupportRequest.objects.get().kind, "FAULT")
        self.assertEqual(board_seats._support_line(told), board_seats.SUPPORT_KEPT)
        fixture, circle = vacancy.form_with_members()
        with patch.object(support, "team_circles", lambda: {support.SUPPORT_CIRCLE: circle, support.TECHNOLOGY_CIRCLE: None}):
            self.assertFalse(support.nobody_yet())
            self.assertEqual(board_seats._support_line(told), board_seats.SUPPORT_TOLD)
            self.assertNotContains(self.me.get(reverse("support_ask")), NOBODY)
        self.assertEqual(board_seats._support_line([False]), board_seats.SUPPORT_ASK)

    def test_a_flag_about_a_law_says_nobody_is_there_yet_and_is_kept(self):
        """TAR-1: with no team a member can still flag a law; the form and the request say that nobody is there."""
        from core import support_look_pages
        lo, founder = law.ordinary_birth(board_seats=3)
        own = next(row for row in support_look_pages.laws(lo, support._now())["laws"] if not row["inherited"])
        me, page = signed_in(founder), reverse("law_flag", args=[lo.organism_id, own["binding"], own["version_number"]])
        self.assertContains(me.get(page), NOBODY)
        sent = me.post(page, {"key": str(uuid4()), "words": "It lets one person decide alone."})
        self.assertContains(me.get(sent["Location"]), NOBODY)
        self.assertEqual(models.SupportRequest.objects.get().kind, "LAW_FLAG")
