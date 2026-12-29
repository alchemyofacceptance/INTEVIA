"""Direction 246, box 2: a Finance, Operations or Applications Circle finds its Coordinator again."""
from datetime import timedelta
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import circle_recovery as page
from core import models
from intevia.test_postgresql_backend import clock
from src.intevia.services import circle_commands as circles
from tests import ilc_entry_support, test_special_circle_join as special, test_special_circle_opening as birth
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class CircleWithATaskTests(TransactionTestCase):
    """The founder opens the Circle, two members join it, a second Organisation Coordinator does not, and the founder leaves."""

    def open(self, kind="FINANCE", members=2, leave=True):
        self.lo, self.founder = ordinary_birth(offering_choice="FREE")
        self.org = self.lo.organism_id
        self.officer = add_member(self.lo)
        ilc_entry_support.appoint_coordinator(self.lo, self.founder, self.officer)
        self.circle = circles.form(**birth.opening(self.lo, self.founder, kind))
        self.members = [add_member(self.lo) for _ in range(members)]
        for person in self.members:
            asked = special.application(self.lo, self.circle, person)
            circles.request_place(**asked)
            special.answer(asked, self.founder, "ACCEPT")
        self.url = reverse("circle_coordinator", args=[self.org, self.circle.circle_uuid])
        self.shown = reverse("circle_page", args=[self.org, self.circle.circle_uuid])
        if leave:
            self.leave(self.founder)
        self.parent = signed_in(self.officer)
        self.seated = [signed_in(person) for person in self.members]

    def leave(self, person):
        client, url = signed_in(person), reverse("organisation_leave", args=[self.org])
        client.post(url, {"word": "LEAVE", "command": client.get(url).context["command"]})
        self.assertEqual(models.OrganismMembership.objects.get(living_organism=self.lo, identity=person).state, "ENDED")

    def holders(self):
        """The engine's own reading, by which every other rule knows this office."""
        with connection.cursor() as cursor:
            at = page.database_now()
            cursor.execute("SELECT person FROM public.circle_holders(%s,%s,%s) ORDER BY person", [self.circle.pk, at, at])
            return [person for person, in cursor.fetchall()]

    def press(self, client, command, **data):
        return client.post(self.url, {"command": command, **data})

    def ask(self, client=None):
        client = client or self.parent
        form = client.get(self.url)
        return self.press(client, form.context["ask"], member=form.context["candidates"][0][0])

    def answer(self, number=0, name="consent"):
        return self.press(self.seated[number], self.seated[number].get(self.url).context["asked"][0][name])

    def test_an_organisation_coordinator_joins_and_takes_the_office(self):
        """TAR-1: direction 246. In each of the three kinds the pages lead to the office, one press joins and takes it, and the new holder may answer a request to join."""
        for kind in ("FINANCE", "OPERATIONS", "APPLICATION"):
            with self.subTest(kind=kind):
                self.open(kind)
                self.assertEqual(self.holders(), [])
                home = self.parent.get(reverse("organisation_home", args=[self.org]))
                self.assertContains(home, f'href="{self.shown}"')
                self.assertContains(self.parent.get(self.shown), "Fill this office")
                self.assertContains(self.parent.get(reverse("shell")), "has no Circle Coordinator.")
                read = self.parent.get(self.url)
                self.assertNotContains(read, "becomes dormant")
                self.assertNotContains(read, "can also volunteer")
                for _ in range(2):
                    self.assertRedirects(self.press(self.parent, read.context["take"]), self.shown,
                                         fetch_redirect_response=False)
                self.assertEqual(self.holders(), [self.officer.pk])
                self.assertNotContains(self.parent.get(self.shown), "has no Circle Coordinator")
                person = add_member(self.lo)
                asked = special.application(self.lo, self.circle, person)
                circles.request_place(**asked)
                special.answer(asked, self.officer, "ACCEPT")
                self.assertTrue(models.CircleParticipation.objects.filter(
                    circle=self.circle, membership__identity=person).exists(), "The office works in full.")

    def test_a_member_who_accepts_is_appointed(self):
        """TAR-1: direction 246. The Organisation Coordinator asks a member, who accepts, and the appointment is completed."""
        self.open()
        self.assertContains(self.parent.get(self.url), "within seven days")
        self.assertRedirects(self.ask(), self.shown, fetch_redirect_response=False)
        self.assertContains(self.seated[0].get(reverse("shell")), "asked you to be a Circle Coordinator of")
        self.assertRedirects(self.answer(), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [])
        done = self.parent.get(self.url).context["accepted"][0]["complete"]
        self.assertRedirects(self.press(self.parent, done), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.members[0].pk])
        self.assertFalse(self.parent.get(self.url).context["can"], "The office is held again: its holder appoints.")

    def test_nobody_else_can_fill_it(self):
        """TAR-1: direction 246. A member cannot volunteer, and somebody outside cannot. The engine refuses them too."""
        self.open()
        outside = add_member(self.lo)
        for person, client in ((self.members[0], self.seated[0]), (outside, signed_in(outside))):
            self.assertFalse(client.get(self.url).context["can"])
            self.assertIsNone(client.get(self.url).context.get("take"))
            with self.assertRaises(circles.CircleAccessRefused):
                circles.recover_circle(credential=person.credential, organism_uuid=self.org,
                                       circle_uuid=self.circle.circle_uuid, request_uuid=uuid4())
        self.assertEqual(self.holders(), [])

    def test_a_held_office_is_not_taken(self):
        """TAR-1: direction 246. While a Circle Coordinator sits, an Organisation Coordinator can neither take the office nor name anybody."""
        self.open(leave=False)
        self.assertFalse(self.parent.get(self.url).context["can"])
        place = models.CircleParticipation.objects.get(circle=self.circle, membership__identity=self.members[0])
        with self.assertRaises(circles.CircleAccessRefused):
            circles.recover_circle(credential=self.officer.credential, organism_uuid=self.org,
                                   circle_uuid=self.circle.circle_uuid, request_uuid=uuid4())
        with self.assertRaises(circles.CircleAccessRefused):
            page._roles().nominate_circle_coordinator(
                credential=self.officer.credential, organism_uuid=self.org, circle_uuid=self.circle.circle_uuid,
                participation_uuid=place.participation_uuid, assignment_uuid=uuid4(), request_uuid=uuid4())
        self.assertFalse(models.CircleParticipation.objects.filter(
            circle=self.circle, membership__identity=self.officer).exists(), "A refusal leaves no place behind.")

    def test_a_place_without_the_office_is_refused(self):
        """TAR-1: direction 246. The database refuses a place that was made for taking the office when the office is not taken."""
        self.open()
        with patch.object(circles, "_take_circle_office", return_value=None), self.assertRaises(IntegrityError) as error:
            circles.recover_circle(credential=self.officer.credential, organism_uuid=self.org,
                                   circle_uuid=self.circle.circle_uuid, request_uuid=uuid4())
        self.assertIn("CIRCLE_RESEAT_INCOMPLETE", str(error.exception))

    def test_a_circle_that_nobody_is_left_in(self):
        """TAR-1: direction 246. A General Circle closes with its last member. This one stays, and an Organisation Coordinator can still take it up."""
        self.open(members=0)
        self.circle.refresh_from_db()
        self.assertEqual(self.circle.state, "ACTIVE")
        read = self.parent.get(self.url)
        self.assertContains(read, "There is nobody else in this Circle to ask.")
        self.assertRedirects(self.press(self.parent, read.context["take"]), self.shown, fetch_redirect_response=False)
        self.assertEqual(self.holders(), [self.officer.pk])

    def test_a_request_nobody_answered_for_seven_days_stops_waiting(self):
        """TAR-1: direction 246. These Circles keep their own seven days. Afterwards the member can be asked again."""
        self.open()
        self.ask()
        clock.advance_to(page.database_now() + timedelta(days=7, seconds=1))
        self.parent, self.seated = signed_in(self.officer), [signed_in(person) for person in self.members]
        self.assertNotContains(self.seated[0].get(reverse("shell")), "asked you to be")
        self.assertFalse(self.seated[0].get(self.url).context["asked"])
        self.ask()
        self.answer()
        self.press(self.parent, self.parent.get(self.url).context["accepted"][0]["complete"])
        self.assertEqual(self.holders(), [self.members[0].pk])

    def test_only_the_person_who_asked_completes(self):
        """TAR-1: direction 246. Another Organisation Coordinator is told so. They can put the acceptance away and ask again."""
        self.open()
        other = add_member(self.lo)
        ilc_entry_support.appoint_coordinator(self.lo, self.officer, other)
        self.ask()
        self.answer()
        client = signed_in(other)
        read = client.get(self.url)
        self.assertContains(read, "who asked, can complete it.")
        self.assertNotContains(read, ">Complete the appointment</button>")
        self.assertRedirects(self.press(client, read.context["accepted"][0]["put_away"]), self.shown,
                             fetch_redirect_response=False)
        self.ask(client)
        self.answer()
        self.press(client, client.get(self.url).context["accepted"][0]["complete"])
        self.assertEqual(self.holders(), [self.members[0].pk])

    def test_beside_an_active_board_nobody_fills_it_alone(self):
        """TAR-1: direction 246. The Board's veto stands. The page says so, offers nothing, and the organisation's page leads nobody there."""
        self.open()
        conversion = import_module("core.migrations._clock_conversion")
        signature = "public.cq3_board(bigint,timestamptz,timestamptz)"
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [signature])
            original, = cursor.fetchone()
            conversion.swap(cursor, signature, original, " SELECT 1::bigint ")
            read = self.parent.get(self.url)
            self.assertContains(read, "This organisation has a Board.")
            self.assertIsNone(read.context.get("take"))
            self.assertIsNone(read.context.get("ask"))
            self.assertIsNone(self.parent.get(self.shown).context["circle_office"]["label"])
            home = self.parent.get(reverse("organisation_home", args=[self.org]))
            self.assertContains(home, "Vacant: Circle Coordinator (")
            self.assertNotContains(home, f'class="button secondary" href="{self.shown}"')
            with self.assertRaises(circles.CircleAccessRefused):
                circles.recover_circle(credential=self.officer.credential, organism_uuid=self.org,
                                       circle_uuid=self.circle.circle_uuid, request_uuid=uuid4())
            transaction.set_rollback(True)

    test_beside_an_active_board_nobody_fills_it_alone.ISOLATION_FULL_CAPTURE = True
