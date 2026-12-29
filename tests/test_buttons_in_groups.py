"""Direction 244: the buttons of the Course pages stand in groups, by what a person came to do (capture ZA)."""
from dataclasses import replace
from datetime import UTC, timedelta
import re
from html import unescape
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import models
from core.button_groups import groups
from core.education_pages import address
from src.intevia.services import circle_commands, education_admission as admission
from tests import s015_0021_support as support
from tests import test_education_curriculum as curriculum, test_education_scheduling as base
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_uc1_office_page import signed_in


def shown(page):
    """What the page shows under its cards, in the order a keyboard meets it: each group's heading and its buttons."""
    part = page.content.decode().split('<div class="button-groups">')[1].split("</main>")[0]
    found = []
    for section in re.findall(r"<section.*?</section>", part, re.S):
        heading = re.search(r"<h2[^>]*>(.*?)</h2>", section, re.S)
        found.append((unescape(heading[1]) if heading else "", re.findall(r'<a class="button (\w+)"[^>]*>(.*?)</a>', section)))
    after = part.rsplit("</section>", 1)[1]
    return found, [unescape(label) for label in re.findall(r"<a class=\"button \w+\"[^>]*>(.*?)</a>", after)]


def names(found):
    return [(heading, [label for _, label in buttons]) for heading, buttons in found]


class Groups(SimpleTestCase):
    def test_empty_groups_go_and_a_red_button_stands_last(self):
        """TAR-1: direction 244. A group with nothing in it is left out with its heading. A button that deletes leaves its group and stands last in one of its own."""
        made = groups(("One", [("A", "/a", "primary"), ("Delete", "/d", "danger")]), ("Two", []), ("Three", [("B", "/b", "secondary")]))
        self.assertEqual([(g["heading"], [b[0] for b in g["buttons"]], g.get("danger", False)) for g in made],
                         [("One", ["A"], False), ("Three", ["B"], False), ("", ["Delete"], True)])
        self.assertEqual(groups(("One", []), ("Two", [])), [])

    def test_one_small_group_needs_no_heading(self):
        """TAR-1: direction 244. Where one group remains with one or two buttons it has no heading. With three it has."""
        button = ("A", "/a", "secondary")
        self.assertEqual([g["heading"] for g in groups(("One", [button] * 2), ("Two", []))], [""])
        self.assertEqual([g["heading"] for g in groups(("One", [button] * 3))], ["One"])


@override_settings(ALLOWED_HOSTS=["testserver"])
class CoursePages(base.SchedulingFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.org = self.lo.organism_id
        self.where = dict(course=self.placement.course.course_id, circle=self.owner.circle_uuid,
                          group=self.placement.introduced_in.curriculum.curriculum_uuid)
        self.coordinator = signed_in(self.actor)
        teacher = base.lists.ReadingListTests.colleague(self)
        self.educator = signed_in(models.Identity.objects.get(identity_id=teacher.identity))
        self.member = signed_in(add_member(self.lo))

    def course(self, client):
        return client.get(address(self.org, "course", **self.where))

    def release(self):
        base.release_plan(self, self.plan, self.empty.reference, self.save.reference)

    def test_a_course_before_its_first_release(self):
        """TAR-1: direction 244. Before the first release there is nothing to teach yet: no such heading, "Edit course" is the primary button, and the red buttons stand last, above "Back"."""
        found, back = shown(self.course(self.coordinator))
        self.assertEqual(names(found), [("Change this course", ["Edit course", "Sessions", "Reading list"]),
                                        ("Releases and versions", ["Releases", "Course versions"]),
                                        ("", ["Delete draft version", "Delete draft course"])])
        self.assertEqual(found[0][1][0][0], "primary")
        self.assertEqual({style for style, _ in found[2][1]}, {"danger"})
        self.assertEqual(back, ["Back to courses"])

    def test_a_released_course(self):
        """TAR-1: direction 244. With a release, the Coordinator and an Educator of the Circle read three groups. "Teaching and classes" is the one primary button and opens the newest release's page. This Circle keeps its courses to itself, so a member outside it opens nothing, and nor does somebody from another organisation."""
        self.release()
        wanted = [("Teach this course", ["Teaching and classes"]), ("Change this course", ["Edit course", "Sessions", "Reading list"]),
                  ("Releases and versions", ["View release 1", "Releases", "Course versions"])]
        for client in (self.coordinator, self.educator):
            page = self.course(client)
            found, back = shown(page)
            self.assertEqual((names(found), back), (wanted, ["Back to courses"]))
            self.assertEqual([label for _, buttons in found for style, label in buttons if style == "primary"], ["Teaching and classes"])
            self.assertContains(client.get(page.context["button_groups"][0]["buttons"][0][1]), "An Educator leads each class")
        self.assertEqual(self.course(self.member).status_code, 404)
        elsewhere = signed_in(ordinary_birth()[1])
        for url in (address(self.org), address(self.org, "course", **self.where)):
            self.assertEqual(elsewhere.get(url).status_code, 404)

    def test_the_courses_page(self):
        """TAR-1: direction 244. The Courses page has "Learn" and "Manage your Circle’s courses" for those who write in a Circle, with "Add a course" primary. A member outside every Circle has "Learn" alone, and can join a Course first."""
        self.release()
        for client in (self.coordinator, self.educator):
            found, back = shown(client.get(address(self.org)))
            self.assertEqual(names(found), [("Learn", ["Courses you can join", "Questions"]),
                                            ("Manage your Circle’s courses", ["Add a course", "Manage courses"])])
            self.assertEqual([label for _, buttons in found for style, label in buttons if style == "primary"], ["Add a course"])
            self.assertEqual(len(back), 1)
        found, back = shown(self.member.get(address(self.org)))
        self.assertEqual(found, [("Learn", [("primary", "Courses you can join"), ("secondary", "Questions"),
                                            ("secondary", "View Circles")])])
        self.assertEqual(len(back), 1)

    def test_somebody_with_several_circles(self):
        """TAR-1: direction 244. For somebody who writes in more than one Circle the second heading says "Circles’"."""
        curriculum.circle(self.lo, self.actor)
        found, _ = shown(self.coordinator.get(address(self.org)))
        self.assertEqual([heading for heading, _ in found], ["Learn", "Manage your Circles’ courses"])

    def test_a_member_outside_the_circle_reads_how_many_courses_they_can_join(self):
        """TAR-1: direction 244, addendum 1. The Circle's Courses say how many a member outside it can join, with the way there. Before there is a class, and once they have a place or the class is full, today's words stand. The list then says that they have a place, and says that the class is full to somebody else."""
        self.release()
        here, none = address(self.org, circle=self.owner.circle_uuid), "No courses to show here"
        self.assertContains(self.member.get(here), none)
        today = support.database_now().astimezone(UTC).date()
        calendar = replace(base.dated(self.placement, today + timedelta(days=20)), opens_on=today)
        run = self.confirm(self.offer(replace(self.plan, calendar=calendar, seat_cap=1)))
        page = self.member.get(here)
        self.assertContains(page, "You can join 1 Course of this Circle")
        self.assertNotContains(page, none)
        join = page.context["cards"][0]["url"]
        self.assertContains(self.member.get(join), "1 place in this class")
        self.assertContains(self.member.get(address(self.org)), "You can join 1 Course here")
        enrol = address(self.org, "enrol", offer=run.delivery)
        ticket = self.member.get(enrol).context["ticket"]
        self.assertEqual(self.member.post(enrol, {"do": "save", "ticket": ticket}).status_code, 303)
        mine, other = self.member.get(join), signed_in(add_member(self.lo))
        self.assertContains(mine, "You have a place in this class")
        self.assertNotContains(mine, "This class is full")
        with self.assertLogs(admission.__name__, "WARNING"):
            self.assertContains(self.member.get(enrol), "You already have a place on this Course")
        self.assertContains(other.get(join), "This class is full")
        for client in (self.member, other):
            self.assertContains(client.get(here), none)

    def test_a_course_that_nobody_can_enrol_on_is_not_counted(self):
        """TAR-1: direction 256, finding 5. The Circle's only Coordinator leaves, so the enrolment page refuses everybody. The Courses page no longer says that there is a Course to join."""
        self.release()
        today = support.database_now().astimezone(UTC).date()
        calendar = replace(base.dated(self.placement, today + timedelta(days=20)), opens_on=today)
        run = self.confirm(self.offer(replace(self.plan, calendar=calendar)))
        self.assertContains(self.member.get(address(self.org)), "You can join 1 Course here")
        place = models.CircleParticipation.objects.get(circle=self.owner, membership__identity=self.actor)
        circle_commands.leave(credential=self.actor.credential, organism_uuid=self.org, circle_uuid=self.owner.circle_uuid,
                              participation_uuid=place.participation_uuid, request_uuid=uuid4(), confirmed=True)
        with self.assertLogs(admission.__name__, "WARNING"):
            self.assertContains(self.member.get(address(self.org, "enrol", offer=run.delivery)), "This Course is unavailable")
            page = self.member.get(address(self.org))
        self.assertNotContains(page, "You can join")
        self.assertContains(page, "No courses to show here")

    def test_a_screen_reader_meets_named_groups(self):
        """TAR-1: direction 244. Each heading names its group, and every name is used once on the page."""
        self.release()
        page = self.course(self.coordinator).content.decode()
        named = re.findall(r'aria-labelledby="(button-group-\d)"', page)
        self.assertEqual(named, ["button-group-1", "button-group-2", "button-group-3"])
        self.assertEqual([page.count(f'id="{name}"') for name in named], [1, 1, 1])
