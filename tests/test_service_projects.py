"""Service Projects, the engine (migration 0196): a project starts on first look, once, with its activities."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import connections
from django.test import TransactionTestCase

from core import models, service_projects
from tests import test_law_acts as law


class Tidy(service_projects.Template):
    """A template for these tests alone: three activities, due once its switch is on."""

    key = "test-tidy"
    label = "Tidy the cupboard"
    on = True
    lead = None

    def due(self, circle):
        if not self.on:
            return None
        return service_projects.Start(name="Tidy the cupboard", description="Empty it, clean it, fill it.", leader=self.lead,
                                      activities=tuple(service_projects.Step(title) for title in ("Empty", "Clean", "Fill")))

    def waiting(self, circle):
        return "Tidying starts when the cupboard is unlocked."


class ServiceProjectEngineTests(TransactionTestCase):
    def setUp(self):
        lo, self.founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        self.circle = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        self.template = service_projects.register(Tidy())
        self.addCleanup(service_projects._templates.pop, Tidy.key, None)

    def test_a_project_starts_the_first_time_it_is_looked_for_and_only_then(self):
        """TAR-1: E1 first look. Opening the page starts the project with its three activities; opening it again starts nothing more."""
        found, waiting = service_projects.look(self.circle)
        self.assertEqual(([one.name for one in found], waiting), (["Tidy the cupboard"], []))
        service_projects.look(self.circle)
        self.assertEqual(models.ServiceProject.objects.filter(circle=self.circle).count(), 1)
        project = found[0]
        self.assertEqual(list(project.activities.values_list("title", flat=True)), ["Empty", "Clean", "Fill"])
        self.assertEqual((project.template_key, project.template_version, project.created_by), ("test-tidy", 1, None))

    def test_two_people_opening_the_page_at_once_make_one_project(self):
        """TAR-1: E1 once. Two first looks at the same moment leave one project with one set of activities."""
        start = Barrier(2)

        def open_the_page(_):
            try:
                start.wait(timeout=15)
                return [one.pk for one in service_projects.look(self.circle)[0]]
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(open_the_page, range(2))
        self.assertEqual(first, second)
        self.assertEqual(models.ServiceProject.objects.count(), 1)
        self.assertEqual(models.ServiceProjectActivity.objects.count(), 3)

    def test_the_count_follows_the_activities_and_a_project_not_yet_due_says_what_it_waits_for(self):
        """TAR-1: E1 count. A template not yet due gives its sentence and no project; once the project has started the sentence is gone, and one activity of three complete reads as 1 of 3."""
        self.template.on = False
        self.assertEqual(service_projects.look(self.circle), ([], ["Tidying starts when the cupboard is unlocked."]))
        self.template.on = True
        project = service_projects.look(self.circle)[0][0]
        project.activities.filter(position=1).update(status=service_projects.ActivityStatus.COMPLETE)
        shown = service_projects.facts(project)
        self.assertEqual((shown["done"], shown["all"], shown["left"], shown["percent"]), (1, 3, 2, 33))
        self.template.on = False
        self.assertEqual(service_projects.look(self.circle)[1], [])
