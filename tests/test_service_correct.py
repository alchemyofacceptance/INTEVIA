"""Correct, remove or stop a Service Project a person started (direction 146, box 1; ruling WH1)."""

from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_projects
from tests import test_circle_vacancy_episode as vacancy
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class CorrectRemoveStopTests(TransactionTestCase):
    def setUp(self):
        """An active ordinary Circle whose Coordinator has started a project of two activities, with its name mistyped."""
        self.fx, self.circle = vacancy.form_with_members()
        self.lo, self.coordinator = self.fx.lo, self.fx.fx.founder_member.identity
        self.project = service_projects.start_plain(
            self.circle, self.coordinator, key=uuid4(), name="Catalogue the parish photografs",
            description="Three boxes.", leader=self.coordinator, due_at=None, activities=["Box one", "Box too"])
        self.client = signed_in(self.coordinator)
        self.place = [self.lo.organism_id, self.circle.circle_uuid]

    def address(self, name):
        return reverse(name, args=[*self.place, self.project.project_uuid])

    def test_a_mistyped_name_and_activity_are_put_right_on_the_page(self):
        """TAR-1: WH1 correct. The leader opens Correct, retypes the name and one activity, and the project's page shows both as corrected."""
        self.assertContains(self.client.get(self.address("service_project")), "Correct this Service Project")
        second = self.project.activities.get(position=2)
        sent = self.client.post(self.address("service_project_correct"), {
            "name": "Catalogue the parish photographs", "description": "Three boxes.",
            "leader": str(self.coordinator.pk), "due": "2027-03-31", f"title_{second.pk}": "Box two"})
        self.assertRedirects(sent, self.address("service_project"), fetch_redirect_response=False)
        page = self.client.get(self.address("service_project"))
        self.assertContains(page, "Catalogue the parish photographs")
        self.assertContains(page, "Box two")
        self.assertNotContains(page, "photografs")
        self.assertContains(page, "Due 31 March 2027")

    def test_a_project_nobody_has_worked_on_is_removed_after_being_asked_once_more(self):
        """TAR-1: WH1 remove. The red button leads to a second asking; only its Yes removes the project and its activities."""
        asked = self.client.get(self.address("service_project_remove"))
        self.assertContains(asked, "This cannot be undone.")
        self.assertEqual(models.ServiceProject.objects.count(), 1)
        self.client.post(self.address("service_project_remove"), {"do": "remove"})
        self.assertEqual((models.ServiceProject.objects.count(), models.ServiceProjectActivity.objects.count()), (0, 0))
        self.assertNotContains(self.client.get(reverse("service_circle", args=self.place)), "photografs")

    def test_once_someone_has_taken_an_activity_it_is_stopped_with_a_reason_and_stays_in_the_list(self):
        """TAR-1: WH1 stop. Work was done, so it is not removed: it needs a reason, reads Stopped with who and why, and nothing more can be taken."""
        first, second = self.project.activities.all()
        service_projects.take(first, self.coordinator)
        with self.assertRaises(service_projects.Refused):
            service_projects.remove(self.project, self.coordinator)
        self.assertEqual(self.client.post(self.address("service_project_remove"), {"do": "stop", "why": ""}).status_code, 400)
        self.client.post(self.address("service_project_remove"), {"do": "stop", "why": "The photographs went to the county archive."})
        self.assertEqual(models.ServiceProject.objects.get().status, service_projects.Status.STOPPED)
        self.assertContains(self.client.get(reverse("service_circle", args=self.place)), "Stopped by")
        page = self.client.get(self.address("service_project"))
        self.assertContains(page, "The photographs went to the county archive.")
        self.assertNotContains(page, "Correct this Service Project")
        with self.assertRaises(service_projects.Refused):
            service_projects.take(second, self.coordinator)

    def test_a_project_intevia_started_itself_cannot_be_corrected_or_removed_here(self):
        """TAR-1: WH1 boundary. A project made by a template, as the Board's review is, has no Correct button and no page behind one."""
        models.ServiceProject.objects.filter(pk=self.project.pk).update(template_key="made-by-intevia")
        self.assertNotContains(self.client.get(self.address("service_project")), "Correct this Service Project")
        for name in ("service_project_correct", "service_project_remove"):
            self.assertEqual(self.client.get(self.address(name)).status_code, 404)
            self.assertEqual(self.client.post(self.address(name), {"do": "remove"}).status_code, 404)
        self.assertEqual(models.ServiceProject.objects.count(), 1)
