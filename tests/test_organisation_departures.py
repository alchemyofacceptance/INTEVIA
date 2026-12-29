"""A member's fresh decision and the two audiences left behind."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, organisation_leave as page, organisation_pages as home
from src.intevia.services import circle_commands, education_personal_dates, organism_departure
from src.intevia.services.clock import database_now
from tests import test_sr_office_actions as office
from tests.test_uc1_office_page import assert_private, signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class DepartureNoticeTests(TransactionTestCase):
    def test_roster_and_audiences(self):
        """A new vacancy needs fresh consent. Only Coordinators see names for 14 days, all see recovery.

        A failed notice read leaves the organisation's home page standing, without the notice.
        """
        fx = office.SROfficeActionTests()
        fx._start_organism()
        lo = fx.organism
        founder = signed_in(fx.actor)
        _, role = fx._define()
        member, seat = fx._appoint(role)
        holder = signed_in(member.identity)
        ordinary = signed_in(fx._member().identity)
        url = reverse("organisation_leave", args=[lo.organism_id])
        organisation = reverse("organisation_home", args=[lo.organism_id])
        original = holder.get(url)
        self.assertNotContains(original, "too few people to cover")
        models.EssentialCoverageRequirement.objects.create(
            living_organism=lo, roster_version=1, responsibility_domain_code="NEW_REQUIRED_OFFICE",
            qualifying_role_code=role.code, scope=role.scope, minimum_active_occupants=1,
            effective_from=database_now())
        data = {"word": "LEAVE", "command": original.context["command"]}
        with patch.object(page, "_submit") as submit:
            self.assertEqual(holder.post(url, {**data, "membership": str(fx.founder_member.pk)}).status_code, 404)
            fresh = holder.post(url, data)
            self.assertContains(fresh, "Read the page again, then confirm.", status_code=409)
            self.assertContains(fresh, "too few people to cover", status_code=409)
            submit.assert_not_called()
        data["command"] = fresh.context["command"]
        with patch.object(education_personal_dates, "_withdraw_departing_places",
                          side_effect=education_personal_dates.CourseRefused("Place check failed.")):
            failed = holder.post(url, data)
            self.assertContains(failed, "We could not check your Course places. Nothing has changed.", status_code=503)
        seat.refresh_from_db()
        self.assertEqual(seat.state, "ACTIVE")
        for cause, expected in (
            ("Office coverage changed after receipt.", "Read the page again, then confirm."),
            ("The organisation's dissolution boundary has passed. Check its closing record.", "is closing or closed"),
            ("A future departure cannot yet be executed.", "We could not record your leaving."),
        ):
            with patch.object(page, "_submit", side_effect=lambda *_: organism_departure.refuse(cause)), \
                    patch.object(page.log, "warning", wraps=page.log.warning) as report:
                refused = holder.post(url, data)
                self.assertContains(refused, expected, status_code=409)
                self.assertContains(refused, 'role="alert"', status_code=409)
                self.assertIn(cause, str(report.call_args))
        endings = models.OrganismMembershipTransition.objects.filter(membership=member, resulting_state="ENDED")
        self.assertFalse(endings.exists())
        data["command"] = holder.get(url).context["command"]
        self.assertRedirects(holder.post(url, data), reverse("shell"), fetch_redirect_response=False)
        event = endings.get()
        reader = founder.get(organisation)
        assert_private(self, reader)
        self.assertContains(reader, f"{member.identity.display_name} left ")
        self.assertContains(reader, f"Vacant: {page.office_name(role.code)}.")
        self.assertNotContains(ordinary.get(organisation), f"{member.identity.display_name} left ")
        def failing_statement(*args):
            # A real refused statement, so PostgreSQL itself aborts whatever transaction encloses it.
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1/0")

        with patch.object(home, "_departure_notices", side_effect=failing_statement), \
                patch.object(home.log, "error", wraps=home.log.error) as report, transaction.atomic():
            unharmed = founder.get(organisation)
            # The enclosing transaction can still read after the failed notice statement.
            self.assertTrue(models.LivingOrganism.objects.filter(pk=lo.pk).exists())
            self.assertContains(unharmed, "Organisation laws")
            self.assertNotContains(unharmed, f"{member.identity.display_name} left ")
            self.assertIn("Home notices unavailable.", str(report.call_args))
        boundary = event.effective_at + timedelta(days=14)
        owner = reader.context["organisation"]
        self.assertTrue(home._departure_notices(fx.actor, owner, boundary - timedelta(microseconds=1))["departures"])
        self.assertEqual(home._departure_notices(fx.actor, owner, boundary)["departures"], [])
        last = founder.get(url)
        self.assertContains(last, "only Organisation Coordinator")
        self.assertRedirects(founder.post(url, {"word": "LEAVE", "command": last.context["command"]}),
                             reverse("shell"), fetch_redirect_response=False)
        vacancy = ordinary.get(organisation)
        self.assertContains(vacancy, "has no Organisation Coordinator")
        self.assertContains(vacancy, reverse("organisation_recovery", args=[lo.organism_id]))
        self.assertNotContains(vacancy, "Vacant:")
        self.assertNotContains(vacancy, f"{fx.actor.display_name} left ")


@override_settings(ALLOWED_HOSTS=["testserver"])
class CircleOfficeNoticeTests(TransactionTestCase):
    """A second Organisation Coordinator forms the Garden Circle, holds its office, and leaves the organisation."""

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
        self.home = reverse("organisation_home", args=[self.org])

    def leave(self):
        url = reverse("organisation_leave", args=[self.org])
        client = signed_in(self.leaver)
        shown = client.get(url)
        self.assertContains(shown, "Circle Coordinator (Garden)")
        self.assertRedirects(client.post(url, {"word": "LEAVE", "command": shown.context["command"]}),
                             reverse("shell"), fetch_redirect_response=False)

    def state(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.circle_effective_state(%s,public.intevia_clock_statement(),"
                           "public.intevia_clock_statement())", [self.circle.pk])
            return cursor.fetchone()[0]

    def second_place(self):
        from tests import committee_support

        other = self.fx._member().identity
        committee_support.join({"credential": self.leaver.credential, "organism_uuid": self.org}, self.circle, other)
        return other

    def test_a_closed_circles_office_is_not_listed_as_vacant(self):
        """The Circle's only place leaves; once the Circle is closed its office is not called vacant on the home page."""
        self.leave()
        self.assertEqual(self.state(), "CLOSED", "This scenario rests on a Circle closing when its only place ends.")
        notice = signed_in(self.fx.actor).get(self.home)
        self.assertContains(notice, f"{self.leaver.display_name} left ")
        self.assertNotContains(notice, "Circle Coordinator")
        self.assertNotContains(notice, "Vacant:")

    def test_an_open_circles_vacant_office_names_its_circle(self):
        """With another member still placed, the Circle is not closed and its vacant office is listed with the Circle's name."""
        self.second_place()
        self.leave()
        self.assertNotEqual(self.state(), "CLOSED")
        notice = signed_in(self.fx.actor).get(self.home)
        self.assertContains(notice, f"{self.leaver.display_name} left ")
        self.assertContains(notice, "Vacant: Circle Coordinator (Garden).")

    def test_a_refilled_circle_office_leaves_the_notice(self):
        """Once the Circle has a Circle Coordinator again, the departure stays in the notice and the vacancy does not."""
        from types import SimpleNamespace

        from tests.test_education_curriculum import co_coordinator

        other = self.second_place()
        self.leave()
        co_coordinator(SimpleNamespace(credential=self.fx.actor.credential, organisation=self.org,
                                       circle=self.circle.circle_uuid),
                       SimpleNamespace(identity=other.identity_id, credential=other.credential))
        notice = signed_in(self.fx.actor).get(self.home)
        self.assertContains(notice, f"{self.leaver.display_name} left ")
        self.assertNotContains(notice, "Vacant:")
