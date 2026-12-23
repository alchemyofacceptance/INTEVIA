"""Signed-in offers through both governed Coordinator windows."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, organisation_recovery as page
from intevia.test_postgresql_backend import clock
from src.intevia.services.clock import database_now
from tests import test_c1b_departure as departure, test_sr_office_actions as office
from tests.test_uc1_office_page import assert_private, signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class CoordinatorOfferTests(TransactionTestCase):
    def setUp(self):
        self.fx = office.SROfficeActionTests()
        self.fx._start_organism()
        self.lo = self.fx.organism
        self.member = self.fx._member()
        self.client = signed_in(self.member.identity)
        self.url = reverse("organisation_recovery", args=[self.lo.organism_id])
        self.home = reverse("organisation_home", args=[self.lo.organism_id])
        self.events = models.LivingOrganismEvent.objects.filter(living_organism=self.lo)

    def depart(self):
        service = departure.memberships.OrganismMembershipService(authority=self.fx.authority, clock=database_now)
        service.leave_organism(departure.DepartureTests().command(self.fx.founder_member))
        return self.events.get(action="WITHOUT_COORDINATOR")

    def test_first_offer_and_competing_member(self):
        """Only the winner gets an appointment. Repeats and the other offer leave no extra nomination."""
        other = self.fx._member()
        second = signed_in(other.identity)
        self.assertContains(self.client.get(self.url), "has an Organisation Coordinator")
        origin = self.depart()
        self.assertEqual(signed_in(self.fx.actor).get(self.url).status_code, 404)
        seats = models.ContextualRoleAssignment.objects.filter(
            membership__living_organism=self.lo, role_definition__code="COORDINATOR", circle=None)
        before = seats.count()
        first = self.client.get(self.url)
        assert_private(self, first)
        self.assertContains(first, "becomes dormant.")
        self.assertContains(first, "<p>Paused votes are counted at once, on the answers already given.</p>")
        self.assertContains(first, "<p>Members who have not answered cannot answer after you volunteer.</p>")
        self.assertContains(first, "<p>No other office can be filled until someone takes this one.</p>")
        self.assertContains(first, "<p>Any active member can volunteer.</p>")
        self.assertNotContains(first, "A vote to confirm")
        self.assertNotContains(first, "step down later")
        self.assertEqual((first.context["since"], first.context["deadline"]), (origin.effective_at, origin.effective_at + timedelta(days=30)))
        data = {"command": first.context["command"]}
        rival = {"command": second.get(self.url).context["command"]}
        self.assertEqual(second.post(self.url, data).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(data, member=str(other.membership_uuid))).status_code, 404)
        self.assertEqual(seats.count(), before)
        landed = self.client.post(self.url, data, follow=True)
        self.assertContains(landed, "You are now ")
        self.assertNotContains(landed, "See what you can do")
        self.assertRedirects(self.client.post(self.url, data), self.home, fetch_redirect_response=False)
        refused = second.post(self.url, rival)
        self.assertContains(refused, f"{self.member.identity.display_name} has just become Organisation Coordinator, "
                            "so your offer was not needed. Nothing has changed for you.", status_code=409)
        self.assertContains(refused, 'role="alert"', status_code=409)
        self.assertEqual(seats.count(), before + 1)
        self.assertFalse(seats.filter(membership=other).exists())
        self.assertEqual(seats.get(state="ACTIVE").membership, self.member)
        self.assertEqual(self.events.get(action="K2_RESTORED").predecessor, origin)

    def test_a_volunteer_sets_up_two_factor_authentication_first(self):
        """With the account pages open, a member without it gets set-up and no offer; the press records nothing."""
        from core.accounts.second_step import coordinator_rule
        from tests import second_step_support as second

        self.depart()
        seats = models.ContextualRoleAssignment.objects.filter(
            membership__living_organism=self.lo, role_definition__code="COORDINATOR", circle=None)
        before = seats.count()
        offered = self.client.get(self.url).context["command"]
        self.assertTrue(offered, "With the account pages closed the page offers as before.")
        with self.settings(INTEVIA_ACCOUNT_PAGES_ENABLED=True):
            shown = self.client.get(self.url)
            self.assertIsNone(shown.context["command"])
            self.assertNotContains(shown, 'name="command"')
            self.assertContains(shown, coordinator_rule.BEFORE_VOLUNTEERING)
            self.assertContains(shown, coordinator_rule.COMES_BACK)
            self.assertContains(shown, 'href="%s"' % coordinator_rule.set_up_address(self.url))
            with self.assertLogs("core.organisation_recovery", "WARNING") as heard:
                refused = self.client.post(self.url, {"command": offered})
            self.assertContains(refused, coordinator_rule.VOLUNTEER_REFUSED, status_code=403)
            self.assertIn("Two-factor authentication is not on.", heard.output[0])
            self.assertEqual(seats.count(), before)
            self.assertFalse(self.events.filter(action="K2_RESTORED").exists())
            _, _, tag = second.turn_on(self, self.member.identity, "governed-test-password")
            second.pass_session(self.client, tag)
            back = self.client.get(self.url)
            self.assertNotContains(back, coordinator_rule.BEFORE_VOLUNTEERING)
            done = self.client.post(self.url, {"command": back.context["command"]})
            self.assertRedirects(done, self.home, fetch_redirect_response=False)
        self.assertEqual(seats.get(state="ACTIVE").membership, self.member)

    def test_fresh_offer_in_second_window(self):
        """A late worker cannot extend the first window or stop a fresh volunteer reactivating the organisation."""
        origin = self.depart()
        clock.advance_to(origin.effective_at + timedelta(days=30, minutes=-1))
        self.client = signed_in(self.member.identity)
        old = self.client.get(self.url).context["command"]
        clock.advance_to(origin.effective_at + timedelta(days=30))
        changed = self.client.post(self.url, {"command": old})
        self.assertContains(changed, "Something this page showed changed while it was open. "
                            "Your offer was not recorded. Read the page again.", status_code=409)
        self.assertContains(changed, 'role="alert"', status_code=409)
        self.assertContains(changed, "is dormant.", status_code=409)
        self.assertEqual(changed.context["deadline"], origin.effective_at + timedelta(days=60))
        self.assertFalse(self.events.filter(action="K2_DEACTIVATE").exists())
        self.assertRedirects(self.client.post(self.url, {"command": changed.context["command"]}),
                             self.home, fetch_redirect_response=False)
        self.lo.refresh_from_db()
        self.assertEqual(self.lo.state, "ACTIVE")
        self.assertEqual(self.events.get(action="K2_RESTORED").predecessor, self.events.get(action="K2_DEACTIVATE"))

    def test_member_cards_and_restoration(self):
        """An ordinary member sees both offers. Each ends independently and the named notice lasts exactly 14 days."""
        from tests.test_law_acts import add_member

        other = office.SROfficeActionTests()
        other._start_organism()
        with patch("tests.test_sr_office_guards.seed_identity", return_value=self.member.identity_id):
            add_member(other.organism)
        volunteer = self.fx._member()
        first = signed_in(volunteer.identity)
        self.depart()
        service = departure.memberships.OrganismMembershipService(authority=other.authority, clock=database_now)
        service.leave_organism(departure.DepartureTests().command(other.founder_member))
        second_url = reverse("organisation_recovery", args=[other.organism.organism_id])
        home = reverse("shell")
        waiting = self.client.get(home)
        assert_private(self, waiting)
        self.assertContains(waiting, "has no Organisation Coordinator.", count=2)
        self.assertContains(waiting, "Any active member can volunteer.", count=2)
        self.assertContains(waiting, self.url)
        self.assertContains(waiting, second_url)
        self.assertNotContains(waiting, "Nothing is waiting for you.")
        self.assertNotContains(first.get(home), second_url)
        self.assertNotContains(signed_in(self.fx.actor).get(home), self.url)
        form = first.get(self.url)
        landed = first.post(self.url, {"command": form.context["command"]}, follow=True)
        line = f"{volunteer.identity.display_name} volunteered and became Organisation Coordinator on "
        self.assertContains(landed, line)
        ordinary = self.client.get(self.home)
        self.assertContains(ordinary, line)
        self.assertNotContains(ordinary, "See what you can do")
        # A wording check only. No confirming vote exists yet (C1-1495), so none is promised
        # even with voting on. The one kept place still reaches the notice when it is filled.
        with patch.object(page, "voting_enabled", return_value=True):
            self.assertEqual(page.CONFIRMATION, "")
            self.assertNotContains(self.client.get(self.home), "A vote to confirm")
            with patch.object(page, "CONFIRMATION", "The kept place for the confirming vote."):
                self.assertContains(self.client.get(self.home), "The kept place for the confirming vote.", count=1)
        left = self.client.get(home)
        self.assertNotContains(left, self.url)
        self.assertContains(left, second_url)
        end = self.events.get(action="K2_RESTORED").effective_at + timedelta(days=14)
        self.assertIn(line, page.restored_notice(self.lo, end - timedelta(microseconds=1))["restoration"])
        self.assertEqual(page.restored_notice(self.lo, end), {})

    def test_request_dies_between_the_two_commands(self):
        """Offers left proposed by requests that died do not stop the same member volunteering again."""
        other = self.fx._member()
        self.depart()
        seats = models.ContextualRoleAssignment.objects.filter(
            membership__living_organism=self.lo, role_definition__code="COORDINATOR", circle=None)
        # A dead process runs no handler: the second command never happens and nothing is withdrawn.
        with patch.object(page.roles.OrganismRoleService, "transition_assignment",
                          side_effect=RuntimeError("process died")), patch.object(page, "_withdraw"):
            for person in (self.member, other):
                client = signed_in(person.identity)
                died = client.post(self.url, {"command": client.get(self.url).context["command"]})
                self.assertEqual(died.status_code, 409)
                self.assertEqual(seats.filter(membership=person, state="PROPOSED").count(), 1)
        self.assertFalse(self.events.filter(action="K2_RESTORED").exists())
        client = signed_in(self.member.identity)
        again = client.get(self.url)
        self.assertContains(again, "needs an Organisation Coordinator")
        self.assertRedirects(client.post(self.url, {"command": again.context["command"]}),
                             self.home, fetch_redirect_response=False)
        self.assertEqual(seats.get(state="ACTIVE").membership, self.member)
        self.assertEqual(self.events.filter(action="K2_RESTORED").count(), 1)

    def test_refusals_and_exclusive_close(self):
        """Inactive members, service refusals and day 60 never appoint. Home drops a closed vacancy even before catch-up."""
        from tests.test_office_record_services import fixture_membership_state

        inactive = self.fx._member()
        reader = signed_in(inactive.identity)
        origin = self.depart()
        before = models.ContextualRoleAssignment.objects.count()
        home = reverse("shell")
        pending = reader.get(self.url).context["command"]
        fixture_membership_state(self.lo, self.fx.actor, inactive.identity, "PROBATIONARY")
        self.assertContains(reader.get(home), self.url)
        self.assertContains(reader.post(self.url, {"command": pending}),
                            "Only active members can volunteer. Nothing has changed.", status_code=403)
        refusal = reader.get(self.url)
        self.assertContains(refusal, "Only active members can volunteer. Nothing has changed.", status_code=403)
        self.assertNotContains(refusal, 'name="command"', status_code=403)
        self.assertContains(refusal, 'role="alert"', status_code=403)
        form = self.client.get(self.url)
        with patch.object(page, "_appoint", side_effect=page.roles.S015AssignmentEdgeRefused("Office unavailable")):
            failure = self.client.post(self.url, {"command": form.context["command"]})
        self.assertContains(failure, "We could not record this. Nothing has changed. Please try again.", status_code=409)
        # The view's answer only. Two real connections racing for the lock are not exercised here.
        with patch.object(page, "_one_offer", side_effect=page._OfferInProgress), \
                patch.object(page, "_appoint") as appoint:
            busy = self.client.post(self.url, {"command": form.context["command"]})
            appoint.assert_not_called()
        self.assertContains(busy, "An offer to volunteer is being recorded at this moment. Look at the organisation&#x27;s page in a minute.", status_code=409)
        self.assertContains(busy, 'name="command"', status_code=409)
        self.assertContains(failure, 'role="alert"', status_code=409)
        end = origin.effective_at + timedelta(days=60)
        clock.advance_to(end - timedelta(minutes=1))
        client = signed_in(self.member.identity)
        old = client.get(self.url)
        self.assertContains(client.get(home), self.url)
        clock.advance_to(end)
        closed = client.post(self.url, {"command": old.context["command"]})
        self.assertContains(closed, "so an Organisation Coordinator can no longer be appointed. Its record is kept.", status_code=409)
        self.assertContains(closed, 'role="alert"', status_code=409)
        self.assertNotContains(client.get(home), self.url)
        self.assertEqual(self.events.latest("sequence"), origin)
        self.assertEqual(models.ContextualRoleAssignment.objects.count(), before)
        page.recovery.advance("default", self.lo.pk)
        self.assertEqual(self.events.latest("sequence").action, "K2_DISSOLVE")
        self.assertContains(client.get(self.url), "Its record is kept.", status_code=409)
        self.assertNotContains(client.get(home), self.url)

    def cross(self, moment):
        """Advance the clock to a deadline after the real proposal and before the appointment."""
        propose = page.roles.OrganismRoleService.propose_assignment

        def proposed_then_late(service, command):
            offer = propose(service, command)
            clock.advance_to(moment)
            return offer

        return patch.object(page.roles.OrganismRoleService, "propose_assignment", autospec=True,
                            side_effect=proposed_then_late)

    def test_first_deadline_passes_between_the_two_commands(self):
        """Day 30 falling between the proposal and the appointment still restores the organisation."""
        origin = self.depart()
        clock.advance_to(origin.effective_at + timedelta(days=30, minutes=-1))
        client = signed_in(self.member.identity)
        form = client.get(self.url)
        with self.cross(origin.effective_at + timedelta(days=30)):
            answer = client.post(self.url, {"command": form.context["command"]})
        self.assertRedirects(answer, self.home, fetch_redirect_response=False)
        self.assertEqual(self.events.filter(action="K2_RESTORED").count(), 1)

    def test_final_deadline_passes_between_the_two_commands(self):
        """Day 60 falling between the two commands shows the dated closing card, not an uncertain answer."""
        origin = self.depart()
        end = origin.effective_at + timedelta(days=60)
        clock.advance_to(end - timedelta(minutes=1))
        client = signed_in(self.member.identity)
        form = client.get(self.url)
        with self.cross(end), patch.object(page.log, "error", wraps=page.log.error) as report:
            closed = client.post(self.url, {"command": form.context["command"]})
        self.assertContains(closed, "so an Organisation Coordinator can no longer be appointed. Its record is kept.",
                            status_code=409)
        self.assertFalse(self.events.filter(action="K2_RESTORED").exists())
        self.assertFalse(models.ContextualRoleAssignment.objects.filter(
            membership=self.member, role_definition__code="COORDINATOR", state="ACTIVE").exists())
        self.assertIn("Coordinator offer cleanup failed.", str(report.call_args_list))

    def test_second_command_refused_withdraws_the_consent(self):
        """When the appointment itself is refused, the member's own proposal is withdrawn and they can offer again."""
        self.depart()
        seats = models.ContextualRoleAssignment.objects.filter(
            membership=self.member, role_definition__code="COORDINATOR", circle=None)
        form = self.client.get(self.url)
        with patch.object(page.roles.OrganismRoleService, "transition_assignment",
                          side_effect=page.roles.S015AssignmentEdgeRefused("Office unavailable")):
            failure = self.client.post(self.url, {"command": form.context["command"]})
        self.assertContains(failure, "You were not appointed. Your offer and its withdrawal are on the record. "
                            "You can volunteer again.", status_code=409)
        self.assertNotContains(failure, "Nothing has changed", status_code=409)
        # No edge leads out of PROPOSED but the appointment. The withdrawal is the member's own consent row.
        proposal = seats.get()
        self.assertEqual(proposal.state, "PROPOSED")
        self.assertEqual(list(models.OfficeAppointmentConsent.objects.filter(
            assignment=proposal, actor=self.member.identity).values_list("action", flat=True)), ["WITHDRAW"])
        self.assertRedirects(self.client.post(self.url, {"command": failure.context["command"]}),
                             self.home, fetch_redirect_response=False)

    def test_an_offer_in_progress_is_said_without_saying_whose(self):
        """A second press while an offer is being recorded is told what is true whoever is volunteering."""
        self.depart()
        form = self.client.get(self.url)
        with patch.object(page, "_one_offer", side_effect=page._OfferInProgress), \
                patch.object(page.log, "warning", wraps=page.log.warning) as report:
            busy = self.client.post(self.url, {"command": form.context["command"]})
        self.assertContains(busy, "An offer to volunteer is being recorded at this moment.", status_code=409)
        self.assertNotContains(busy, "Someone else", status_code=409)
        self.assertIn("it may be this member's own", str(report.call_args_list))
        self.assertFalse(self.events.filter(action="K2_RESTORED").exists())

    def test_an_offer_left_standing_is_never_hidden_behind_an_unavailable_page(self):
        """If the withdrawal fails and the page can no longer be read, the answer is that the result is not known."""
        self.depart()
        form = self.client.get(self.url)
        read = page._read
        reads = []

        def unreadable_after_the_offer(request, org):
            reads.append(org)
            if len(reads) > 1:
                raise page.navigation.NavigationUnavailable()
            return read(request, org)

        with patch.object(page.roles.OrganismRoleService, "transition_assignment",
                          side_effect=page.roles.S015AssignmentEdgeRefused("Office unavailable")), \
                patch.object(page, "_withdraw", side_effect=RuntimeError("withdrawal failed")), \
                patch.object(page, "_read", side_effect=unreadable_after_the_offer):
            hidden = self.client.post(self.url, {"command": form.context["command"]})
        self.assertContains(hidden, "We could not confirm the result.", status_code=503)
        self.assertEqual(len(reads), 2)
        self.assertEqual(models.ContextualRoleAssignment.objects.filter(
            membership=self.member, role_definition__code="COORDINATOR", state="PROPOSED").count(), 1)
