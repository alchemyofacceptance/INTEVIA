"""Support, box S1 (unit 22, direction 157): a person asks INTEVIA Support, and reads their own request under You."""

from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, support
from tests import test_law_acts as law
from tests.test_uc1_office_page import signed_in

ASKED = {"kind": "PROBLEM", "about": "Voting will not turn on",
         "words": "We pressed Turn on voting and were told a rule is refused.\nWhat do we do now?"}


@override_settings(ALLOWED_HOSTS=["testserver"])
class AskingSupportTests(TransactionTestCase):
    def setUp(self):
        """One organisation with its founder and one other member."""
        self.lo, self.founder = law.ordinary_birth(offering_choice="FREE")
        self.other = law.add_member(self.lo)
        self.form, self.list = reverse("support_ask"), reverse("support_requests")

    def sent(self, client, **more):
        answer = client.post(self.form, ASKED | {"key": str(uuid4())} | more)
        self.assertEqual(answer.status_code, 302, getattr(answer, "content", b"")[:400])
        return answer

    def test_a_member_asks_and_reads_the_request_under_you(self):
        """TAR-1: S1 ask. You has the link; the form sends one request to INTEVIA Support at tier 1 with the person's one organisation, and its opening is kept with its time; its own page shows the words and that nobody has taken it; the list has it."""
        me = signed_in(self.founder)
        self.assertContains(me.get(reverse("f0-you")), "Your requests to Support")
        self.assertContains(me.get(self.form), "Send to INTEVIA Support")
        answer = self.sent(me)
        made = models.SupportRequest.objects.get()
        self.assertEqual((made.sender, made.living_organism, made.status, made.tier, made.place),
                         (self.founder, self.lo, "NOT_TAKEN", "1", "INTEVIA"))
        opening = made.moves.get()
        self.assertEqual((opening.from_tier, opening.to_tier, opening.moved_by, opening.at),
                         ("", "1", self.founder, made.created_at))
        self.assertIn(str(made.request_uuid), answer["Location"])
        own = me.get(answer["Location"])
        self.assertContains(own, "We pressed Turn on voting and were told a rule is refused.")
        self.assertContains(own, "Nobody at INTEVIA Support has taken this yet.")
        self.assertContains(own, "Request " + made.number)
        self.assertContains(me.get(self.list), "Voting will not turn on")

    def test_a_form_sent_twice_makes_one_request(self):
        """TAR-1: S1 once. The same form pressed twice files one request, not two."""
        me, key = signed_in(self.founder), str(uuid4())
        for _ in range(2):
            self.sent(me, key=key)
        self.assertEqual(models.SupportRequest.objects.count(), 1)
        self.assertEqual((models.SupportMessage.objects.count(), models.SupportMove.objects.count()), (1, 1))

    def test_nobody_else_can_open_a_request_or_see_it_listed(self):
        """TAR-1: S1 mine alone. Another member of the same organisation is told the page is not there, and their own list is empty."""
        self.sent(signed_in(self.founder))
        made = models.SupportRequest.objects.get()
        other = signed_in(self.other)
        self.assertEqual(other.get(reverse("support_request", args=[made.request_uuid])).status_code, 404)
        listed = other.get(self.list)
        self.assertNotContains(listed, "Voting will not turn on")
        self.assertContains(listed, "You have not asked INTEVIA Support anything yet.")
        self.assertEqual(other.post(reverse("support_request", args=[made.request_uuid]),
                                    {"key": str(uuid4()), "words": "Mine too."}).status_code, 404)

    def test_the_person_adds_to_an_open_request_and_not_to_a_closed_one(self):
        """TAR-1: S1 add. Words added with Send appear on the request; once it is closed the box is gone and a send is refused with the reason."""
        me = signed_in(self.founder)
        self.sent(me)
        made = models.SupportRequest.objects.get()
        page = reverse("support_request", args=[made.request_uuid])
        self.assertEqual(me.post(page, {"key": str(uuid4()), "words": "Our meeting is on the 14th."}).status_code, 302)
        self.assertContains(me.get(page), "Our meeting is on the 14th.")
        models.SupportRequest.objects.filter(pk=made.pk).update(status="CLOSED")
        self.assertNotContains(me.get(page), "Add to this request")
        refused = me.post(page, {"key": str(uuid4()), "words": "One more thing."})
        self.assertContains(refused, "This request is closed", status_code=400)
        self.assertEqual(made.messages.count(), 2)


class ShownNameTests(SimpleTestCase):
    def test_a_replier_is_shown_as_a_first_name_and_a_last_initial(self):
        """TAR-1: WN5. "Devi Rao" reads "Devi R."; a single name is left as it is."""
        self.assertEqual(support.short_name("Devi Rao"), "Devi R.")
        self.assertEqual(support.short_name("Ana María de la Cruz"), "Ana C.")
        self.assertEqual(support.short_name("Devi"), "Devi")
