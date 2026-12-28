"""Removing a person's data, box 1 (direction 178): the request's states, and the report for one person."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase

from core import models, removal, support
from tests import test_circle_vacancy_episode as vacancy
from tests.test_law_acts import add_member


class RemovalStateTests(TransactionTestCase):
    def setUp(self):
        formed, self.circle = vacancy.form_with_members()
        self.organisation = formed.lo
        self.privacy = formed.fx.founder_member.identity
        self.asker = add_member(formed.lo)
        user = self.asker.credential
        user.set_password("a test value, not a secret")
        user.save(update_fields=["password"])
        patched = patch.object(support, "is_privacy_coordinator", lambda identity: identity.pk == self.privacy.pk)
        patched.start()
        self.addCleanup(patched.stop)
        patched = patch.object(support, "tell_team", lambda *a, **k: None)
        patched.start()
        self.addCleanup(patched.stop)
        self.request = support.ask_removal(self.asker, key=uuid4())

    def test_seven_days_to_think_again_which_the_person_can_give_up_with_their_password(self):
        """TR2. The request waits seven days. A wrong password changes nothing. The right one sends it on at once."""
        self.assertEqual(removal.state(self.request), removal.THINKING)
        self.assertIn("Nothing has been removed yet.", removal.for_the_person(self.request))
        # The dates are the path here (XD3): the newest at the top, and a date still to come says "By".
        path = removal.path(self.request, for_person=False)
        self.assertEqual([(row["strong"], row["ahead"]) for row in path],
                         [("INTEVIA must answer", True), ("Decide", True), ("They can think again until then", True),
                          ("They asked", False)])
        self.assertEqual([row["strong"] for row in removal.path(self.request, for_person=True)],
                         ["INTEVIA must answer", "You can think again until then", "You asked"])
        later = self.request.created_at + timedelta(days=7, minutes=1)
        self.assertEqual(removal.state(self.request, later), removal.WITH_COORDINATOR)
        with self.assertRaisesMessage(support.Refused, "That is not your password."):
            removal.waive(self.asker, self.request, password="another value")
        self.assertEqual(removal.state(self.request), removal.THINKING)
        removal.waive(self.asker, self.request, password="a test value, not a secret")
        self.assertEqual(removal.state(self.request), removal.WITH_COORDINATOR)

    def test_the_person_reaches_their_own_page_and_withdraws_there(self):
        """F7 (direction 197, box 2). From their request the person reads where it stands, the way to leave each
        organisation, and what stays; a wrong password gives up nothing; they add a word, and they withdraw."""
        from django.urls import reverse
        from tests.test_uc1_office_page import signed_in
        me, own = signed_in(self.asker), reverse("support_request", args=[self.request.request_uuid])
        page = me.get(own)
        self.assertContains(page, "Remove my personal data")
        self.assertContains(page, "Thinking again")
        self.assertContains(page, "Your data can be removed once you have left each organisation.")
        self.assertContains(page, reverse("organisation_leave", args=[self.organisation.organism_id]))
        self.assertNotContains(page, "carries out your leaving")
        self.assertContains(page, "INTEVIA makes its best effort")
        refused = me.post(own, {"act": "waive", "password": "another value"})
        self.assertContains(refused, "That is not your password.", status_code=400)
        self.assertEqual(removal.state(self.request), removal.THINKING)
        self.assertEqual(me.post(own, {"key": str(uuid4()), "words": "My address is in one of my posts."}).status_code, 302)
        self.assertContains(me.get(own), "My address is in one of my posts.")
        other = signed_in(self.privacy).get(own)
        self.assertEqual(other.status_code, 404, "Nobody else opens a person's own page.")
        self.assertEqual(me.post(own, {"act": "withdraw"})["Location"], own + "?withdrawn=1")
        after = me.get(own + "?withdrawn=1")
        self.assertContains(after, "You have withdrawn this request. Nothing was removed.")
        listed = me.get(reverse("support_requests"))
        self.assertContains(listed, "· Withdrawn</small>")
        self.assertNotContains(listed, "· Closed</small>")
        self.assertNotContains(after, "Withdraw this request")
        self.assertNotContains(after, "What goes")

    def test_the_person_withdraws_and_nothing_was_removed(self):
        """Withdrawal closes the request, reports to the person that it is withdrawn and nothing was removed, and refuses a second withdrawal."""
        removal.withdraw(self.asker, self.request)
        self.assertEqual(removal.for_the_person(self.request), ["Your request is withdrawn.", "Nothing was removed."])
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, "CLOSED")
        with self.assertRaisesMessage(support.Refused, "already withdrawn"):
            removal.withdraw(self.asker, self.request)

    def test_another_office_holder_cannot_decide(self):
        """A founder who holds another office, but is not the fixture Privacy Coordinator, cannot decide a ready request."""
        from core import support_look
        from tests.test_law_acts import ordinary_birth
        organisation, officer = ordinary_birth()
        self.assertTrue(support_look.is_coordinator(officer, organisation))
        removal.waive(self.asker, self.request, password="a test value, not a secret")
        self.assertTrue(support.is_privacy_coordinator(self.privacy))
        self.assertFalse(support.is_privacy_coordinator(officer))
        self.assertEqual(removal.state(self.request), removal.WITH_COORDINATOR)
        before = list(models.SupportRequest.objects.filter(pk=self.request.pk).values())
        steps = list(models.RemovalStep.objects.filter(request=self.request).order_by("pk").values())
        grounds = list(models.RemovalGround.objects.filter(request=self.request).order_by("pk").values())
        with self.assertRaisesMessage(support.Refused, "Only the INTEVIA Privacy Coordinator"):
            removal.decide(officer, self.request, removal.REFUSED,
                           [(removal.Ground.OTHER, None, "A reason.")], kept="A letter.")
        self.assertEqual(list(models.SupportRequest.objects.filter(pk=self.request.pk).values()), before)
        self.assertEqual(list(models.RemovalStep.objects.filter(request=self.request).order_by("pk").values()), steps)
        self.assertEqual(list(models.RemovalGround.objects.filter(request=self.request).order_by("pk").values()), grounds)
        self.assertEqual(removal.state(self.request), removal.WITH_COORDINATOR)

    def test_only_the_privacy_coordinator_decides_and_what_is_kept_has_a_fixed_ground(self):
        """The tested person without the Privacy Coordinator office cannot decide; a refusal without a kept item is refused. A legal-claim refusal records the kept item without the supplied sentence, and tells the person the legal reason without suggesting they were a trustee."""
        removal.waive(self.asker, self.request, password="a test value, not a secret")
        with self.assertRaisesMessage(support.Refused, "Only the INTEVIA Privacy Coordinator"):
            removal.decide(self.asker, self.request, removal.GRANTED)
        with self.assertRaisesMessage(support.Refused, "what INTEVIA must keep"):
            removal.decide(self.privacy, self.request, removal.REFUSED)
        removal.decide(self.privacy, self.request, removal.REFUSED,
                       [(removal.Ground.LEGAL_CLAIM, None, "a sentence that is not kept for this ground")], kept="One letter.")
        kept = models.RemovalGround.objects.get()
        self.assertEqual((kept.ground, kept.kept, kept.sentence), ("LEGAL_CLAIM", "One letter.", ""))
        self.assertEqual(removal.state(self.request), removal.REFUSED)
        # They never sat on a Board, so nothing is said of a trustee (direction 335, box 2).
        self.assertIn("The reason is a legal claim.", removal.for_the_person(self.request))
        self.assertNotIn("Some records stay, such as what you did as a trustee.", removal.for_the_person(self.request))

    def test_there_is_no_third_decision(self):
        """Direction 345, point 1 (ruling ABM1). "Granted in part" is refused, and a step of that name opens no press."""
        from core import removal_press
        self.privacy.credential.set_password("a test value, not a secret")
        self.privacy.credential.save(update_fields=["password"])
        removal.waive(self.asker, self.request, password="a test value, not a secret")
        with self.assertRaisesMessage(support.Refused, "Choose granted or refused."):
            removal.decide(self.privacy, self.request, "GRANTED_IN_PART", [(removal.Ground.LEGAL_CLAIM, None, "")])
        models.RemovalStep.objects.create(request=self.request, step="GRANTED_IN_PART", at=support._now(), by=self.privacy)
        with self.assertRaisesMessage(support.Refused, "This request has not been granted."):
            removal_press.carry_out(self.privacy, self.request, number=self.request.number, password="a test value, not a secret")

    def test_a_refusal_without_what_is_kept_and_why_writes_nothing(self):
        """Direction 345, point 2. Nor is a request granted while the form still says that something is kept."""
        why, other = (removal.Ground.LEGAL_CLAIM, None, ""), (removal.Ground.OTHER, None, "A made-up reason.")
        removal.waive(self.asker, self.request, password="a test value, not a secret")
        for outcome, grounds, kept, said in (
                (removal.REFUSED, [], "One letter.", "A refusal says what"), (removal.REFUSED, [why], "", "A refusal says what"),
                (removal.REFUSED, [why], "   ", "A refusal says what"), (removal.REFUSED, [why, other], "One letter.", "A refusal says what"),
                (removal.REFUSED, [(removal.Ground.OTHER, None, " ")], "One letter.", "Another reason needs one sentence"),
                (removal.GRANTED, [], "One letter.", "keeps nothing"), (removal.GRANTED, [why], "", "keeps nothing")):
            with self.subTest(outcome=outcome, grounds=grounds, kept=kept), self.assertRaisesMessage(support.Refused, said):
                removal.decide(self.privacy, self.request, outcome, grounds, kept=kept)
            self.assertEqual((models.RemovalGround.objects.count(), removal.state(self.request)), (0, removal.WITH_COORDINATOR))

    def test_the_report_names_what_goes_and_what_stays(self):
        """F2. The report reads and changes nothing. It shows the membership and says plainly what cannot be promised."""
        found = removal.report(self.asker)
        self.assertEqual([(row["organisation"].pk, row["active"], row["only_coordinator"]) for row in found["memberships"]],
                         [(self.organisation.pk, True, False)])
        lines = removal.printed(found)
        self.assertIn("We cannot promise that every trace is gone.", lines)
        self.assertEqual(lines[-1], "INTEVIA makes its best effort, and does everything reasonably possible to remove every trace.")
        self.assertTrue(any(line.startswith("  Their name, as INTEVIA shows it") for line in lines))
        self.assertFalse([row for row in found["places"] if str(row["count"]).startswith("not read")],
                         "Every place in the report can be read on this database.")
