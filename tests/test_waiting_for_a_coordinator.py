"""Direction 239: what waits for a Circle's Coordinator is on their Home, and is answered or claimed (capture YY)."""
from dataclasses import replace
from datetime import time, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import coordinator_waiting as waiting, education_classes, models
from src.intevia.services import circle_commands, education_scheduling as scheduling
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority
from src.intevia.services.organism_office_consent_service import OfficeAppointmentConsentService, RecordOfficeConsentCommand
from src.intevia.services.organism_role_service import OrganismRoleService
from tests import s015_0021_support as support
from tests import test_circle_join_screen as joining, test_education_curriculum as curriculum
from tests import test_education_scheduling as base, test_election_mandates as mandates
from tests import test_education_teaching_pages as teaching, test_sr_office_guards as offices
from tests import test_law_acts as law
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


def second_coordinator(lo, holder, circle, member):
    """Make a person who already has a place in the Circle its second Circle Coordinator, by main's own three acts."""
    place = models.CircleParticipation.objects.get(circle=circle, membership__identity=member)
    authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
    roles = OrganismRoleService(authority=authority, clock=support.database_now)
    assignment, nomination = uuid4(), uuid4()
    args = {"credential": holder.credential, "organism_uuid": lo.organism_id, "circle_uuid": circle.circle_uuid}
    roles.nominate_circle_coordinator(**args, participation_uuid=place.participation_uuid,
                                      assignment_uuid=assignment, request_uuid=nomination)
    at = support.database_now()
    OfficeAppointmentConsentService(authority=authority, clock=support.database_now).record_office_consent(
        RecordOfficeConsentCommand(credential=member.credential, request_reference="claim:" + uuid4().hex,
                                   idempotency_key=uuid4().hex, occurred_at=at, effective_at=at,
                                   assignment_uuid=assignment, proposal_event_uuid=nomination, action="CONSENT"))
    roles.appoint_circle_coordinator(**args, assignment_uuid=assignment, request_uuid=uuid4())


@override_settings(ALLOWED_HOSTS=["testserver"])
class RequestsToJoinTests(TransactionTestCase):
    def setUp(self):
        self.fx = joining.JoinScreenTests()
        self.fx.open_circle()
        self.home = reverse("shell")
        self.claim_url = reverse("waiting_claim", args=[self.fx.lo.organism_id, self.fx.circle.circle_uuid])

    def second(self):
        fx, person = self.fx, add_member(self.fx.lo)
        scope = dict(organism_uuid=fx.lo.organism_id, circle_uuid=fx.circle.circle_uuid)
        asked = circle_commands.request_place(
            credential=person.credential, **scope, join_message=joining.REASON, request_uuid=uuid4(), consent="second",
            membership_uuid=models.OrganismMembership.objects.get(identity=person, living_organism=fx.lo).membership_uuid)
        circle_commands.admit(credential=fx.holder.credential, **scope, request_uuid=asked.request_uuid)
        second_coordinator(fx.lo, fx.holder, fx.circle, person)
        return person, signed_in(person)

    def press(self, client, subject, action="claim", kind="JOIN"):
        return client.post(self.claim_url, {"kind": kind, "subject": str(subject), "do": action}, follow=True)

    def test_home_shows_a_request_to_join_until_it_is_answered(self):
        """TAR-1: direction 239. A request to join a Circle is on its Coordinator's Home, leads to the Circle's page, and leaves Home when it is answered."""
        fx = self.fx
        self.assertNotContains(fx.coordinator.get(self.home), "Requests to join a Circle")
        fx.ask()
        home = fx.coordinator.get(self.home)
        self.assertContains(home, 'aria-label="Requests to join a Circle, 1"')
        self.assertContains(home, fx.person.display_name)
        self.assertContains(home, f'href="{fx.url}#join-requests"')
        self.assertNotContains(home, "A second line.", msg_prefix="The person's reason stays on the Circle's page.")
        self.assertNotContains(fx.member.get(self.home), "Requests to join a Circle")
        fx.post(fx.coordinator, fx.token(fx.coordinator, "Decline"))
        self.assertNotContains(fx.coordinator.get(self.home), "Requests to join a Circle")

    def test_a_claim_takes_the_request_off_the_other_coordinators_home(self):
        """TAR-1: direction 239. With two Coordinators either can claim a request. It then waits for that one alone, the other reads who claimed it and can still answer, and it can be given back."""
        fx = self.fx
        fx.ask()
        request = models.CircleJoinRequest.objects.get(circle=fx.circle, membership__identity=fx.person)
        self.assertNotContains(fx.coordinator.get(fx.url), ">Claim</button>", msg_prefix="One Coordinator needs no claim.")
        person, other = self.second()
        self.assertContains(self.press(fx.coordinator, request.request_uuid), "Claimed by you")
        self.assertContains(fx.coordinator.get(self.home), "Claimed by you")
        self.assertNotContains(other.get(self.home), "Requests to join a Circle")
        page = other.get(fx.url)
        self.assertContains(page, f"Claimed by {fx.holder.display_name}")
        self.assertContains(page, ">Accept</button>")
        self.assertContains(self.press(other, request.request_uuid), "has already claimed this.")
        self.assertEqual(models.CoordinatorClaim.objects.get().holder, fx.holder)
        self.press(other, request.request_uuid, "give-back")
        self.assertIsNone(models.CoordinatorClaim.objects.get().released_at, "Only its holder gives a claim back.")
        self.press(fx.coordinator, request.request_uuid, "give-back")
        self.assertContains(other.get(self.home), 'aria-label="Requests to join a Circle, 1"')

    def test_a_claim_ends_with_the_holders_office(self):
        """TAR-1: direction 239. When the person who claimed leaves the Circle, the request waits for the other Coordinator again and can be claimed."""
        fx = self.fx
        fx.ask()
        request = models.CircleJoinRequest.objects.get(circle=fx.circle, membership__identity=fx.person)
        person, other = self.second()
        self.press(other, request.request_uuid)
        self.assertNotContains(fx.coordinator.get(self.home), "Requests to join a Circle")
        place = models.CircleParticipation.objects.get(circle=fx.circle, membership__identity=person)
        circle_commands.leave(credential=person.credential, organism_uuid=fx.lo.organism_id,
                              circle_uuid=fx.circle.circle_uuid, participation_uuid=place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        self.assertContains(fx.coordinator.get(self.home), 'aria-label="Requests to join a Circle, 1"')

    def test_only_a_coordinator_claims_and_only_what_waits(self):
        """TAR-1: direction 239. A person without the office, a made-up request and a bad form claim nothing."""
        fx = self.fx
        fx.ask()
        request = models.CircleJoinRequest.objects.get(circle=fx.circle, membership__identity=fx.person)
        with self.assertLogs(waiting.__name__, "WARNING"):
            self.press(fx.member, request.request_uuid)
            self.press(fx.coordinator, request.request_uuid, kind="OTHER")
        self.assertContains(self.press(fx.coordinator, uuid4()), "This is no longer waiting. Nothing was claimed.")
        self.assertFalse(models.CoordinatorClaim.objects.exists())

    def test_a_circle_that_cannot_be_read_says_so_and_home_stands(self):
        """TAR-1: direction 239. When a Circle cannot be read, Home still opens and says that something could not be checked."""
        with patch.object(waiting, "_circle_work", side_effect=DatabaseError), \
                self.assertLogs(waiting.__name__, "ERROR"):
            home = self.fx.coordinator.get(self.home)
        self.assertContains(home, waiting.FAILURE)


class OffersFixture(base.SchedulingFixture):
    url = teaching.TeachingPageTests.url

    def setUp(self):
        super().setUp()
        self.release = base.release_plan(self, self.plan, self.empty.reference, self.save.reference)
        self.client = signed_in(self.actor)
        self.where = dict(course=self.placement.course.course_id, circle=self.owner.circle_uuid,
                          group=self.placement.introduced_in.curriculum.curriculum_uuid,
                          release=self.release.reference)
        self.item = models.CourseRelease.objects.get(reference=self.release.reference).items.get().pk
        self.peer = base.lists.ReadingListTests.colleague(self)
        self.teacher = models.Identity.objects.get(identity_id=self.peer.identity)
        self.other = signed_in(self.teacher)
        self.home = reverse("shell")

    def offer(self):
        scheduling.offer_to_teach(scope=self.peer, course=self.where["course"], release=self.release.reference,
                                  request=uuid4(), csrf_checked=True)
        return models.CourseTeachingInterest.objects.get(actor=self.teacher, closed_at__isnull=True)

    def decline(self, offer):
        url = self.url("decline-offer", interest=offer.pk)
        page = self.client.get(url)
        return self.client.post(url, dict(do="save", ticket=page.context["ticket"])) if page.context.get("form") else page

    def ask_to_join(self):
        person = add_member(self.lo)
        circle_commands.request_place(
            credential=person.credential, organism_uuid=self.lo.organism_id, circle_uuid=self.owner.circle_uuid,
            membership_uuid=models.OrganismMembership.objects.get(identity=person, living_organism=self.lo).membership_uuid,
            request_uuid=uuid4(), consent="Join", join_message=joining.REASON)


@override_settings(ALLOWED_HOSTS=["testserver"])
class OffersToTeachTests(OffersFixture, TransactionTestCase):
    def test_home_shows_an_offer_to_teach_and_its_card_is_teal(self):
        """TAR-1: direction 239. An offer to teach is on the Coordinator's Home and leads to its own card, which is teal. Nobody else's Home shows it."""
        offer = self.offer()
        home = self.client.get(self.home)
        self.assertContains(home, 'aria-label="Offers to teach, 1"')
        self.assertContains(home, f"#offer-{offer.pk}")
        self.assertNotContains(self.other.get(self.home), "Offers to teach")
        page = self.client.get(self.url("teaching"))
        self.assertContains(page, f'<article class="notice" id="offer-{offer.pk}">')
        self.assertContains(page, "Not this time")
        self.assertNotContains(self.other.get(self.url("teaching")), "Not this time")

    def test_a_coordinators_own_offer_does_not_wait_for_them(self):
        """TAR-1: direction 239. A Coordinator who offers to teach is not asked on Home to answer it, and cannot decline it."""
        scheduling.offer_to_teach(scope=self.scope, course=self.where["course"], release=self.release.reference,
                                  request=uuid4(), csrf_checked=True)
        self.assertNotContains(self.client.get(self.home), "Offers to teach")
        self.assertNotContains(self.client.get(self.url("teaching")), "Not this time")

    def test_not_this_time_closes_the_offer_and_tells_the_person(self):
        """TAR-1: direction 239. "Not this time" closes the offer, takes it off the Coordinator's Home and tells the person on theirs, until they offer again."""
        offer = self.offer()
        self.assertEqual(self.decline(offer).status_code, 303)
        offer.refresh_from_db()
        self.assertEqual((offer.declined_by, offer.appointment), (self.actor, None))
        self.assertIsNotNone(offer.closed_at)
        self.assertNotContains(self.client.get(self.home), "Offers to teach")
        self.assertContains(self.other.get(self.home), "was not taken up this time.")
        self.assertContains(self.decline(offer), "This offer is no longer waiting")
        self.offer()
        self.assertNotContains(self.other.get(self.home), "was not taken up this time.")

    def test_only_a_coordinator_declines_and_an_offer_taken_back_tells_nobody(self):
        """TAR-1: direction 239. A member of the Circle cannot decline an offer, and one that its maker took back is not told as declined."""
        offer = self.offer()
        arguments = dict(course=self.where["course"], release=self.release.reference, reference=offer.pk, csrf_checked=True)
        with self.assertLogs(scheduling.__name__, "WARNING"), self.assertRaises(scheduling.CourseRefused):
            scheduling.decline_offer(scope=self.peer, **arguments)
        scheduling.retract_interest(scope=self.peer, **arguments)
        self.assertNotContains(self.other.get(self.home), "was not taken up this time.")

    def test_the_database_keeps_a_declined_offer_closed_and_unchosen(self):
        """TAR-1: direction 239. An open offer cannot carry the person who declined it."""
        offer = self.offer()
        with self.assertRaises(IntegrityError), transaction.atomic():
            models.CourseTeachingInterest.objects.filter(pk=offer.pk).update(declined_by=self.actor)

    def test_an_offer_can_be_claimed_where_there_are_two_coordinators(self):
        """TAR-1: direction 239. A claimed offer to teach waits for the Coordinator who claimed it and for no other."""
        third = models.Identity.objects.get(identity_id=base.lists.ReadingListTests.colleague(self).identity)
        second_coordinator(self.lo, self.actor, self.owner, third)
        offer, client = self.offer(), signed_in(third)
        self.assertContains(client.get(self.home), 'aria-label="Offers to teach, 1"')
        url = reverse("waiting_claim", args=[self.lo.organism_id, self.owner.circle_uuid])
        page = self.client.post(url, {"kind": "TEACH", "subject": str(offer.pk), "do": "claim"}, follow=True)
        self.assertContains(page, "Claimed by you")
        self.assertNotContains(client.get(self.home), "Offers to teach")
        self.assertContains(client.get(self.url("teaching")), f"Claimed by {self.actor.display_name}")

    def long_form(self, client, offer):
        """One Coordinator fills in the whole schedule from an offer and reaches the page that checks it."""
        url, day = self.url("schedule", educator=self.peer.identity, interest=offer.pk), base.dated(self.placement).starts_on
        fields = {"cohort": "Spring evening", "seat_cap": "7", "opens_on": day, "starts_on": day, "ends_on": day,
                  f"class_{self.item}_start_day": day, f"class_{self.item}_start_time": "10:15",
                  f"class_{self.item}_end_day": day, f"class_{self.item}_end_time": "11:00"}
        form = client.get(url)
        review = client.post(url, dict(do="save", ticket=form.context["ticket"], **fields))
        self.assertContains(review, "Check the class schedule")
        return url, fields, form.context["ticket"], review.context["ticket"]

    def test_not_this_time_while_the_other_coordinator_fills_in_the_form(self):
        """TAR-1: direction 256, finding 3. One Coordinator answers "Not this time" while another fills in the class. The other reads who answered and how, everything they typed is still on the page, and no class is made."""
        third = models.Identity.objects.get(identity_id=base.lists.ReadingListTests.colleague(self).identity)
        second_coordinator(self.lo, self.actor, self.owner, third)
        offer, client = self.offer(), signed_in(third)
        url, fields, before, after = self.long_form(client, offer)
        self.assertEqual(self.decline(offer).status_code, 303)
        for action, ticket in (("save", before), ("confirm", after)):
            with self.subTest(action=action):
                page = client.post(url, dict(do=action, ticket=ticket, **fields))
                self.assertContains(page, f"{self.actor.display_name} answered this offer “Not this time”")
                self.assertContains(page, "No class was made from this form.")
                for typed in ("Spring evening", "7", "10:15", str(fields["starts_on"])):
                    self.assertContains(page, f'value="{typed}"')
                self.assertNotContains(page, 'value="confirm"')
                self.assertNotContains(page, 'value="save"')
        self.assertFalse(models.ScheduledCourse.objects.exists())
        self.assertContains(client.get(url), "answered this offer “Not this time”")
        self.assertNotContains(self.other.get(url), "answered this offer", status_code=404)

    def test_an_offer_taken_back_or_used_says_so_on_the_form(self):
        """TAR-1: direction 256, finding 3. An offer that its maker took back, and one that has become a class, each say what happened when a Coordinator presses a form that was open."""
        offer = self.offer()
        url, fields, before, _ = self.long_form(self.client, offer)
        scheduling.retract_interest(scope=self.peer, course=self.where["course"], release=self.release.reference,
                                    reference=offer.pk, csrf_checked=True)
        self.assertContains(self.client.post(url, dict(do="save", ticket=before, **fields)),
                            f"{self.teacher.display_name} took this offer back")
        url, fields, before, after = self.long_form(self.client, self.offer())
        second = self.client.get(url).context["ticket"]
        self.assertEqual(self.client.post(url, dict(do="confirm", ticket=after, **fields)).status_code, 303)
        page = self.client.post(url, dict(do="save", ticket=second, **fields))
        self.assertContains(page, f"{self.teacher.display_name} has already been chosen from this offer")
        self.assertContains(page, "The class is scheduled: Spring evening.")
        self.assertContains(page, ">Open the class</a>")
        self.assertNotContains(page, "No class was made")
        self.assertEqual(models.ScheduledCourse.objects.count(), 1)

    def test_a_form_that_made_its_class_leads_to_it(self):
        """TAR-1: direction 269, point 1. A form that made a class is pressed again, sent again from the page before, and opened again: each leads to that class, and none makes another. It is the same without an offer. Another Coordinator who opens the offer reads that it was used, with the way to the class."""
        third = models.Identity.objects.get(identity_id=base.lists.ReadingListTests.colleague(self).identity)
        second_coordinator(self.lo, self.actor, self.owner, third)
        url, fields, before, after = self.long_form(self.client, self.offer())
        first = self.client.post(url, dict(do="confirm", ticket=after, **fields))
        made = models.ScheduledCourse.objects.get()
        self.assertEqual(first["Location"].split("#")[1], f"class-{made.pk}")
        for name, press in (("pressed twice", lambda: self.client.post(url, dict(do="confirm", ticket=after, **fields))),
                            ("sent again", lambda: self.client.post(url, dict(do="save", ticket=before, **fields))),
                            ("opened again", lambda: self.client.get(url))):
            with self.subTest(name):
                back = press()
                self.assertRedirects(back, first["Location"], status_code=303, fetch_redirect_response=False)
                self.assertContains(self.client.get(back["Location"]), "This class is already scheduled. Nothing more was saved.")
        other = signed_in(third).get(url)
        self.assertContains(other, "has already been chosen from this offer")
        way, = [link for label, link, _ in other.context["actions"] if label == "Open the class"]
        self.assertContains(signed_in(third).get(way), "Edit this class")
        self.assertNotContains(other, "No class was made")
        self.assertEqual(models.ScheduledCourse.objects.count(), 1)
        url = self.url("schedule", educator=self.peer.identity)
        review = self.client.post(url, dict(do="save", ticket=self.client.get(url).context["ticket"], **fields))
        presses = [self.client.post(url, dict(do="confirm", ticket=review.context["ticket"], **fields)) for _ in range(2)]
        self.assertEqual([page.status_code for page in presses], [303, 303])
        self.assertEqual(presses[0]["Location"], presses[1]["Location"])
        self.assertEqual(models.ScheduledCourse.objects.count(), 2)

    def test_an_offer_that_has_ended_hides_nothing_and_its_maker_is_told(self):
        """TAR-1: direction 269, point 2. The Circle's permission to deliver Courses is decided again while an offer to teach is open. The Coordinator still reads the request to join, and is not asked about the offer. Its maker reads that it has ended, for fourteen days."""
        self.offer()
        self.ask_to_join()
        self.assertContains(self.client.get(self.home), 'aria-label="Offers to teach, 1"')
        self.assertNotContains(self.other.get(self.home), "has ended")
        curriculum.grant(self.lo, self.actor, self.owner, prior=self.teaching)
        home = self.client.get(self.home)
        self.assertContains(home, 'aria-label="Requests to join a Circle, 1"')
        self.assertNotContains(home, "Offers to teach")
        self.assertNotContains(home, waiting.FAILURE)
        told = self.other.get(self.home)
        self.assertContains(told, "Your offer to teach Learning has ended. Nobody can answer it now.")
        self.assertContains(told, "permission to deliver Courses changed after you offered.")
        self.assertNotContains(told, "Nothing is waiting for you.")
        with patch.object(waiting, "TOLD_FOR", timedelta(0)):
            self.assertNotContains(self.other.get(self.home), "has ended")

    def test_a_fault_in_the_offers_leaves_the_requests_to_join(self):
        """TAR-1: direction 269, point 2. The offers of a Circle cannot be read at all. Home still shows the request to join, and says that it could not check everything."""
        self.offer()
        self.ask_to_join()
        with patch.object(waiting, "_offers", side_effect=DatabaseError), self.assertLogs(waiting.__name__, "ERROR"):
            home = self.client.get(self.home)
        self.assertContains(home, 'aria-label="Requests to join a Circle, 1"')
        self.assertContains(home, waiting.FAILURE)

    def test_the_course_is_released_again_while_the_form_is_open(self):
        """TAR-1: direction 269, points 2 and 5. The Course is released again while a Coordinator fills in the form of an offer. Everything they typed stays, the page says what happened, and it leads to the new release. The person who offered reads on Home that the offer has ended, until they offer again."""
        url, fields, before, after = self.long_form(self.client, self.offer())
        plan = replace(self.plan, educator=self.peer.identity)
        newest = base.release_plan(self, plan, self.empty.reference, self.save.reference, self.release.reference)
        for action, ticket in (("save", before), ("confirm", after)):
            with self.subTest(action=action):
                page = self.client.post(url, dict(do=action, ticket=ticket, **fields))
                self.assertContains(page, "This Course was released again")
                self.assertContains(page, "No class was made from this form.")
                for typed in ("Spring evening", "7", "10:15"):
                    self.assertContains(page, f'value="{typed}"')
                way, = [link for label, link, _ in page.context["actions"] if label == "Schedule a class"]
                self.assertIn(f"release={newest.reference}", way)
                self.assertContains(self.client.get(way), "Choose an Educator")
        self.assertFalse(models.ScheduledCourse.objects.exists())
        self.assertContains(self.other.get(self.home), "The Course was released again after you offered.")
        scheduling.offer_to_teach(scope=self.peer, course=self.where["course"], release=newest.reference,
                                  request=uuid4(), csrf_checked=True)
        self.assertNotContains(self.other.get(self.home), "has ended")

    def test_a_page_that_leads_to_a_form_with_another_clock_says_so(self):
        """TAR-1: direction 269, point 6. An offer in Paris time is closed while the form is open. The page that keeps the times says that the new form uses UTC. For an offer in UTC it says nothing of clocks."""
        for zone in ("Europe/Paris", None):
            with self.subTest(zone=zone):
                scheduling.offer_to_teach(scope=self.peer, course=self.where["course"], release=self.release.reference,
                                          request=uuid4(), csrf_checked=True, zone=zone)
                offer = models.CourseTeachingInterest.objects.get(actor=self.teacher, closed_at__isnull=True)
                url, fields, before, _ = self.long_form(self.client, offer)
                self.decline(offer)
                page = self.client.post(url, dict(do="save", ticket=before, **fields))
                check = self.assertContains if zone else self.assertNotContains
                check(page, "The new form uses UTC, so change each time as you copy it.")

    def test_somebody_chosen_afterwards_does_not_read_that_their_offer_was_not_taken_up(self):
        """TAR-1: direction 256, finding 7. A Coordinator answers "Not this time" and then chooses the same person for a class of the Course. Their Home no longer says that the offer was not taken up."""
        self.decline(self.offer())
        self.assertContains(self.other.get(self.home), "was not taken up this time.")
        self.confirm(scheduling.prepare_schedule(scope=self.scope, plan=replace(
            self.plan, educator=self.peer.identity, calendar=base.dated(self.placement))))
        self.assertNotContains(self.other.get(self.home), "was not taken up this time.")

    def test_answers_from_two_organisations_are_both_told(self):
        """TAR-1: direction 256, finding 1. A person's offers in two organisations are both closed with "Not this time", in either order. Their Home tells both."""
        two = type(self)(self._testMethodName)
        with patch.object(offices, "seed_identity", side_effect=lambda cur, tag: self.teacher.pk):
            two.setUp()
        for order in ((self, two), (two, self)):
            for case in order:
                self.assertEqual(case.decline(case.offer()).status_code, 303)
            with self.subTest(newest=order[1].lo.organism_id):
                self.assertContains(self.other.get(self.home), "was not taken up this time.", count=2)

    def test_a_refused_form_names_each_field_and_helps_only_those_it_can(self):
        """TAR-1: direction 239. Each line of the red card begins with its field's label, and a Circle Coordinator is not told to ask the Circle Coordinator."""
        url = self.url("schedule", educator=self.actor.identity_id, zone="UTC")
        page = self.client.post(url, dict(do="save", ticket=self.client.get(url).context["ticket"]))
        for label in ("Enrolment opens", "Course starts", " · start date", " · end time"):
            self.assertRegex(page.content.decode(), label + r": This field is required\.</a>")
        self.assertNotContains(page, "ask your Circle Coordinator")

    def test_class_times_are_hours_and_minutes(self):
        """TAR-1: direction 239. A time box holds hours and minutes. A time stored with seconds keeps them in its box and on the page."""
        url = self.url("schedule", educator=self.actor.identity_id, zone="UTC")
        self.assertNotContains(self.client.get(url), 'step="1"')
        name = f"class_{self.item}_start_time"
        for stored, shown, step in ((time(10), 'value="10:00"', None), (time(10, 0, 30), 'value="10:00:30"', 1)):
            with self.subTest(stored=stored):
                form = education_classes.f.LedCalendarForm(None, sessions=[(self.item, "One")], zone=None,
                                                           initial={name: stored})
                self.assertIn(shown, str(form[name]))
                self.assertEqual(form.fields[name].widget.attrs.get("step"), step)
        self.assertEqual((education_classes.clock(time(9, 5)), education_classes.clock(time(9, 5, 7))), ("09:05", "09:05:07"))


@override_settings(ALLOWED_HOSTS=["testserver"])
class ABoardBegins(OffersFixture, TransactionTestCase):
    topic = mandates.ElectionMandateTests.topic

    def setUp(self):
        # An organisation whose Board is formed and has not begun. Its Coordinator lets a Circle deliver Courses.
        real = law.ordinary_birth
        with patch.object(law, "ordinary_birth", side_effect=lambda **more: real(**(more | {"board_seats": 3}))):
            super().setUp()
        self.topic_category_ids = {}

    def test_a_board_that_becomes_active_hides_no_request_to_join(self):
        """TAR-1: direction 269, point 2. The Board becomes active while an offer to teach is open, which ends the Circle's permission to deliver Courses. The Coordinator's Home still shows the request to join, and the person who offered reads that the offer has ended."""
        self.offer()
        self.ask_to_join()
        mandates.ElectionMandateTests.activate_board(self, self.lo, self.actor)
        home = self.client.get(self.home)
        self.assertContains(home, 'aria-label="Requests to join a Circle, 1"')
        self.assertNotContains(home, "Offers to teach")
        self.assertNotContains(home, waiting.FAILURE)
        self.assertContains(self.other.get(self.home), "Your offer to teach Learning has ended. Nobody can answer it now.")
