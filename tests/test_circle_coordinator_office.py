"""An empty Circle Coordinator's office is filled from its page, before and after the Circle is dormant."""
from datetime import UTC, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import Client, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import circle_recovery as page
from core import models
from intevia.test_postgresql_backend import clock
from src.intevia.services import circle_commands
from tests import committee_support, ilc_entry_support, test_sr_office_actions as office
from tests.test_uc1_office_page import assert_private, signed_in

REASON = "I would like to help this Circle with its planting and its records. " * 3


@override_settings(ALLOWED_HOSTS=["testserver"])
class CircleCoordinatorOfficeTests(TransactionTestCase):
    """A second Organisation Coordinator forms the Garden Circle, seats one member, and leaves the organisation."""

    def setUp(self):
        self.fx = office.SROfficeActionTests()
        self.fx._start_organism()
        self.lo, self.org = self.fx.organism, self.fx.organism.organism_id
        self.leaver, self.member, self.other = (self.fx._member().identity for _ in range(3))
        ilc_entry_support.appoint_coordinator(self.lo, self.fx.actor, self.leaver)
        circle_commands.form(credential=self.leaver.credential, organism_uuid=self.org, circle_uuid=uuid4(),
                             kind="GENERIC", purpose="Growing", name="Garden", short_label="Garden",
                             request_uuid=uuid4())
        self.circle = models.Circle.objects.get(parent_organism=self.lo, kind="GENERIC")
        committee_support.join({"credential": self.leaver.credential, "organism_uuid": self.org}, self.circle, self.member)
        self.url = reverse("circle_coordinator", args=[self.org, self.circle.circle_uuid])
        self.shown = reverse("circle_page", args=[self.org, self.circle.circle_uuid])
        self.parent, self.seated, self.outside = map(signed_in, (self.fx.actor, self.member, self.other))

    def leave(self):
        url = reverse("organisation_leave", args=[self.org])
        client = signed_in(self.leaver)
        client.post(url, {"word": "LEAVE", "command": client.get(url).context["command"]})
        self.assertEqual(self.holders(), [])

    def voting(self, on):
        from src.intevia.services import cq

        cq.change_settings(credential=self.fx.actor.credential, organism_uuid=self.org, predecessor=None,
                           changes={"enabled": on, "clarity_stage": False}, request_uuid=uuid4())

    def holders(self):
        return list(models.ContextualRoleAssignment.objects.filter(
            circle=self.circle, state="ACTIVE").values_list("membership__identity", flat=True))

    def press(self, client, command, **data):
        return client.post(self.url, {"command": command, **data})

    def row(self, client, group, number=0):
        return client.get(self.url).context[group][number]

    def ask(self):
        form = self.parent.get(self.url)
        chosen = next(key for key, _ in form.context["candidates"])
        self.assertRedirects(self.press(self.parent, form.context["ask"], member=chosen), self.shown,
                             fetch_redirect_response=False)

    def test_an_organisation_coordinator_takes_the_office(self):
        """The organisation's page and Home lead to the Circle; one press joins it and takes the office."""
        self.leave()
        home = reverse("shell")
        self.assertContains(self.parent.get(reverse("organisation_home", args=[self.org])), f'href="{self.shown}"')
        self.assertContains(self.parent.get(home), "Garden has no Circle Coordinator.")
        self.assertNotContains(self.outside.get(home), "Garden has no Circle Coordinator.")
        for client, label in ((self.parent, "Fill this office"), (self.outside, None)):
            shown = client.get(self.shown)
            self.assertContains(shown, "Garden has no Circle Coordinator")
            self.assertContains(shown, "An Organisation Coordinator can take the office, or ask a member of this Circle.")
            self.assertEqual(shown.context["circle_office"]["label"], label)
        read = self.parent.get(self.url)
        assert_private(self, read)
        self.assertContains(read, "You join Garden and become its Circle Coordinator at once.")
        command = read.context["take"]
        self.assertEqual(self.press(self.outside, command).status_code, 404, "A form belongs to the person it was shown to.")
        self.assertIsNone(self.outside.get(self.url).context.get("take"))
        self.assertRedirects(self.press(self.parent, command), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.fx.actor.pk])
        self.assertRedirects(self.press(self.parent, command), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.fx.actor.pk], "A repeat of the press adds nothing.")
        self.assertContains(self.parent.get(self.shown), "You are now Circle Coordinator of Garden.")
        self.assertNotContains(self.parent.get(self.shown), "has no Circle Coordinator")
        self.assertNotContains(self.parent.get(home), "Garden has no Circle Coordinator.")

    def test_a_member_is_asked_declines_then_accepts(self):
        """Only the person asked may answer. Accepting does not fill the office until it is completed."""
        self.leave()
        self.ask()
        self.assertContains(self.seated.get(reverse("shell")), "asked you to be a Circle Coordinator of Garden.")
        self.assertContains(self.seated.get(self.shown), "Answer the request")
        self.assertFalse(self.outside.get(self.url).context["asked"])
        self.assertRedirects(self.press(self.seated, self.row(self.seated, "asked")["decline"]), self.shown,
                             fetch_redirect_response=False)
        self.assertFalse(self.seated.get(self.url).context["asked"])
        self.ask()
        self.assertFalse(self.parent.get(self.url).context["accepted"])
        yes = self.row(self.seated, "asked")["consent"]
        for _ in range(2):
            self.assertRedirects(self.press(self.seated, yes), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [])
        self.assertFalse(self.seated.get(self.url).context["accepted"], "The person asked cannot appoint themself.")
        self.assertContains(self.parent.get(reverse("shell")), "accepted the office of Circle Coordinator of Garden.")
        done = self.row(self.parent, "accepted")["complete"]
        for _ in range(2):
            self.assertRedirects(self.press(self.parent, done), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.member.pk])

    def test_a_member_volunteers_only_where_no_vote_is_needed(self):
        """The engine's own rule decides. With voting on the member is told, and nothing is offered."""
        self.voting(True)
        self.leave()
        told = self.seated.get(self.url)
        self.assertContains(told, "a member who volunteers needs a vote")
        self.assertIsNone(told.context.get("take"))
        self.assertNotContains(self.outside.get(self.url), "a member who volunteers needs a vote")

    def test_a_member_volunteers_where_voting_is_off(self):
        self.voting(False)
        self.leave()
        self.assertContains(self.seated.get(reverse("shell")), "You can volunteer.")
        read = self.seated.get(self.url)
        self.assertContains(read, "You become Circle Coordinator of Garden at once.")
        self.assertIsNone(self.outside.get(self.url).context.get("take"), "A volunteer has joined this Circle.")
        self.assertRedirects(self.press(self.seated, read.context["take"]), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.member.pk])

    def test_a_dormant_circle_comes_back_and_an_earlier_request_still_counts(self):
        """A member asked before the deadline accepts after it. A member alone cannot bring the Circle back."""
        self.voting(False)
        self.leave()
        self.ask()
        stale = self.seated.get(self.url).context["take"]
        clock.advance_to(self.seated.get(self.url).context["deadline"] + timedelta(seconds=1))
        self.parent, self.seated = signed_in(self.fx.actor), signed_in(self.member)
        self.assertEqual(self.press(self.seated, stale).status_code, 404)
        read = self.seated.get(self.url)
        self.assertContains(read, "Garden is dormant.")
        self.assertIsNone(read.context.get("take"))
        self.press(self.seated, self.row(self.seated, "asked")["consent"])
        self.assertRedirects(self.press(self.parent, self.row(self.parent, "accepted")["complete"]), self.shown,
                             fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.member.pk])
        self.circle.refresh_from_db()
        self.assertEqual(self.circle.state, "ACTIVE")

    def test_an_organisation_coordinator_brings_a_dormant_circle_back(self):
        self.leave()
        clock.advance_to(self.parent.get(self.url).context["deadline"] + timedelta(seconds=1))
        self.parent = signed_in(self.fx.actor)
        read = self.parent.get(self.url)
        self.assertContains(read, "The Circle comes back into use.")
        self.assertRedirects(self.press(self.parent, read.context["take"]), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.fx.actor.pk])
        self.assertEqual(self.parent.get(self.shown).context["circle_office"]["vacant"], False)

    def test_the_only_organisation_coordinator_left_too(self):
        """The Circle says the organisation comes first. The engine opens no recovery period, so no date is shown."""
        from tests import test_c1b_departure as departure

        self.leave()
        self.assertTrue(self.parent.get(self.url).context["deadline"])
        ilc_entry_support.appoint_coordinator(self.lo, self.fx.actor, self.other)
        self.press(self.parent, self.parent.get(self.url).context["take"])
        service = departure.memberships.OrganismMembershipService(authority=self.fx.authority, clock=page.database_now)
        service.leave_organism(departure.DepartureTests().command(models.OrganismMembership.objects.get(
            living_organism=self.lo, identity=self.other)))
        service.leave_organism(departure.DepartureTests().command(self.fx.founder_member))
        shown = self.seated.get(self.shown)
        self.assertContains(shown, "needs an Organisation Coordinator first")
        self.assertContains(shown, reverse("organisation_recovery", args=[self.org]))
        url = reverse("organisation_recovery", args=[self.org])
        self.seated.post(url, {"command": self.seated.get(url).context["command"]})
        self.assertContains(self.seated.get(reverse("shell")), "Garden has no Circle Coordinator.")
        read = self.seated.get(self.url)
        self.assertIsNone(read.context["deadline"])
        self.assertNotContains(read, "becomes dormant")
        self.press(self.seated, read.context["take"])
        self.assertEqual(self.holders(), [self.member.pk])

    def test_a_request_to_join_says_that_it_waits(self):
        self.leave()
        asking = self.outside.get(self.shown)
        self.assertContains(asking, "Someone must take that office before your request can be answered.")
        self.outside.post(reverse("circle_join", args=[self.org, self.circle.circle_uuid]),
                          {"command": asking.context["applications"]["ask"], "message": REASON})
        self.assertContains(self.outside.get(self.shown), "Your request waits until this Circle has a Circle Coordinator")
        self.press(self.parent, self.parent.get(self.url).context["take"])
        after = self.outside.get(self.shown)
        self.assertContains(after, "A Circle Coordinator will consider your request.")
        self.assertEqual(len(self.parent.get(self.shown).context["applications"]["waiting"]), 1)

    def test_a_circle_coordinator_adds_another(self):
        """With the office held, its holder asks. An Organisation Coordinator who is not in it cannot."""
        holder = signed_in(self.leaver)
        self.assertContains(holder.get(self.shown), "Add another Circle Coordinator")
        self.assertNotContains(self.parent.get(self.shown), "Add another Circle Coordinator")
        self.assertFalse(self.parent.get(self.url).context["can"])
        form = holder.get(self.url)
        self.assertEqual(self.press(holder, form.context["ask"], member=str(uuid4())).status_code, 400)
        self.press(holder, form.context["ask"], member=form.context["candidates"][0][0])
        self.press(self.seated, self.row(self.seated, "asked")["consent"])
        self.press(holder, self.row(holder, "accepted")["complete"])
        self.assertCountEqual(self.holders(), [self.leaver.pk, self.member.pk])

    def test_a_changed_page_and_a_failure_record_nothing(self):
        self.leave()
        old = self.parent.get(self.url).context
        with patch.object(page.circle_commands, "recover_circle", side_effect=RuntimeError):
            self.assertContains(self.press(self.parent, old["take"]), page._REFUSED, status_code=409)
        self.ask()
        self.press(self.seated, self.row(self.seated, "asked")["consent"])
        self.assertContains(self.press(self.parent, old["take"]), "Nothing was recorded.", status_code=409)
        self.assertEqual(self.holders(), [])
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = self.parent.cookies
        self.assertEqual(strict.post(self.url, {"command": old["take"]}).status_code, 403)

    def second_member(self):
        committee_support.join({"credential": self.leaver.credential, "organism_uuid": self.org}, self.circle, self.other)

    def ask_and_accept(self, client, name=0):
        form = self.parent.get(self.url)
        self.press(self.parent, form.context["ask"], member=form.context["candidates"][name][0])
        self.press(client, self.row(client, "asked")["consent"])

    def test_a_member_takes_an_acceptance_back(self):
        """TAR-1: direction 246. The member takes it back, it leaves the Coordinator's Home, the record keeps both answers, and the member can be asked again."""
        self.leave()
        self.ask_and_accept(self.seated)
        self.assertContains(self.seated.get(self.shown), "See your answer")
        command = self.row(self.seated, "mine")["take_back"]
        self.assertEqual(self.press(self.parent, command).status_code, 404, "Only the member takes it back.")
        old = self.row(self.parent, "accepted")["complete"]
        for _ in range(2):
            self.assertRedirects(self.press(self.seated, command), self.shown, fetch_redirect_response=False)
        self.assertEqual(list(models.OfficeAppointmentConsent.objects.filter(
            assignment__circle=self.circle).order_by("ordinal").values_list("action", flat=True)),
                         ["CONSENT", "WITHDRAW"])
        home = self.parent.get(reverse("shell"))
        self.assertNotContains(home, "accepted the office")
        self.assertContains(home, "Garden has no Circle Coordinator.")
        self.assertEqual(self.press(self.parent, old).status_code, 409)
        self.assertEqual(self.holders(), [])
        self.ask_and_accept(self.seated)
        self.press(self.parent, self.row(self.parent, "accepted")["complete"])
        self.assertEqual(self.holders(), [self.member.pk])

    def test_a_coordinator_puts_an_acceptance_away(self):
        """TAR-1: direction 246. It leaves Home on both sides, the member reads it in kind words, nothing in the record changes, and an old page completes nothing."""
        self.leave()
        self.ask_and_accept(self.seated)
        read = self.row(self.parent, "accepted")
        before = list(models.OfficeAppointmentConsent.objects.values())
        self.assertEqual(self.press(self.seated, read["put_away"]).status_code, 404)
        for _ in range(2):
            self.assertRedirects(self.press(self.parent, read["put_away"]), self.shown, fetch_redirect_response=False)
        self.assertEqual(models.CircleOfficeSetAside.objects.get().person, self.fx.actor)
        self.assertEqual(list(models.OfficeAppointmentConsent.objects.values()), before)
        self.assertNotContains(self.parent.get(reverse("shell")), "accepted the office")
        self.assertEqual(self.press(self.parent, read["complete"]).status_code, 409)
        self.assertEqual(self.holders(), [])
        for url in (reverse("shell"), self.url):
            self.assertContains(self.seated.get(url), "Thank you for offering to be a Circle Coordinator of Garden.")
            self.assertNotContains(self.outside.get(url), "Thank you for offering")
        self.ask()
        self.assertNotContains(self.seated.get(self.url), "Thank you for offering", msg_prefix="Asked again.")

    def test_two_accept_and_one_is_appointed(self):
        """TAR-1: direction 246. The other reads it on Home and on the office page, and it waits for nobody."""
        self.second_member()
        self.leave()
        self.ask_and_accept(self.seated)
        self.ask_and_accept(self.outside)
        rows = {row["person"]: row for row in self.parent.get(self.url).context["accepted"]}
        self.press(self.parent, rows[self.member.pk]["complete"])
        self.assertEqual(self.holders(), [self.member.pk])
        self.assertEqual(self.press(self.parent, rows[self.other.pk]["complete"]).status_code, 409)
        for client in (self.seated, self.parent):
            self.assertNotContains(client.get(reverse("shell")), "accepted the office")
        self.assertFalse(self.seated.get(self.url).context["accepted"])
        self.assertNotContains(self.seated.get(reverse("shell")), "Thank you for offering")
        for url in (reverse("shell"), self.url):
            self.assertContains(self.outside.get(url), "Thank you for offering to be a Circle Coordinator of Garden.")
        self.assertContains(self.outside.get(self.url), "Garden has a Circle Coordinator.")
        clock.advance_to(page.database_now() + page.TOLD_FOR + timedelta(seconds=1))
        self.assertNotContains(signed_in(self.other).get(reverse("shell")), "Thank you for offering")

    def test_an_office_taken_after_an_acceptance_or_a_request_waits_for_nobody(self):
        """TAR-1: direction 246. When the Organisation Coordinator takes the office, neither the acceptance nor an open request goes on waiting."""
        self.second_member()
        self.leave()
        self.ask_and_accept(self.seated)
        self.ask()
        yes = self.row(self.outside, "asked")["consent"]
        self.press(self.parent, self.parent.get(self.url).context["take"])
        self.assertEqual(self.holders(), [self.fx.actor.pk])
        self.assertNotContains(self.parent.get(reverse("shell")), "Complete the appointment")
        self.assertNotContains(self.outside.get(reverse("shell")), "asked you to be")
        self.assertEqual(self.press(self.outside, yes).status_code, 409)
        self.assertContains(self.seated.get(reverse("shell")), "Thank you for offering")
        form = self.parent.get(self.url)
        self.assertEqual(len(form.context["candidates"]), 2, "Both can be asked again.")
        self.press(self.parent, form.context["ask"], member=form.context["candidates"][0][0])
        self.press(self.seated, self.row(self.seated, "asked")["consent"])
        self.press(self.parent, self.row(self.parent, "accepted")["complete"])
        self.assertCountEqual(self.holders(), [self.fx.actor.pk, self.member.pk])

    def test_the_words_are_true_for_the_reader(self):
        """TAR-1: direction 246. The deadline has its time. A member already asked is named as asked. Nobody is said to be alone while an answer is awaited."""
        self.leave()
        read = self.parent.get(self.url)
        self.assertContains(read, f'{read.context["deadline"].astimezone(UTC):%H:%M} UTC</time>')
        stale = read.context
        self.ask()
        again = self.press(self.parent, stale["ask"], member=stale["candidates"][0][0])
        self.assertContains(again, "has already been asked, and has not answered yet.", status_code=409)
        self.assertNotContains(again, "There is nobody else in this Circle to ask.", status_code=409)
        self.assertContains(again, "Every other member of this Circle has been asked", status_code=409)

    def test_home_reads_every_office_at_once(self):
        """TAR-1: direction 246. A person who can do nothing about five empty offices costs Home the same reads as with none, and no lock."""
        for number in range(4):
            circle_commands.form(credential=self.leaver.credential, organism_uuid=self.org, circle_uuid=uuid4(),
                                 kind="GENERIC", purpose="Growing", name=f"Plot {number}", short_label=f"P{number}",
                                 request_uuid=uuid4())
            plot = models.Circle.objects.filter(parent_organism=self.lo, kind="GENERIC").latest("pk")
            committee_support.join({"credential": self.leaver.credential, "organism_uuid": self.org}, plot, self.member)
        home = reverse("shell")
        self.outside.get(home)
        with CaptureQueriesContext(connection) as before:
            self.outside.get(home)
        self.leave()
        with CaptureQueriesContext(connection) as after:
            self.outside.get(home)
        self.assertEqual(len(after), len(before))
        self.assertFalse([row for row in after if "s015_lock_organisms" in row["sql"] and "circle" in row["sql"]])
        with CaptureQueriesContext(connection) as able:
            shown = self.parent.get(home)
        self.assertContains(shown, "has no Circle Coordinator.", count=5)
        print(f"HOME QUERIES none={len(before)} nothing-to-do={len(after)} five-to-fill={len(able)}")
