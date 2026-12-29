"""Direction 242: a scheduled class can be edited, by the Circle Coordinator and by its Educator (capture YZ)."""
from dataclasses import replace
from datetime import UTC, time, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.coordinator_waiting import TEACHING_FAILURE
from core.education_pages import address
from src.intevia.services import circle_commands, education_scheduling as scheduling
from src.intevia.services import member_navigation as navigation
from src.intevia.services.education_circle_authority import CourseRefused
from tests import s015_0021_support as support, test_sr_office_guards as offices
from tests import test_education_curriculum as curriculum, test_education_scheduling as base
from tests import test_education_teaching_pages as teaching
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in
from tests.test_waiting_for_a_coordinator import second_coordinator


@override_settings(ALLOWED_HOSTS=["testserver"])
class EditAScheduledClass(base.SchedulingFixture, TransactionTestCase):
    url = teaching.TeachingPageTests.url

    def setUp(self):
        # A class that is open for enrolment today, taught by a member of the Circle whom its Coordinator chose.
        super().setUp()
        self.permission = self.teaching  # The decision that lets the Circle deliver Courses. The name is a client below.
        self.educator = base.lists.ReadingListTests.colleague(self)
        self.teacher = models.Identity.objects.get(identity_id=self.educator.identity)
        plan = replace(self.plan, educator=self.educator.identity)
        self.release = base.release_plan(self, plan, self.empty.reference, self.save.reference)
        self.today = support.database_now().astimezone(UTC).date()
        self.day = self.today + timedelta(days=20)
        calendar = replace(base.dated(self.placement, self.day), opens_on=self.today)
        self.delivery = self.confirm(self.offer(replace(plan, calendar=calendar, seat_cap=2, cohort_ref="Spring"))).delivery
        self.where = dict(course=self.placement.course.course_id, circle=self.owner.circle_uuid,
                          group=self.placement.introduced_in.curriculum.curriculum_uuid, release=self.release.reference)
        self.item = models.CourseRelease.objects.get(reference=self.release.reference).items.get().pk
        self.coordinator, self.teaching = signed_in(self.actor), signed_in(self.teacher)
        self.edit, self.shown = self.url("edit-class", delivery=self.delivery), self.url("class", delivery=self.delivery)

    def stored(self):
        return models.ScheduledCourse.objects.get(pk=self.delivery)

    def fields(self, **more):
        day = more.pop("day", self.day)
        return {"cohort": "Spring", "seat_cap": "2", "zone": "UTC", "opens_on": self.today, "starts_on": day, "ends_on": day,
                f"class_{self.item}_start_day": day, f"class_{self.item}_start_time": "10:00",
                f"class_{self.item}_end_day": day, f"class_{self.item}_end_time": "11:00"} | more

    def press(self, client, page, action, fields):
        return client.post(self.edit, dict(do=action, ticket=page.context["ticket"], **fields))

    def put(self, client, page, **more):
        review = self.press(client, page, "save", self.fields(**more))
        self.assertContains(review, "Check the class")
        return self.press(client, review, "confirm", self.fields(**more))

    def learner(self):
        """A member of the organisation who has no place in the Circle that offers the Course."""
        person = add_member(self.lo)
        self.assertFalse(models.CircleParticipation.objects.filter(membership__identity=person).exists())
        return person, signed_in(person)

    def enrol(self, client):
        url = address(self.lo.organism_id, "enrol", offer=self.delivery)
        return client.post(url, dict(do="save", ticket=client.get(url).context["ticket"]))

    def test_both_are_led_to_the_class_and_another_member_is_not(self):
        """TAR-1: direction 242. The card of a scheduled class leads its Coordinator and its Educator to the class, and offers both "Edit this class". Another member of the Circle has neither, and cannot open the page by its address."""
        for client in (self.coordinator, self.teaching):
            page = client.get(self.url("teaching"))
            self.assertContains(page, "Edit this class")
            card = page.content.decode().split(f'id="class-{self.delivery}"')[1].split("</article>")[0]
            self.assertIn("/education/class/?", card.split("</h2>")[0], "The card's title leads to the class.")
            self.assertContains(client.get(self.shown), "Nobody has enrolled yet, so everything here can be changed.")
        other = models.Identity.objects.get(identity_id=base.lists.ReadingListTests.colleague(self).identity)
        client = signed_in(other)
        self.assertNotContains(client.get(self.url("teaching")), "Edit this class")
        with self.assertLogs(scheduling.__name__, "WARNING"):
            self.assertContains(client.get(self.edit), "You can’t edit this class")

    def test_everything_can_change_while_nobody_has_enrolled(self):
        """TAR-1: direction 242. Enrolment has opened and nobody has a place: the places, name, dates, class times and time zone are all changed, first by the Coordinator and then by the Educator."""
        later = self.day + timedelta(days=7)
        done = self.put(self.coordinator, self.coordinator.get(self.edit), day=later, seat_cap="8", cohort="Evening",
                         zone="Europe/London", **{f"class_{self.item}_start_time": "09:30"})
        self.assertEqual(done.status_code, 303)
        run = self.stored()
        self.assertEqual((run.starts_on, run.seat_cap, run.cohort_ref, run.class_zone), (later, 8, "Evening", "Europe/London"))
        view = scheduling.read_calendar(scope=self.educator, delivery=self.delivery)
        self.assertEqual(view.calendar.classes[0].start_time, time(9, 30))
        page = self.teaching.get(self.edit)
        self.assertContains(page, 'value="09:30"')
        self.assertEqual(self.put(self.teaching, page, seat_cap="", cohort="").status_code, 303)
        run = self.stored()
        self.assertEqual((run.starts_on, run.seat_cap, run.cohort_ref, run.class_zone), (self.day, None, None, "UTC"))

    def test_after_an_enrolment_only_the_name_and_the_places_change(self):
        """TAR-1: direction 242. Once somebody has a place, the page offers the name and the number of places alone and says why. Fewer places than are taken is refused with the number taken."""
        self.assertEqual(self.enrol(self.learner()[1]).status_code, 303)
        self.assertEqual(self.enrol(self.learner()[1]).status_code, 303)
        page = self.coordinator.get(self.edit)
        self.assertContains(page, "the dates, the class times and the time zone stay as they accepted them")
        self.assertNotContains(page, 'name="starts_on"')
        self.assertNotContains(page, 'name="zone"')
        refused = self.press(self.coordinator, page, "save", {"cohort": "Evening", "seat_cap": "1"})
        self.assertContains(refused, "2 places are taken. Choose 2 or more.")
        self.assertEqual(self.stored().cohort_ref, "Spring")
        # A hand-made form that names dates changes no date.
        done = self.press(self.coordinator, refused, "save", self.fields(day=self.day + timedelta(days=3), cohort="Evening", seat_cap="3"))
        self.assertEqual(done.status_code, 303)
        run = self.stored()
        self.assertEqual((run.cohort_ref, run.seat_cap, run.starts_on), ("Evening", 3, self.day))
        self.assertEqual(self.enrol(self.learner()[1]).status_code, 303, "The new place can be taken.")

    def test_the_service_and_the_database_keep_what_was_accepted(self):
        """TAR-1: direction 242. The service refuses new dates and too few places after an enrolment. The database refuses the dates by itself, and lets the name and the number of places change."""
        self.enrol(self.learner()[1])
        args = dict(scope=self.scope, delivery=self.delivery, confirmed=True, csrf_checked=True)
        view = scheduling.read_calendar(scope=self.scope, delivery=self.delivery)
        moved = replace(view.calendar, ends_on=self.day + timedelta(days=1))
        with self.assertRaisesRegex(CourseRefused, "Somebody has enrolled"):
            scheduling.edit_class(**args, previous=view, calendar=moved, seat_cap=2, cohort_ref="Spring")
        self.enrol(self.learner()[1])
        view = scheduling.read_calendar(scope=self.scope, delivery=self.delivery)
        with self.assertRaisesRegex(CourseRefused, "2 places are taken"):
            scheduling.edit_class(**args, previous=view, calendar=view.calendar, seat_cap=1, cohort_ref=None)
        # The service is made to believe that nobody has enrolled. The database still refuses.
        real = scheduling._locked_calendar
        with patch.object(scheduling, "_locked_calendar", side_effect=lambda act: (
                replace(real(act)[0], booked=False), *real(act)[1:])), \
                self.assertLogs(scheduling.__name__, "WARNING"), self.assertRaisesRegex(CourseRefused, "could not be changed"):
            scheduling.edit_class(**args, previous=replace(view, booked=False), calendar=moved, seat_cap=2, cohort_ref="Spring")
        self.assertEqual(scheduling.read_calendar(scope=self.scope, delivery=self.delivery), view)
        self.assertEqual(models.ScheduledCourse.objects.filter(pk=self.delivery).update(seat_cap=5, cohort_ref="Evening"), 1)

    def test_two_people_edit_at_once(self):
        """TAR-1: direction 242. The Educator saves while the Coordinator has the form open. The Coordinator's press saves nothing: the page says what changed, keeps what was typed, and the next press saves it."""
        page = self.coordinator.get(self.edit)
        self.put(self.teaching, self.teaching.get(self.edit), seat_cap="5")
        back = self.press(self.coordinator, page, "save", self.fields(seat_cap="9", cohort="Evening"))
        self.assertContains(back, "This class changed while you were on this page")
        self.assertContains(back, "Number of places: 5 (it was 2)")
        self.assertContains(back, 'value="Evening"')
        self.assertEqual((self.stored().seat_cap, self.stored().cohort_ref), (5, "Spring"))
        self.assertEqual(self.put(self.coordinator, back, seat_cap="9", cohort="Evening").status_code, 303)
        self.assertEqual((self.stored().seat_cap, self.stored().cohort_ref), (9, "Evening"))

    def test_somebody_enrols_while_the_form_is_open(self):
        """TAR-1: direction 242. A learner enrols after the review was shown. The dates are not moved under them: the page says that a place is taken and that the dates now stand, and keeps the typed name."""
        moved = self.fields(day=self.day + timedelta(days=2), cohort="Evening")
        review = self.press(self.coordinator, self.coordinator.get(self.edit), "save", moved)
        self.assertEqual(self.enrol(self.learner()[1]).status_code, 303)
        back = self.press(self.coordinator, review, "confirm", moved)
        self.assertContains(back, "Places taken: 1 (it was 0)")
        self.assertContains(back, "Somebody has enrolled")
        self.assertContains(back, 'value="Evening"')
        self.assertNotContains(back, 'name="starts_on"')
        self.assertEqual((self.stored().starts_on, self.stored().cohort_ref), (self.day, "Spring"))

    def test_a_learner_never_accepts_dates_the_page_did_not_show(self):
        """TAR-1: direction 242. The dates change after a learner opened the enrolment page. The press enrols nobody and shows the new dates; the next press enrols on them."""
        _, client = self.learner()
        url = address(self.lo.organism_id, "enrol", offer=self.delivery)
        page = client.get(url)
        later = self.day + timedelta(days=4)
        self.put(self.coordinator, self.coordinator.get(self.edit), day=later)
        back = client.post(url, dict(do="save", ticket=page.context["ticket"]))
        self.assertContains(back, "This class changed while you were on this page.")
        self.assertFalse(models.CourseEnrolment.objects.exists())
        self.assertEqual(client.post(url, dict(do="save", ticket=back.context["ticket"])).status_code, 303)
        self.assertEqual(models.CourseEnrolment.objects.get().planned_start, later)

    def test_home_tells_the_other_side(self):
        """TAR-1: direction 242. The Educator reads on Home that the Coordinator changed their class and what, with a way to it. The Coordinator reads it of the Educator. Nobody is told of their own change, and saving nothing new tells nobody."""
        home = reverse("shell")
        self.put(self.coordinator, self.coordinator.get(self.edit))
        self.assertFalse(models.ScheduledClassChange.objects.exists(), "Nothing changed, so nothing is told.")
        self.put(self.coordinator, self.coordinator.get(self.edit), seat_cap="4", cohort="Evening")
        told = self.teaching.get(home)
        self.assertContains(told, "Your Circle Coordinator changed Evening")
        self.assertContains(told, "What changed: name, number of places.")
        self.assertContains(self.teaching.get(told.context["discussions"]["classes_changed"][0]["url"]), "Edit this class")
        self.assertNotContains(self.coordinator.get(home), "changed Evening")
        self.put(self.teaching, self.teaching.get(self.edit), seat_cap="4", cohort="Evening", day=self.day + timedelta(days=1))
        self.assertContains(self.coordinator.get(home), "The Educator changed Evening")
        self.assertNotContains(self.teaching.get(home), "changed Evening")
        self.assertNotContains(self.learner()[1].get(home), "changed Evening")

    def test_a_member_outside_the_circle_can_take_the_course(self):
        """TAR-1: direction 242, point 8. A member of the organisation with no place in the Circle that offers the Course finds it, enrols and has a place."""
        person, client = self.learner()
        name = models.CourseRelease.objects.get(reference=self.release.reference).definition.course_name
        self.assertContains(client.get(address(self.lo.organism_id, "join")), name)
        self.assertEqual(self.enrol(client).status_code, 303)
        self.assertEqual(models.CourseEnrolment.objects.get().learner, person)

    def test_the_labels(self):
        """TAR-1: direction 242. Teaching and classes begins with "Schedule a class", whose first step chooses the Educator. "Teaching and classes" is the primary button of a release."""
        page = self.coordinator.get(self.url("teaching"))
        self.assertContains(page, ">Schedule a class</a>")
        self.assertNotContains(page, ">Choose an Educator</a>")
        step = self.coordinator.get(self.url("appoint"))
        self.assertContains(step, "Choose an Educator")
        self.assertContains(step, "This is the first step of scheduling a class.")
        release = self.coordinator.get(self.url("release"))
        self.assertIn(("Teaching and classes", "primary"), [(label, style) for label, _, style in release.context["actions"]])

    def test_the_three_answers_to_an_offer_stand_together(self):
        """TAR-1: direction 242. The card of an offer to teach has "Choose", "Claim" and "Not this time" in one row, "Choose" is the primary one, and the page no longer speaks of a tick."""
        scheduling.offer_to_teach(scope=self.educator, course=self.where["course"], release=self.release.reference,
                                  request=uuid4(), csrf_checked=True)
        held = {"words": "", "mine": False, "other": False, "action": "claim", "label": "Claim", "kind": "TEACH",
                "subject": uuid4(), "url": "/claim"}
        with patch("core.education_classes.claims", side_effect=lambda kind, subjects, **_: dict.fromkeys(subjects, held)):
            page = self.coordinator.get(self.url("teaching")).content.decode()
        row = page.split('<div class="button-row edu-answers">')[1].split("</div>")[0]
        self.assertLess(row.index(">Choose</a>"), row.index(">Claim</button>"))
        self.assertLess(row.index(">Claim</button>"), row.index(">Not this time</a>"))
        self.assertEqual((row.count("button primary"), row.count("csrfmiddlewaretoken")), (1, 1))
        self.assertNotIn("tick", page.split("<main")[1])

    def told(self, client):
        return [card["what"] for card in client.get(reverse("shell")).context["discussions"]["classes_changed"]]

    def test_home_tells_every_change_since_the_last_one_a_person_made(self):
        """TAR-1: direction 256, finding 4. The Coordinator moves the dates and then corrects the name: the Educator reads both on Home, taken together. After the Educator edits the class, only what is changed later is told."""
        later = self.day + timedelta(days=7)
        self.put(self.coordinator, self.coordinator.get(self.edit), day=later)
        self.put(self.coordinator, self.coordinator.get(self.edit), day=later, cohort="Evening")
        self.assertEqual(self.told(self.teaching), ["name, Course dates, class times"])
        self.put(self.teaching, self.teaching.get(self.edit), day=later, cohort="Evening", seat_cap="5")
        self.assertEqual(self.told(self.teaching), [])
        self.put(self.coordinator, self.coordinator.get(self.edit), day=later, cohort="Evening", seat_cap="6")
        self.assertEqual(self.told(self.teaching), ["number of places"])

    def test_a_second_coordinators_edit_does_not_hide_the_educators(self):
        """TAR-1: direction 256, finding 4. The Educator moves the class and one Coordinator then renames it. The other Coordinator is still told what the Educator changed, and nothing of what the first Coordinator did."""
        third = models.Identity.objects.get(identity_id=base.lists.ReadingListTests.colleague(self).identity)
        second_coordinator(self.lo, self.actor, self.owner, third)
        later = self.day + timedelta(days=7)
        self.put(self.teaching, self.teaching.get(self.edit), day=later)
        self.put(self.coordinator, self.coordinator.get(self.edit), day=later, cohort="Evening")
        self.assertEqual(self.told(signed_in(third)), ["Course dates, class times"])
        self.assertEqual(self.told(self.coordinator), [])

    def test_a_person_in_two_organisations_is_told_of_both(self):
        """TAR-1: direction 256, finding 1. A person teaches a class in two organisations and both are changed, in either order. Home tells both. When one organisation cannot be read, Home tells the other and says that it could not check everything."""
        two = type(self)(self._testMethodName)
        with patch.object(offices, "seed_identity", side_effect=lambda cur, tag: self.teacher.pk):
            two.setUp()
        self.assertEqual(two.teacher, self.teacher)
        for places, order in (("3", (self, two)), ("4", (two, self))):
            for case in order:
                case.put(case.coordinator, case.coordinator.get(case.edit), seat_cap=places)
            with self.subTest(newest=order[1].lo.organism_id):
                home = self.teaching.get(reverse("shell"))
                told = home.context["discussions"]["classes_changed"]
                self.assertEqual([card["url"].split("/")[2] for card in told],
                                 [str(case.lo.organism_id) for case in reversed(order)], "Newest first.")
                self.assertNotContains(home, TEACHING_FAILURE)
        real = navigation.member_organisation_name

        def name(*, credential, organism_uuid):
            if organism_uuid == two.lo.organism_id:
                raise DatabaseError
            return real(credential=credential, organism_uuid=organism_uuid)

        with patch.object(navigation, "member_organisation_name", side_effect=name), \
                self.assertLogs("core.coordinator_waiting", "ERROR"):
            home = self.teaching.get(reverse("shell"))
        self.assertEqual(len(home.context["discussions"]["classes_changed"]), 1)
        self.assertContains(home, TEACHING_FAILURE)
        self.assertNotContains(home, "Nothing is waiting for you.")

    def test_an_educator_who_left_the_circle_is_told_without_a_way_to_a_closed_page(self):
        """TAR-1: direction 256, finding 7. The Educator leaves the Circle and the Coordinator then changes the class. Home still tells the Educator, with no link, because the class's page would refuse them."""
        place = models.CircleParticipation.objects.get(circle=self.owner, membership__identity=self.teacher)
        circle_commands.leave(credential=self.teacher.credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=self.owner.circle_uuid, participation_uuid=place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        self.put(self.coordinator, self.coordinator.get(self.edit), seat_cap="4")
        home = self.teaching.get(reverse("shell"))
        self.assertContains(home, "Your Circle Coordinator changed Spring")
        self.assertIsNone(home.context["discussions"]["classes_changed"][0]["url"])
        self.assertNotContains(home, "/education/class/")

    def test_a_page_from_before_the_class_was_carried_is_shown_once_more(self):
        """TAR-1: direction 256, finding 2. A learner opened the enrolment page before this release, so its ticket carries no class, and the dates then moved. The press enrols nobody and shows the class; the next press enrols on what it shows."""
        _, client = self.learner()
        url = address(self.lo.organism_id, "enrol", offer=self.delivery)
        binding, state = signing.loads(client.get(url).context["ticket"], salt="education.task")
        del state["class"]
        later = self.day + timedelta(days=4)
        self.put(self.coordinator, self.coordinator.get(self.edit), day=later)
        back = client.post(url, dict(do="save", ticket=signing.dumps([binding, state], salt="education.task", compress=True)))
        self.assertContains(back, "Please check this class once more.")
        self.assertFalse(models.CourseEnrolment.objects.exists())
        self.assertEqual(client.post(url, dict(do="save", ticket=back.context["ticket"])).status_code, 303)
        self.assertEqual(models.CourseEnrolment.objects.get().planned_start, later)

    def test_home_leads_only_to_a_class_page_that_opens(self):
        """TAR-1: direction 269, point 3. The Circle's permission to deliver Courses is decided again after a class was changed, so the class's page refuses its Educator. Home says what changed, without a link."""
        self.put(self.coordinator, self.coordinator.get(self.edit), seat_cap="4")
        home = reverse("shell")
        link = self.teaching.get(home).context["discussions"]["classes_changed"][0]["url"]
        self.assertContains(self.teaching.get(link), "Edit this class")
        curriculum.grant(self.lo, self.actor, self.owner, prior=self.permission)
        with self.assertLogs(scheduling.__name__, "WARNING"):
            self.assertContains(self.teaching.get(link), "You can’t open this class")
            told = self.teaching.get(home)
        self.assertContains(told, "Your Circle Coordinator changed Spring")
        self.assertIsNone(told.context["discussions"]["classes_changed"][0]["url"])

    def test_the_reading_and_the_dates_both_changed(self):
        """TAR-1: direction 269, point 4. The reading list and the dates are both changed while a learner has the page open. The press enrols nobody and names both. A page from before the release is told of both as well. The next press enrols."""
        _, client = self.learner()
        url = address(self.lo.organism_id, "enrol", offer=self.delivery)
        binding, state = signing.loads(client.get(url).context["ticket"], salt="education.task")
        # The page showed an earlier revision of the reading list.
        state["reading"][0] = str(uuid4())
        old = {key: value for key, value in state.items() if key != "class"}
        self.put(self.coordinator, self.coordinator.get(self.edit), day=self.day + timedelta(days=4))
        for shown, words in ((state, "This class and its reading changed while you were on this page."),
                             (old, "The reading has changed too.")):
            back = client.post(url, dict(do="save", ticket=signing.dumps([binding, shown], salt="education.task", compress=True)))
            self.assertContains(back, words)
            self.assertContains(back, "Check the dates and the reading" if shown is old else "Please check the dates and the reading")
        self.assertFalse(models.CourseEnrolment.objects.exists())
        self.assertEqual(client.post(url, dict(do="save", ticket=back.context["ticket"])).status_code, 303)
        self.assertEqual(models.CourseEnrolment.objects.get().planned_start, self.day + timedelta(days=4))
