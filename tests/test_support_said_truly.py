"""What Support's pages say is so: the voting rules Support reads, and the email a person is promised (review 399, part 3)."""
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import support, support_look
from tests import test_circle_vacancy_episode as vacancy
from tests.second_step_support import AddressRecord
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import board_with_a_confirmed_constitution, switch_voting_on, yes_to_every_suggestion


@override_settings(ALLOWED_HOSTS=["testserver"])
class SupportSaidTrulyTests(TransactionTestCase):
    def setUp(self):
        """INTEVIA's stand-in Support Circle with Devi on it. A second organisation, whose clause 15 says that four trustees
        must take part, has its voting switched on by its Coordinator."""
        first, self.support_circle = vacancy.form_with_members()
        self.intevia, self.devi = first.lo, first.fx.founder_member.identity
        self.organisation, _, people, _ = board_with_a_confirmed_constitution()
        self.tess = people[0]
        yes_to_every_suggestion(self.organisation, self.tess)
        switch_voting_on(signed_in(self.tess), self.organisation)
        stand_in = patch.object(support, "team_circles", lambda: {support.SUPPORT_CIRCLE: self.support_circle,
                                                                  support.TECHNOLOGY_CIRCLE: None})
        stand_in.start()
        self.addCleanup(stand_in.stop)
        self.made = support.ask(self.tess, key=uuid4(), kind="PROBLEM", about="A vote", words="It did not carry.",
                                organisation=self.organisation)

    def test_support_reads_the_boards_own_voting_rule(self):
        """330. Support reads the rule that the Board's votes are counted by, as the organisation's own page says it."""
        own = signed_in(self.tess).get(reverse("voting_rules", args=[self.organisation.organism_id]))
        self.assertContains(own, "At least 4 people")
        support_look.let_in(self.tess, self.made, key=uuid4())
        read = signed_in(self.devi).get(reverse("support_look_page", args=[
            self.intevia.organism_id, self.support_circle.circle_uuid, self.made.request_uuid, "voting"]))
        self.assertContains(read, "<dt>The Board: how many must take part</dt><dd>At least 4 people</dd>")
        self.assertContains(read, "<dt>The members: how many must take part</dt><dd>More than half of those who may vote</dd>")

    def test_no_email_is_promised_to_somebody_who_has_no_confirmed_address(self):
        """331. While a request waits, and once it is taken, an email is promised only to a person INTEVIA can email."""
        AddressRecord.objects.filter(identity=self.tess).delete()
        page, promise = reverse("support_request", args=[self.made.request_uuid]), "INTEVIA also sends you an email"
        for taken in (False, True):
            if taken:
                support.take(self.devi, self.made)
            with self.subTest(taken=taken):
                shown = signed_in(self.tess).get(page)
                self.assertNotContains(shown, promise)
                self.assertContains(shown, "You have no confirmed email address")
        AddressRecord.objects.create(identity=self.tess, verified_address="tess@example.invalid", verified_at=support._now())
        self.assertContains(signed_in(self.tess).get(page), promise)
