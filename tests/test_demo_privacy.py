from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.db import connection, transaction, IntegrityError
from core import demonstration, support, removal, waiting_email_sending as mail
from src.intevia.services.organism_membership_service import OrganismMembershipReader
from tests import test_removal_press as removal_fixture
from dataclasses import replace
from tests import test_law_acts as law


class PrivacyTests(TransactionTestCase):
    def test_visibility(self):
        service = law.formation.OrganismFormationService
        native = service.found_living_organism
        with patch.object(service, "found_living_organism", lambda svc, cmd: native(svc, replace(cmd, demonstration=True))):
            org, person = law.ordinary_birth(offering_choice="FREE", board_seats=4)
        from tests.test_library_document_publication import _args
        from tests.test_library_document_reads import _publish
        saved = _publish(_args(org, person))
        document = law.models.LibraryDocument.objects.get(document_key=saved.document_key)
        self.assertIsNotNone(document)
        for table in ("core_librarypublicrequest", "core_librarypublicrelease"):
            with self.assertRaises(IntegrityError) as refused, transaction.atomic(), connection.cursor() as cur:
                cur.execute(f"INSERT INTO {table}(document_id) VALUES (%s)", [document.pk])
            self.assertIn("private demonstration", str(refused.exception))
        print("Public request and release both refused for the private Library document.")

        own = OrganismMembershipReader().own_organisation_ids
        self.assertIn(org.organism_id, own(person))
        self.assertEqual(support.organisations(person), [])
        self.assertEqual(removal.memberships(person), [])
        with self.assertRaises(IntegrityError) as failed, transaction.atomic(), connection.cursor() as cur:
            cur.execute("INSERT INTO core_supportrequest(living_organism_id) VALUES (%s)", [org.pk])
        self.assertIn("private demonstration", str(failed.exception))
        ballots = [{"ballot": uuid4(), "organism_uuid": key} for key in (org.organism_id, uuid4())]
        with patch.object(mail.home_discussions, "cards", return_value={"waiting": [{"items": ballots}]}):
            votes, work = mail.what_waits(person)
        self.assertEqual(votes, {mail._mark("vote", ballots[1]["ballot"])})
        with connection.cursor() as cur:
            cur.execute("UPDATE core_identity SET access_state='deactivated' WHERE id=%s", [person.pk])
        self.assertIsNotNone(demonstration.room(org.pk)[1])
        self.assertNotIn(org.organism_id, own(person))


class RemovalTests(TransactionTestCase):
    ready = removal_fixture.RemovalPressTests.ready
    granted = removal_fixture.RemovalPressTests.granted

    def test_removal_closes_room(self):
        service = law.formation.OrganismFormationService
        native = service.found_living_organism
        with patch.object(service, "found_living_organism", lambda svc, cmd: native(svc, replace(cmd, demonstration=True))):
            org, self.asker = law.ordinary_birth(offering_choice="FREE", board_seats=4)
        self.privacy = law.support.register_test_learner(username="privacy-" + uuid4().hex)
        user = self.asker.credential
        user.set_password(removal_fixture.PASSWORD)
        user.save(update_fields=["password"])
        with patch.object(support, "is_privacy_coordinator", lambda identity: identity.pk == self.privacy.pk), patch.object(
                support, "tell_team", return_value=None):
            self.request = support.ask_removal(self.asker, key=uuid4())
            checks = self.granted()
            self.assertEqual(demonstration.room(org.pk), (self.asker.pk, None))
            removal_fixture.removal_press.carry_out(self.privacy, self.request, **checks)
            self.assertIsNotNone(demonstration.room(org.pk)[1])
            self.assertEqual(removal.state(self.request), removal.CARRIED_OUT)


@override_settings(ALLOWED_HOSTS=["testserver"])
class DemoBoundaryTests(TransactionTestCase):
    def room(self):
        service = law.formation.OrganismFormationService
        native = service.found_living_organism
        with patch.object(service, "found_living_organism", lambda svc, cmd: native(svc, replace(cmd, demonstration=True))):
            return law.ordinary_birth(offering_choice="FREE", board_seats=4)

    def test_private_circle_does_not_offer_guests(self):
        from datetime import timedelta
        from django.urls import reverse
        from tests import test_circle_events as events

        owner, founder = self.room()
        group = events.commands.form(credential=founder.credential, organism_uuid=owner.organism_id,
                                     circle_uuid=uuid4(), kind="GENERIC", name="Wetland Volunteers",
                                     short_label="Wetland", purpose="Care for the meadow.", request_uuid=uuid4())
        args = [owner.organism_id, group.circle_uuid]
        lead = events.signed_in(founder)
        plan = reverse("circle_event_plan", args=args)
        key = lead.get(plan).context["form"]["key"].value()
        made = lead.post(plan, dict(title="Wetland survey", words="Plan the survey.", key=key,
                                   day=str((events.database_now() + timedelta(days=14)).date()),
                                   time="19:00", zone="Europe/London", minutes=60, where="online",
                                   call_link="https://example.org/meeting"))
        self.assertEqual(made.status_code, 302)
        item = law.models.CircleEvent.objects.get(circle=group)
        address = reverse("guest_manage", args=[*args, item.event_uuid])
        self.assertNotContains(lead.get(made.url), address)
        self.assertEqual(lead.get(address).status_code, 404)
        self.assertEqual(lead.post(address, {"action": "preview", "name": "Guest"}).status_code, 404)
        self.assertFalse(item.guests.exists())

    def test_free_allowance_counts_the_rooms_own_board(self):
        from src.intevia.services.organism_entitlement_service import check_allowance
        owner, founder = self.room()
        at = law.support.database_now()
        circles = check_allowance(owner.organism_id, "circles", 9, at)
        self.assertEqual((circles.measured_usage, circles.limit, circles.status), (1, 9, "exceeds"))

    def test_membership_offers_close_instead_of_unavailable_leave(self):
        from django.urls import reverse
        from tests.test_uc1_office_page import signed_in
        owner, founder = self.room()
        client = signed_in(founder)
        args = [owner.organism_id]
        leave = reverse("organisation_leave", args=args)
        close = reverse("demo-close", args=args)
        self.assertEqual(client.get(leave).status_code, 404)
        self.assertEqual(client.get(close).status_code, 200)
        for url in (reverse("my_membership", args=args), reverse("f0-you") + "?tab=organisation"):
            response = client.get(url)
            self.assertNotContains(response, leave)
            self.assertContains(response, close)
