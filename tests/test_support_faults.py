"""Support, box S3 and the figures (direction 163): a fault INTEVIA can name is one request with its times, and Support's list shows a few figures of the process."""

from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, support
from tests import test_law_acts as law
from tests.test_support_team import TeamFixture
from tests.test_uc1_office_page import signed_in

RULE = dict(rule="Quorum for a Board vote", clause="9.3", reason="CQ_SETTINGS_INPUT")


@override_settings(ALLOWED_HOSTS=["testserver"])
class SupportFaultTests(TeamFixture, TransactionTestCase):

    def test_one_fault_in_two_organisations_is_one_request_with_its_count(self):
        """TAR-1: S3 count (WN4). The same refused rule in two organisations is one request at tier 2, sent by INTEVIA itself, with two times; the team's list and the fault's page say so, with the rule and its clause number."""
        other, _ = law.ordinary_birth(offering_choice="FREE")
        self.assertTrue(support.refused_voting_rule(self.lo, **RULE))
        self.assertTrue(support.refused_voting_rule(other, **RULE))
        known = models.SupportFault.objects.get()
        request = models.SupportRequest.objects.get(kind="FAULT")
        self.assertEqual((known.times.count(), request.sender, request.tier, request.fault), (2, None, "2", known))
        opening = request.moves.get()
        self.assertEqual((opening.to_tier, opening.moved_by), ("2", None))
        devi = signed_in(self.devi)
        self.assertContains(devi.get(self.list), "Happened 2 times, in 2 organisations.")
        page = devi.get(reverse("support_team_request", args=[self.lo.organism_id, self.circle.circle_uuid, request.request_uuid]))
        self.assertContains(page, "Quorum for a Board vote")
        self.assertContains(page, "9.3")
        self.assertContains(page, "INTEVIA itself")

    def test_a_closed_fault_that_happens_again_is_open_again_and_a_record_looked_at_twice_is_one_time(self):
        """TAR-1: S3 again. A fault closed and then met again is back in the list, with the reopening kept; a record that cannot be shown is reported once however often it is looked at."""
        support.refused_voting_rule(self.lo, **RULE)
        request = models.SupportRequest.objects.get(kind="FAULT")
        support.take(self.devi, request)
        support.close(self.devi, request, why="Mended.")
        support.refused_voting_rule(self.lo, **RULE)
        request.refresh_from_db()
        self.assertEqual((request.status, request.moves.last().why), ("NOT_TAKEN", "Reopened: it happened again"))
        record = uuid4()
        for _ in range(3):
            self.assertTrue(support.unshowable_record("enrolment", record, "Its Course could not be confirmed"))
        self.assertEqual(models.SupportFault.objects.get(key__startswith=support.RECORD_UNSHOWN).times.count(), 1)

    def test_a_closed_fault_that_comes_back_tells_support_once(self):
        """Return 320, point 1 (direction 335, box 2, point 3). Opened again, it is emailed to the team. A later telling of
        the same fault, while it is open, emails nobody."""
        from django.core import mail
        from email_foundation.models import AddressRecord
        AddressRecord.objects.update_or_create(identity=self.devi, defaults={
            "verified_address": "devi@example.invalid", "verified_at": support._now()})
        support.refused_voting_rule(self.lo, **RULE)
        request = models.SupportRequest.objects.get(kind="FAULT")
        support.take(self.devi, request)
        support.close(self.devi, request, why="Mended.")
        mail.outbox.clear()
        support.refused_voting_rule(self.lo, **RULE)
        support.refused_voting_rule(self.lo, **RULE)
        self.assertEqual([(message.to, message.subject) for message in mail.outbox],
                         [(["devi@example.invalid"], f"A closed request is open again for {support.SUPPORT_CIRCLE}: {request.number}")])

    def test_where_nobody_can_be_emailed_one_line_of_the_log_says_so(self):
        """Return 338, O7. A new fault, and the same one closed and back again, with a member who has no confirmed address.
        The line holds the request's number and the Circle, and nobody's name."""
        for act in ("new", "again"):
            with self.subTest(act), self.assertLogs("intevia.support", level="ERROR") as log:
                support.refused_voting_rule(self.lo, **RULE)
            request = models.SupportRequest.objects.get(kind="FAULT")
            self.assertEqual([record.getMessage() for record in log.records],
                             [f"Nobody could be emailed about request {request.number} in {support.SUPPORT_CIRCLE}."])
            support.take(self.devi, request)
            support.close(self.devi, request, why="Mended.")

    def test_a_persons_request_from_the_same_refusal_is_joined_to_the_fault(self):
        """TAR-1: S3 join. After the refusal the form tells the person Support already knows; their request is joined to the fault and shown under it."""
        from urllib.parse import urlencode
        met = support.refused_voting_rule(self.lo, **RULE)
        asker = signed_in(self.asker)
        form = reverse("support_ask") + "?" + urlencode({"from": "voting", "org": self.lo.organism_id, "about": met})
        self.assertContains(asker.get(form), "INTEVIA has already told Support what it refused and why.")
        press = {"kind": "PROBLEM", "words": "What do we do now?", "came_from": "voting", "organisation": str(self.lo.organism_id)}
        sent = asker.post(reverse("support_ask"), press | {"key": str(uuid4()), "about": "Voting will not turn on",
                                                           "about_record": met})
        self.assertEqual(sent.status_code, 302)
        joined = models.SupportRequest.objects.get(about="Voting will not turn on")
        self.assertEqual(joined.fault, models.SupportFault.objects.get())
        # Direction 183: the very time, and no other. The same page with no reference, or an altered one, joins nothing,
        # though the organisation has an older time of the same fault.
        plain = reverse("support_ask") + f"?from=voting&org={self.lo.organism_id}"
        self.assertNotContains(asker.get(plain), "INTEVIA has already told Support what it refused and why.")
        for about, reference in (("Voting is off again", ""), ("Voting is still off", met[:-2] + "xx")):
            asker.post(reverse("support_ask"), press | {"key": str(uuid4()), "about": about, "about_record": reference})
            self.assertIsNone(models.SupportRequest.objects.get(about=about).fault)
        own = models.SupportRequest.objects.get(kind="FAULT")
        self.assertContains(signed_in(self.devi).get(reverse("support_team_request", args=[
            self.lo.organism_id, self.circle.circle_uuid, own.request_uuid])), "Voting will not turn on")

    def test_the_figures_say_not_enough_yet_until_five_requests_are_closed(self):
        """TAR-1: figures. With one closed request the times read "Not enough yet"; with five they give the middle time, and the open requests are counted by tier."""
        devi = signed_in(self.devi)
        support.take(self.devi, self.made)
        support.close(self.devi, self.made, why="Answered.")
        first = devi.get(self.list)
        self.assertContains(first, "How Support is doing")
        self.assertContains(first, "Not enough yet")
        self.assertContains(first, "Fewer than 5 requests were closed in the last 30 days")
        for _ in range(4):
            more = support.ask(self.asker, key=uuid4(), kind="QUESTION", about="Another", words="Another question.")
            support.take(self.devi, more)
            support.close(self.devi, more, why="Answered.")
        models.SupportRequest.objects.filter(status="CLOSED").update(
            created_at=support._now() - timedelta(hours=3))
        support.ask(self.asker, key=uuid4(), kind="QUESTION", about="Still open", words="An open question.")
        shown = support.figures(support._now())
        self.assertEqual(shown["cards"][1]["value"], "Half within 3 hours")
        self.assertEqual(dict(shown["open"])["Tier 1: discuss and settle"], 1)
        self.assertContains(devi.get(self.list), "Half within 3 hours")
