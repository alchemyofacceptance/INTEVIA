"""The Service pages (direction 135, box E2): the Service tab, a Circle's Service Projects, and a project with its count."""

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_projects
from tests import test_law_acts as law
from tests.test_service_projects import Tidy
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class ServicePagesTests(TransactionTestCase):
    def setUp(self):
        self.lo, self.founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        self.circle = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        self.client = signed_in(self.founder)
        self.tab = reverse("service_org", args=[self.lo.organism_id])
        self.list = reverse("service_circle", args=[self.lo.organism_id, self.circle.circle_uuid])

    def start_tidying(self):
        service_projects.register(Tidy())
        self.addCleanup(service_projects._templates.pop, Tidy.key, None)

    def test_on_day_0_the_service_tab_says_what_a_service_project_is_and_that_none_has_started(self):
        """TAR-1: E2 day 0. The tab opens a page, not a placeholder; it explains, and says nothing has started."""
        page = self.client.get(self.tab)
        self.assertContains(page, "A Service Project is a piece of work a Circle shares out.")
        self.assertContains(page, "No Service Project has started in")
        self.assertContains(self.client.get(self.list), service_projects.NONE_YET)
        self.assertEqual(models.ServiceProject.objects.count(), 0)

    def test_a_project_shows_on_the_circles_page_and_its_own_page_gives_the_count(self):
        """TAR-1: E2 count. Opening the Circle's Service Projects starts the project; its page reads 1 of 3 once one activity is complete."""
        self.start_tidying()
        self.assertContains(self.client.get(self.list), "Tidy the cupboard")
        project = models.ServiceProject.objects.get(circle=self.circle)
        project.activities.filter(position=1).update(status=service_projects.ActivityStatus.COMPLETE)
        page = self.client.get(reverse("service_project", args=[self.lo.organism_id, self.circle.circle_uuid,
                                                                project.project_uuid]))
        self.assertContains(page, "1 of 3")
        self.assertContains(page, "2 still to do")
        self.assertContains(page, "Back to Service Projects")
        self.assertContains(self.client.get(self.tab), "1 of 3 activities complete")

    def test_someone_outside_the_organisation_is_shown_nothing_and_starts_nothing(self):
        """TAR-1: E2 privacy. A person with no place in the organisation gets the unavailable page, and no project is started by their visit."""
        self.start_tidying()
        other, stranger = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        for address in (self.tab, self.list):
            self.assertEqual(signed_in(stranger).get(address).status_code, 404)
        self.assertEqual(models.ServiceProject.objects.filter(circle=self.circle).count(), 0)
