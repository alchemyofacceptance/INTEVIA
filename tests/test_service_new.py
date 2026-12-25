"""New Service Project (direction 142, box 2; ruling WE2): a Circle Coordinator starts one from the Circle's page."""

from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_projects
from tests import test_circle_vacancy_episode as vacancy
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class NewServiceProjectTests(TransactionTestCase):
    def setUp(self):
        """An active ordinary Circle whose founder is its Circle Coordinator, and one member outside it."""
        self.fx, self.circle = vacancy.form_with_members()
        self.lo = self.fx.lo
        self.coordinator = self.fx.fx.founder_member.identity
        self.member = add_member(self.lo)
        coordinates = [self.lo.organism_id, self.circle.circle_uuid]
        self.list, self.form = reverse("service_circle", args=coordinates), reverse("service_new", args=coordinates)

    def test_the_coordinator_starts_a_project_from_the_circles_page(self):
        """TAR-1: WE2 page. The button is on the Circle's Service Projects; the form makes a project with its leader, deadline and activities, and it is listed."""
        coordinator = signed_in(self.coordinator)
        self.assertContains(coordinator.get(self.list), "New Service Project")
        self.assertContains(coordinator.get(self.form), "Start this Service Project")
        sent = coordinator.post(self.form, {
            "key": str(uuid4()), "name": "Catalogue the parish photographs", "leader": str(self.coordinator.pk),
            "description": "The photographs are in three boxes. Each box is listed and scanned.", "due": "2027-03-31",
            "activities": "Box one\nBox two\nBox three"})
        project = models.ServiceProject.objects.get()
        self.assertRedirects(sent, reverse("service_project", args=[self.lo.organism_id, self.circle.circle_uuid,
                                                                    project.project_uuid]), fetch_redirect_response=False)
        self.assertEqual((project.leader, project.created_by, project.due_at.date().isoformat(), project.activities.count()),
                         (self.coordinator, self.coordinator, "2027-03-31", 3))
        listed = coordinator.get(self.list)
        self.assertContains(listed, "Catalogue the parish photographs")
        self.assertContains(listed, "0 of 3 activities complete")

    def test_a_member_who_may_not_start_one_sees_no_button_and_no_form(self):
        """TAR-1: WE2 no button. A member who is not the Circle's Coordinator sees the page without the button, and the form is not theirs to open."""
        member = signed_in(self.member)
        page = member.get(self.list)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "New Service Project")
        self.assertEqual(member.get(self.form).status_code, 404)
        self.assertEqual(member.post(self.form, {"key": str(uuid4()), "name": "Mine"}).status_code, 404)
        self.assertEqual(models.ServiceProject.objects.count(), 0)

    def test_a_form_sent_twice_makes_one_project_and_more_activities_can_be_added(self):
        """TAR-1: WE2 once. The same form sent twice leaves one project; the leader adds an activity to it afterwards."""
        key = uuid4()
        said = dict(key=key, name="Tidy the hall", description="Chairs and cupboards.", leader=self.coordinator,
                    due_at=None, activities=["Chairs"])
        first = service_projects.start_plain(self.circle, self.coordinator, **said)
        self.assertEqual(service_projects.start_plain(self.circle, self.coordinator, **said), first)
        service_projects.add_activity(first, self.coordinator, "Cupboards")
        self.assertEqual(list(first.activities.values_list("title", flat=True)), ["Chairs", "Cupboards"])
        with self.assertRaises(service_projects.Refused):
            service_projects.add_activity(first, self.member, "Mine")
