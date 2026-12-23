"""Exercise the member's own confirmation and its recorded consequences."""

from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError, OperationalError, connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, organisation_leave as leaving
from src.intevia.services import circle_commands, organism_departure, organism_membership_service
from src.intevia.services.clock import database_now
from src.intevia.services.education_taking_dates import sc_taking_state
from src.intevia.services.organism_membership_service import OrganismMembershipReader
from tests import test_education_date_taking as taking
from tests import test_law_acts as law
from tests import test_sr_office_actions as office
from tests.test_uc1_office_page import assert_private, signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class LeavingTests(TransactionTestCase):
    def test_two_holders_falling_to_one_is_a_shortage_and_not_a_vacancy(self):
        """Where an office needs two and two hold it, the one who leaves is told of too few, and the other stays in office."""
        fx = office.SROfficeActionTests()
        fx._start_organism()
        lo = fx.organism
        url = reverse("organisation_leave", args=[lo.organism_id])
        _, definition = fx._define()
        leaver, _ = fx._appoint(definition)
        stayer, _ = fx._appoint(definition)
        models.EssentialCoverageRequirement.objects.create(
            living_organism=lo, roster_version=1, responsibility_domain_code="TEST_TWO_HOLDERS",
            qualifying_role_code=definition.code, scope=definition.scope, minimum_active_occupants=2,
            effective_from=database_now())
        client = signed_in(leaver.identity)
        shown = client.get(url)
        self.assertContains(shown, "There will be too few people to cover the office of ")
        self.assertContains(shown, " until someone is appointed. That will be recorded.")
        self.assertNotContains(shown, "will be vacant")
        self.assertNotContains(shown, "only Organisation Coordinator")
        response = client.post(url, {"word": "LEAVE", "command": shown.context["command"]})
        self.assertRedirects(response, reverse("shell"), fetch_redirect_response=False)
        self.assertTrue(models.ContextualRoleAssignment.objects.filter(
            membership=stayer, role_definition__code=definition.code, state="ACTIVE").exists(),
            "The other holder is still in office: the office was short, never vacant.")

    def test_office_and_last_member(self):
        """Only the member can review the vacancy, and only the final member sees and confirms closure."""
        fx = office.SROfficeActionTests()
        fx._start_organism()
        lo = fx.organism
        url = reverse("organisation_leave", args=[lo.organism_id])
        founder = signed_in(fx.actor)
        self.assertContains(founder.get(url), " is active or on probation. When you leave, ")
        _, definition = fx._define()
        member, assignment = fx._appoint(definition)
        models.EssentialCoverageRequirement.objects.create(
            living_organism=lo, roster_version=1, responsibility_domain_code="TEST_SECOND_DOMAIN",
            qualifying_role_code=definition.code, scope=definition.scope, minimum_active_occupants=1,
            effective_from=database_now())
        client = signed_in(member.identity)
        shown = client.get(url)
        self.assertContains(shown, "There will be too few people to cover the office of ")
        self.assertContains(shown, " until someone is appointed. That will be recorded.")
        self.assertNotContains(shown, "will be vacant")
        self.assertNotContains(shown, "only Organisation Coordinator")
        self.assertNotContains(shown, "No other member of")
        self.assertContains(founder.get(url), "only Organisation Coordinator")
        self.assertNotContains(founder.get(url), "cover the office of ")
        response = client.post(url, {"word": "LEAVE", "command": shown.context["command"]})
        self.assertRedirects(response, reverse("shell"), fetch_redirect_response=False)
        assignment.refresh_from_db()
        self.assertEqual(assignment.state, "ENDED")
        self.assertEqual(client.get(url).status_code, 404)
        last = founder.get(url)
        self.assertContains(last, "This cannot be undone.")
        self.assertNotContains(last, "only Organisation Coordinator")
        home = founder.post(url, {"word": "LEAVE", "command": last.context["command"]}, follow=True)
        self.assertContains(home, "is now closed.")
        lo.refresh_from_db()
        self.assertEqual(lo.state, "CLOSED")

    def test_failure_after_the_departure_is_recorded(self):
        """A database failure after the departure committed is answered from the record, never as unchanged."""
        fx = office.SROfficeActionTests()
        fx._start_organism()
        member = fx._member()
        client = signed_in(member.identity)
        url = reverse("organisation_leave", args=[fx.organism.organism_id])
        shown = client.get(url)
        submit = leaving._submit

        def recorded_then_lost(*args):
            submit(*args)
            raise DatabaseError("connection lost after commit")

        with patch.object(leaving, "_submit", side_effect=recorded_then_lost):
            answer = client.post(url, {"word": "LEAVE", "command": shown.context["command"]}, follow=True)
        self.assertTrue(models.OrganismMembershipTransition.objects.filter(
            membership=member, resulting_state="ENDED", reason_class="VOLUNTARY").exists())
        self.assertEqual(answer.redirect_chain, [(reverse("shell"), 302)])
        self.assertNotContains(answer, "Nothing has changed")
        self.assertContains(answer, "You have left ")

    def test_lost_connection_while_recording_is_answered_as_unknown(self):
        """A connection lost while the command is recorded, with no departure to be seen, is never called unchanged."""
        fx = office.SROfficeActionTests()
        fx._start_organism()
        member = fx._member()
        client = signed_in(member.identity)
        url = reverse("organisation_leave", args=[fx.organism.organism_id])
        shown = client.get(url)
        with patch.object(leaving, "_submit", side_effect=OperationalError("server closed the connection")):
            answer = client.post(url, {"word": "LEAVE", "command": shown.context["command"]}, follow=True)
        self.assertEqual(answer.redirect_chain, [(reverse("shell"), 302)])
        self.assertContains(answer, "We could not confirm the result.")
        self.assertNotContains(answer, "Nothing has changed")

    def test_repeat_refused_before_the_command_finds_its_first_press(self):
        """A repeat whose first press lands while it is being read goes Home, whatever refusal the read would give."""
        fx = office.SROfficeActionTests()
        fx._start_organism()
        url = reverse("organisation_leave", args=[fx.organism.organism_id])
        read = leaving._read
        refusals = (leaving.education_taking_dates.UnclearTaking("unclear"), RuntimeError("driver"), None)
        for refusal in refusals:
            member = fx._member()
            client = signed_in(member.identity)
            command = client.get(url).context["command"]
            key = signing.loads(command, salt=leaving._SALT)[2]

            def first_press_lands(request, org, refusal=refusal, key=key):
                facts = read(request, org)
                leaving._submit(request, facts, key)
                if refusal is None:
                    # The reviewed facts no longer match: the page would say they changed.
                    return dict(facts, fingerprint="changed")
                raise refusal

            with patch.object(leaving, "_read", side_effect=first_press_lands):
                repeat = client.post(url, {"word": "LEAVE", "command": command})
            self.assertRedirects(repeat, reverse("shell"), fetch_redirect_response=False)
            self.assertEqual(models.OrganismMembershipTransition.objects.filter(
                membership=member, resulting_state="ENDED").count(), 1)

    def test_closing_lookup_failure_keeps_the_confirmed_departure(self):
        """If asking whether the organisation closed fails, the member is still told they have left."""
        fx = office.SROfficeActionTests()
        fx._start_organism()
        client = signed_in(fx.actor)
        url = reverse("organisation_leave", args=[fx.organism.organism_id])
        shown = client.get(url)
        success = leaving._success

        def closing_unreadable(*args):
            with patch.object(models.LivingOrganismEvent.objects, "filter", side_effect=DatabaseError("lost")):
                return success(*args)

        with patch.object(leaving, "_success", side_effect=closing_unreadable), \
                patch.object(leaving.log, "error", wraps=leaving.log.error) as report:
            answer = client.post(url, {"word": "LEAVE", "command": shown.context["command"]}, follow=True)
        self.assertContains(answer, "You have left ")
        self.assertNotContains(answer, "is now closed.")
        self.assertIn("whether the organisation closed could not be read", str(report.call_args))

    def test_repeat_with_an_unreadable_or_racing_receipt(self):
        """A repeat never says nothing changed on an unreadable receipt, and finds its own first press after a race."""
        fx = office.SROfficeActionTests()
        fx._start_organism()
        member = fx._member()
        client = signed_in(member.identity)
        url = reverse("organisation_leave", args=[fx.organism.organism_id])
        data = {"word": "LEAVE", "command": client.get(url).context["command"]}
        endings = models.OrganismMembershipTransition.objects.filter(membership=member, resulting_state="ENDED")
        with patch.object(leaving, "_completed", side_effect=DatabaseError("lost")):
            unsure = client.post(url, data, follow=True)
        self.assertContains(unsure, "We could not confirm the result.")
        self.assertNotContains(unsure, "Nothing has changed")
        self.assertFalse(endings.exists())
        read = leaving._read
        key = signing.loads(data["command"], salt=leaving._SALT)[2]

        def first_press_lands(request, org):
            # The first press commits after this repeat's empty look and before its membership read.
            leaving._submit(request, read(request, org), key)
            raise leaving.navigation.NavigationUnavailable()

        with patch.object(leaving, "_read", side_effect=first_press_lands):
            raced = client.post(url, data)
        self.assertRedirects(raced, reverse("shell"), fetch_redirect_response=False)
        self.assertEqual(endings.count(), 1)


@override_settings(ALLOWED_HOSTS=["testserver"])
class LeavingWithCourseTests(taking.TakingFixture, TransactionTestCase):
    def test_departure_is_personal_and_once(self):
        """The last Coordinator ends their own places once, retains Course history and opens recovery."""
        row = self.launch()
        other = law.add_member(self.lo)
        person = signed_in(self.actor)
        org = self.lo.organism_id
        circle_commands.form(credential=self.actor.credential, organism_uuid=org, circle_uuid=uuid4(),
                             kind="GENERIC", purpose="Growing", name="Garden", short_label="Garden",
                             request_uuid=uuid4())
        url = reverse("organisation_leave", args=[org])
        link = person.get(reverse("organisation_home", args=[org]))
        self.assertContains(link, "Your membership")
        self.assertContains(link, f'href="{url}"')
        places = models.CircleParticipation.objects.filter(membership=row.membership)
        endings = models.CircleParticipationEnd.objects.filter(participation__in=places)
        history = models.OrganismMembershipTransition.objects.filter(membership=row.membership)
        offices = models.ContextualRoleAssignment.objects.filter(membership=row.membership)
        before = (history.count(), list(offices.values_list("head_state_event_id", flat=True)))
        page = person.get(url)
        assert_private(self, page)
        for words in ("Organisation Coordinator", "Garden", "Independent study", "only Organisation Coordinator",
                      "<p>The record keeps the Courses you took.</p>",
                      "<p>You cannot open them here after you leave.</p>"):
            self.assertContains(page, words)
        self.assertNotContains(page, "You can still review")
        self.assertContains(page, "Circle Coordinator (Garden)")
        self.assertContains(page, "Your offices: ")
        self.assertContains(page, 'autocapitalize="characters"')
        self.assertNotContains(page, "No other member of")
        plain = signed_in(other).get(url)
        for words in ("Your office", "Garden", "Independent study", "only Organisation Coordinator", "No other member of"):
            self.assertNotContains(plain, words)
        command = page.context["command"]
        self.assertEqual(signed_in(other).post(url, {"word": "LEAVE", "command": command}).status_code, 404)
        for wrong in ("leave", "LEAVE ", ["LEAVE", "LEAVE"]):
            refused = person.post(url, {"word": wrong, "command": command})
            self.assertContains(refused, "Type LEAVE in capitals to confirm. Nothing has changed.", status_code=400)
        self.assertEqual((history.count(), list(offices.values_list("head_state_event_id", flat=True))), before)
        self.assertFalse(endings.exists())
        self.assertFalse(models.CourseWithdrawal.objects.filter(taking=row).exists())
        data = {"word": "LEAVE", "command": command}
        home = person.post(url, data, follow=True)
        self.assertEqual(home.redirect_chain, [(reverse("shell"), 302)])
        self.assertContains(home, "You have left ")
        self.assertContains(home, "Recorded ")
        self.assertNotContains(home, "is now closed.")
        self.assertNotIn(org, [item.organism_id for item in
                               OrganismMembershipReader().list_own_memberships(self.actor)])
        self.assertRedirects(person.post(url, data), reverse("shell"), fetch_redirect_response=False)
        end = history.get(resulting_state="ENDED", reason_class="VOLUNTARY")
        self.assertEqual(endings.filter(composed_from_event_uuid=end.event_uuid).count(), places.count())
        self.assertFalse(offices.exclude(state="ENDED").exists())
        self.assertTrue(models.LivingOrganismEvent.objects.filter(
            living_organism=self.lo, action="WITHOUT_COORDINATOR").exists())
        self.assertEqual(models.CourseWithdrawal.objects.get(taking=row).cause, "DEPARTURE")
        self.assertEqual(sc_taking_state(row.pk, database_now()).status, "WITHDRAWN")
        retained = models.CourseEnrolment.objects.get(learner=self.actor, pk=row.pk)
        self.assertEqual(retained.accepted_release.definition.course_name, "Independent study")
        self.assertEqual(retained.reading_revision, row.reading_revision)


@override_settings(ALLOWED_HOSTS=["testserver"])
class LeavingCircleFormerTests(TransactionTestCase):
    """A second Organisation Coordinator forms the Garden Circle as its only place, then leaves the organisation."""

    def setUp(self):
        from tests import ilc_entry_support

        self.fx = office.SROfficeActionTests()
        self.fx._start_organism()
        self.lo = self.fx.organism
        self.org = self.lo.organism_id
        self.leaver = self.fx._member().identity
        ilc_entry_support.appoint_coordinator(self.lo, self.fx.actor, self.leaver)
        circle_commands.form(credential=self.leaver.credential, organism_uuid=self.org, circle_uuid=uuid4(),
                             kind="GENERIC", purpose="Growing", name="Garden", short_label="Garden",
                             request_uuid=uuid4())
        self.circle = models.Circle.objects.get(parent_organism=self.lo, kind="GENERIC")
        self.membership = models.OrganismMembership.objects.get(identity=self.leaver, living_organism=self.lo)
        self.place = models.CircleParticipation.objects.get(circle=self.circle, membership=self.membership)
        self.url = reverse("organisation_leave", args=[self.org])

    def circle_state(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.circle_effective_state(%s,public.intevia_clock_statement(),"
                           "public.intevia_clock_statement())", [self.circle.pk])
            return cursor.fetchone()[0]

    def confirm(self, client, shown):
        self.assertRedirects(client.post(self.url, {"word": "LEAVE", "command": shown.context["command"]}),
                             reverse("shell"), fetch_redirect_response=False)
        return models.OrganismMembershipTransition.objects.get(
            membership=self.membership, resulting_state="ENDED", reason_class="VOLUNTARY")

    def the_others_keep_their_organisation(self):
        self.lo.refresh_from_db()
        self.assertEqual(self.lo.state, "ACTIVE", "The organisation must stay open for the members who remain.")
        self.assertTrue(models.ContextualRoleAssignment.objects.filter(
            membership=self.fx.founder_member, circle__isnull=True, role_definition__code="COORDINATOR",
            state="ACTIVE").exists(), "The first Organisation Coordinator must still hold the office.")
        self.assertFalse(models.LivingOrganismEvent.objects.filter(
            living_organism=self.lo, action="WITHOUT_COORDINATOR").exists(),
            "One Coordinator of two leaving must not record the organisation as without a Coordinator.")
        self.assertFalse(models.ContextualRoleAssignment.objects.filter(membership=self.membership)
                         .exclude(state="ENDED").exists(), "Every office of the person who left must be ended.")
        home = signed_in(self.fx.actor).get(reverse("organisation_home", args=[self.org]))
        self.assertContains(home, f"{self.leaver.display_name} left ",
                            msg_prefix="The remaining Coordinator must be told who left.")
        return home

    def test_the_circle_they_formed_was_closed_before_they_left(self):
        """Where the Circle they formed is already closed, the leaving page does not name it, the departure writes nothing to it, and no office of it is called vacant."""
        circle_commands.leave(credential=self.leaver.credential, organism_uuid=self.org,
                              circle_uuid=self.circle.circle_uuid, participation_uuid=self.place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        self.assertEqual(self.circle_state(), "CLOSED",
                         "This scenario rests on a Circle closing when its only place leaves it.")
        events = models.CircleStateEvent.objects.filter(circle=self.circle)
        endings = models.CircleParticipationEnd.objects.filter(participation=self.place)
        before = (events.count(), list(endings.values_list("pk", flat=True)))
        client = signed_in(self.leaver)
        shown = client.get(self.url)
        assert_private(self, shown)
        self.assertContains(shown, "Organisation Coordinator", msg_prefix="Their remaining office must be listed.")
        self.assertNotContains(shown, "Garden", msg_prefix="A closed Circle holds no place or office to give up.")
        self.assertNotContains(shown, "only Organisation Coordinator",
                               msg_prefix="Another Organisation Coordinator remains.")
        end = self.confirm(client, shown)
        self.assertEqual((events.count(), list(endings.values_list("pk", flat=True))), before,
                         "Leaving the organisation must write nothing more to a Circle that is already closed.")
        self.assertFalse(endings.filter(composed_from_event_uuid=end.event_uuid).exists(),
                         "The place ended when they left the Circle, not at this departure.")
        self.assertEqual(self.circle_state(), "CLOSED")
        home = self.the_others_keep_their_organisation()
        self.assertNotContains(home, "Vacant:", msg_prefix="A closed Circle's office is not a vacancy.")

    def test_the_circle_they_formed_is_still_active_when_they_leave(self):
        """Where the Circle they formed is active with another member placed, the leaving page names their place and office, the departure ends both, and the Circle stays open for the other member."""
        from tests import committee_support

        other = self.fx._member().identity
        committee_support.join({"credential": self.leaver.credential, "organism_uuid": self.org}, self.circle, other)
        kept = models.CircleParticipation.objects.get(circle=self.circle, membership__identity=other)
        self.assertEqual(self.circle_state(), "ACTIVE", "This scenario rests on the Circle being active.")
        client = signed_in(self.leaver)
        shown = client.get(self.url)
        assert_private(self, shown)
        for words in ("Organisation Coordinator", "Circle Coordinator (Garden)", "Circle: Garden."):
            self.assertContains(shown, words, msg_prefix="The page must name what they give up by leaving.")
        self.assertNotContains(shown, "only Organisation Coordinator",
                               msg_prefix="Another Organisation Coordinator remains.")
        end = self.confirm(client, shown)
        ending = models.CircleParticipationEnd.objects.get(participation=self.place)
        self.assertEqual(ending.composed_from_event_uuid, end.event_uuid,
                         "Their Circle place must be ended by this departure and no other act.")
        self.assertNotEqual(self.circle_state(), "CLOSED", "The Circle must stay open for its other member.")
        self.assertFalse(models.CircleParticipationEnd.objects.filter(participation=kept).exists(),
                         "The other member's place in the Circle must be untouched.")
        home = self.the_others_keep_their_organisation()
        self.assertContains(home, "Vacant: Circle Coordinator (Garden).",
                            msg_prefix="The remaining Coordinator must be told which Circle office is vacant.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class LeavingRefusalTests(TransactionTestCase):
    def test_root_cannot_leave(self):
        """A real root member gets the same plain refusal on read and submit, without a command."""
        from core import organisation_leave as page
        from src.intevia.services import root_genesis
        from tests import root_genesis_support

        lo = root_genesis.execute(root_genesis_support.command())
        client = signed_in(lo.founder_identity)
        url = reverse("organisation_leave", args=[lo.organism_id])
        before = models.OrganismMembershipTransition.objects.count()
        with patch.object(page, "_submit") as submit, patch.object(
                page.log, "warning", wraps=page.log.warning) as report:
            for response in (client.get(url), client.post(url, {"word": "LEAVE"})):
                self.assertContains(response, "You cannot leave INTEVIA&#x27;s own organisation from this page. "
                                    "Nothing has changed.", status_code=409)
                self.assertContains(response, 'role="alert"', status_code=409)
                self.assertNotContains(response, 'name="word"', status_code=409)
            submit.assert_not_called()
            self.assertIn("cannot use ordinary self-departure", str(report.call_args))
        self.assertEqual(models.OrganismMembershipTransition.objects.count(), before)


class LeavingRecordUncheckedTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.fx = office.SROfficeActionTests()
        self.fx._start_organism()
        self.client = signed_in(self.fx._member().identity)
        self.url = reverse("organisation_leave", args=[self.fx.organism.organism_id])

    def test_unreadable_roster_is_said_plainly_on_opening_and_on_refusal(self):
        """A missing essential roster is named as a record that could not be checked, never as a change."""
        shown = self.client.get(self.url)
        data = {"word": "LEAVE", "command": shown.context["command"]}
        cause = "The effective essential roster could not be established. Check its governed record."
        now = database_now()
        roster = leaving.coverage.roster_at("default", self.fx.organism, now, now)
        self.assertIsNotNone(roster, "The fixture needs a readable roster for the form to open.")
        with patch.object(leaving.coverage, "roster_at", return_value=None):
            opened = self.client.get(self.url)
        # The press reads a good roster, the service refuses, and the read after the refusal finds none.
        with patch.object(leaving.coverage, "roster_at", side_effect=[roster, None]), \
                patch.object(leaving, "_submit", side_effect=lambda *_: organism_departure.refuse(cause)) as press:
            refused = self.client.post(self.url, data)
            press.assert_called_once()
        for answer in (opened, refused):
            self.assertContains(answer, "record of its essential offices could not be checked",
                                status_code=409)
            self.assertContains(answer, "Please tell an Organisation Coordinator", status_code=409)
            self.assertNotContains(answer, "changed while this page was open", status_code=409)
            self.assertNotContains(answer, 'name="word"', status_code=409)
        self.assertFalse(models.OrganismMembershipTransition.objects.filter(resulting_state="ENDED").exists())

    def test_a_page_that_cannot_be_opened_does_not_speak_of_recording(self):
        """A failed opening says the page could not be opened; only a failed press speaks of recording."""
        shown = self.client.get(self.url)
        with patch.object(leaving, "_read", side_effect=DatabaseError("read failed")):
            opened = self.client.get(self.url)
            pressed = self.client.post(self.url, {"word": "LEAVE", "command": shown.context["command"]})
        self.assertContains(opened, "We could not open this page. Nothing has changed.", status_code=503)
        self.assertNotContains(opened, "could not record your leaving", status_code=503)
        self.assertContains(pressed, "We could not record your leaving.", status_code=503)


class LeavingWarningTests(SimpleTestCase):
    COORDINATOR = ("LIVING_ORGANISM", "COORDINATOR")
    TREASURER = ("LIVING_ORGANISM", "TREASURER")
    OFFICES = [(*COORDINATOR, "Organisation Coordinator"), (*TREASURER, "Treasurer")]

    def warning(self, vacancy, deficits):
        from types import SimpleNamespace

        current = SimpleNamespace(coordinators={7}, deficits=())
        remaining = SimpleNamespace(coordinator_vacancy=vacancy, deficits=deficits)
        return leaving._warnings("Oak", False, 7, current, remaining, self.OFFICES)

    def test_coordinator_sentence_rests_on_the_vacancy_alone(self):
        """With another holder still in the office, no sentence says Organisation Coordinator will be vacant."""
        self.assertEqual(self.warning(False, (self.COORDINATOR,)), "")
        self.assertNotIn("Organisation Coordinator", self.warning(False, (self.COORDINATOR, self.TREASURER)))

    def test_only_coordinator_is_also_told_of_a_second_essential_office(self):
        """The only Coordinator who alone holds another essential office is told of both vacancies, once each."""
        told = self.warning(True, (self.COORDINATOR, self.TREASURER))
        self.assertIn("only Organisation Coordinator", told)
        self.assertIn("There will be too few people to cover the office of Treasurer until someone is appointed. "
                      "That will be recorded.", told)
        self.assertNotIn("the office of Organisation Coordinator", told)
        self.assertNotIn("will be vacant", told)


class LeavingRefusalSentenceTests(SimpleTestCase):
    def test_service_source_keeps_the_fourteen_matched_openings(self):
        """Each of the fourteen refusal openings the leaving page matches still occurs in the service's source."""
        openings = leaving._CHANGES + (leaving._STATE_CAUSE, leaving._CLOSED_CAUSE,
                                       leaving._NOT_THE_MEMBER_CAUSE, leaving._COURSES_CAUSE)
        self.assertEqual(len(set(openings)), 14, "The page should match exactly fourteen service openings.")
        source = "".join(Path(module.__file__).read_text(encoding="utf-8")
                         for module in (organism_departure, organism_membership_service))
        self.assertEqual([opening for opening in openings if opening not in source], [],
                         "The leaving service no longer says these openings; the page would show its generic card.")
