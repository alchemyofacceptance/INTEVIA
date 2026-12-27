"""Support, box S6 (direction 163): a request moves up for expert support, on for a development fix, and back down."""

from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import support
from tests import test_circle_vacancy_episode as vacancy
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class SupportMovesTests(TransactionTestCase):
    def setUp(self):
        """Two ordinary Circles stand in for INTEVIA Support and INTEVIA Technology, each with its one member; a third person asks."""
        first, self.support_circle = vacancy.form_with_members()
        second, self.technology_circle = vacancy.form_with_members()
        self.devi, self.tess = first.fx.founder_member.identity, second.fx.founder_member.identity
        stand_in = patch.object(support, "team_circles", lambda: {support.SUPPORT_CIRCLE: self.support_circle,
                                                                  support.TECHNOLOGY_CIRCLE: self.technology_circle})
        stand_in.start()
        self.addCleanup(stand_in.stop)
        self.first = first
        self.made = support.ask(add_member(first.lo), key=uuid4(), kind="PROBLEM", about="The page shows an error",
                                words="It happens every time.")
        here = [first.lo.organism_id, self.support_circle.circle_uuid]
        there = [second.lo.organism_id, self.technology_circle.circle_uuid]
        self.page = reverse("support_team_request", args=[*here, self.made.request_uuid])
        self.technology_list = reverse("support_team", args=there)
        self.technology_page = reverse("support_team_request", args=[*there, self.made.request_uuid])

    def test_a_request_is_escalated_only_with_a_few_words_of_why_and_the_move_is_kept(self):
        """TAR-1: S6 up. "Escalate for expert support" with no reason is refused; with one, the request is at tier 2, untaken, and the move is kept with who, why and when."""
        devi = signed_in(self.devi)
        devi.post(self.page, {"act": "take"})
        self.assertContains(devi.get(self.page), "Escalate for expert support")
        self.assertContains(devi.post(self.page, {"act": "up2", "why": ""}), "Say in a few words why", status_code=400)
        self.assertEqual(devi.post(self.page, {"act": "up2", "why": "Needs someone who knows elections."}).status_code, 302)
        self.made.refresh_from_db()
        self.assertEqual((self.made.tier, self.made.status, self.made.taken_by), ("2", "NOT_TAKEN", None))
        move = self.made.moves.last()
        self.assertEqual((move.from_tier, move.to_tier, move.moved_by, move.why),
                         ("1", "2", self.devi, "Needs someone who knows elections."))
        self.assertFalse(self.made.spells.filter(ended_at__isnull=True).exists())

    def test_a_development_fix_shows_in_technologys_list_and_support_still_sees_it(self):
        """TAR-1: S6 tier 3. Technology's list does not show a request below tier 3; once sent for a development fix it is there to take, and Support's own page still opens it."""
        devi, tess = signed_in(self.devi), signed_in(self.tess)
        self.assertEqual(tess.get(self.technology_page).status_code, 404)
        self.assertNotContains(tess.get(self.technology_list), "The page shows an error")
        for act, why in (("take", ""), ("up2", "Looks like a fault."), ("take", ""), ("up3", "A genuine bug in the page.")):
            devi.post(self.page, {"act": act, "why": why})
        self.made.refresh_from_db()
        self.assertEqual(self.made.tier, "3")
        self.assertContains(tess.get(self.technology_list), "The page shows an error")
        self.assertEqual(tess.post(self.technology_page, {"act": "take"}).status_code, 302)
        self.made.refresh_from_db()
        self.assertEqual(self.made.taken_by, self.tess)
        self.assertContains(devi.get(self.page), "A genuine bug in the page.")

    def test_a_request_can_come_back_down(self):
        """TAR-1: S6 down. From tier 2 it can be sent back to tier 1, and every move is in its path."""
        devi = signed_in(self.devi)
        for act, why in (("take", ""), ("up2", "For an expert."), ("take", ""), ("down1", "It was a simple question after all.")):
            devi.post(self.page, {"act": act, "why": why})
        self.made.refresh_from_db()
        self.assertEqual((self.made.tier, self.made.moves.count()), ("1", 3))
        self.assertContains(devi.get(self.page), "It was a simple question after all.")

    def test_a_joined_request_is_named_only_to_a_team_whose_list_holds_it(self):
        """TAR-1: fault panel (direction 183). Technology sees tier 3 alone. A fault's page there does not name or link a person's tier 1 request joined to it, and a tier 3 request joined to a fault Support holds does not name or link that fault. Support, which holds both, sees both."""
        from core import models
        met = support.refused_voting_rule(self.first.lo, rule="Quorum for a Board vote", clause="9.3", reason="CQ_SETTINGS_INPUT")
        person = support.ask(add_member(self.first.lo), key=uuid4(), kind="PROBLEM", about="Voting will not turn on",
                             words="What do we do now?", organisation=self.first.lo, came_from="voting", about_record=met)
        fault = models.SupportRequest.objects.get(kind="FAULT")
        self.assertEqual(person.fault, fault.fault)
        there = [self.technology_circle.parent_organism.organism_id, self.technology_circle.circle_uuid]
        here = [self.first.lo.organism_id, self.support_circle.circle_uuid]
        devi, tess = signed_in(self.devi), signed_in(self.tess)

        def tier(request, value):
            models.SupportRequest.objects.filter(pk=request.pk).update(tier=value)

        tier(fault, "3")
        page = tess.get(reverse("support_team_request", args=[*there, fault.request_uuid]))
        self.assertContains(page, "1 more is with another team.")
        self.assertNotContains(page, "Voting will not turn on")
        self.assertNotContains(page, str(person.request_uuid))
        self.assertContains(devi.get(reverse("support_team_request", args=[*here, fault.request_uuid])), "Voting will not turn on")

        tier(fault, "2")
        tier(person, "3")
        page = tess.get(reverse("support_team_request", args=[*there, person.request_uuid]))
        self.assertContains(page, "This request is joined to a fault that another team holds.")
        self.assertNotContains(page, fault.about)
        self.assertNotContains(page, str(fault.request_uuid))
