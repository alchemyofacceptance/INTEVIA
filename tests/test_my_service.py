from uuid import uuid4

from django.db import connection
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import my_service, service_projects
from src.intevia.services.clock import database_now
from tests.test_organisation_people import PeopleFixture
from tests.test_seed_o24_application_terminal_finality import _ApplicationReaderCase
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class MyClaimTests(_ApplicationReaderCase):
    def test_claim(self):
        """Only my live claim appears with a link to the application I can open."""
        tab = reverse("f0-you") + "?tab=service"
        case = reverse("office_application", args=[self.owner.organism_id, self.key])
        client = signed_in(self.founder)
        self.assertNotContains(client.get(tab), case)
        self._claim(self.key)
        self.assertContains(client.get(tab), case)
        self.assertContains(client.get(case), "Application to join")
        self.assertNotContains(signed_in(self.person).get(tab), case)
        self._decide(self.key, "DECLINE")
        self.assertNotContains(client.get(tab), case)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ServiceListsTests(PeopleFixture, TransactionTestCase):
    def setUp(self):
        self.begin()
        self.me = self.newcomer("Priya Nair")
        self.join(self.me)
        self.place = self.circle(self.me, "Meadow")
        self.tab = reverse("f0-you") + "?tab=service"
        self.client = signed_in(self.me)

    def project(self, name):
        return service_projects.start_plain(self.place, self.founder, key=uuid4(), name=name,
            description="", leader=self.me, due_at=None, activities=["Visit " + name])

    def test_more_work(self):
        """A second organisation and eleven cards take the same query count as a single project."""
        request = RequestFactory().get(self.tab)
        request.intevia_identity, request.user = self.me, self.me.credential
        self.project("First")
        with CaptureQueriesContext(connection) as few:
            before = my_service.listing(request)
        self.assertEqual(before["projects"]["total"], 1)
        self.begin()
        self.join(self.me)
        self.place = self.circle(self.me, "Trees")
        for i in range(10):
            self.project("More " + str(i))
        with CaptureQueriesContext(connection) as many:
            after = my_service.listing(request)
        self.assertEqual(after["projects"]["total"], 11)
        self.assertEqual(len(few), len(many))
        self.leave(self.me)
        visible = self.client.get(self.tab)
        self.assertContains(visible, "First")
        self.assertNotContains(visible, "More 0")

    def test_pages(self):
        """Each active list keeps its own page and the other list's controls."""
        for i in range(11):
            project = self.project("Path %02d" % i)
            project.activities.update(holder=self.me)
        response = self.client.get(self.tab + "&projects_page=2&activities_page=1")
        self.assertContains(response, "Page 2 of 2")
        self.assertContains(response, "Page 1 of 2")
        self.assertContains(response, "Visit Path 00")
        self.assertNotContains(response, "Visit Path 10")
        self.assertContains(response, 'name="projects_page" value="2"')
        self.assertContains(response, "projects_page=2&amp;activities_size=10&amp;activities_page=2")

    def test_ended(self):
        """Completed work follows its own finisher and a stopped project keeps its distinct state."""
        earlier = self.project("Summer")
        later = self.project("Winter")
        row = earlier.activities.get()
        service_projects.take(row, self.me)
        service_projects.complete(row, self.me, {})
        service_projects.stop(later, self.me, "No longer needed")
        active = self.client.get(self.tab)
        self.assertContains(active, "1 activity and 2 Service Projects.")
        history = self.client.get(self.tab + "&show=completed")
        self.assertContains(history, "Stopped</span>")
        self.assertContains(history, "Visit Summer")
        self.assertNotContains(history, "Visit Winter")
        self.assertLess(history.content.index(b"Winter"), history.content.index(b"Summer"))
        self.assertNotContains(self.office.get(self.tab + "&show=completed"), "Visit Summer")

    def test_handoff(self):
        """Only the current handoff waits until opened, without asking for a second start."""
        project = self.project("Repair the path")
        row = project.activities.get()
        home = reverse("shell")

        def waiting():
            return my_service.waiting(self.me, database_now())

        def change(person):
            service_projects.correct(project, self.founder, name=project.name, description="",
                                     leader=person, due_at=None, titles={})

        lead, = waiting()
        self.assertContains(self.client.get(home), "You have been given this work to lead: Repair the path")
        change(self.me)
        self.assertEqual(waiting(), [lead])
        self.assertRedirects(self.client.post(reverse("open_given", args=[lead["gift"]])), lead["url"],
                             fetch_redirect_response=False)
        self.assertFalse(waiting())
        change(self.founder)
        change(self.me)
        again, = waiting()
        self.assertNotEqual(again["gift"], lead["gift"])
        change(self.founder)
        project.refresh_from_db()
        row.project = project
        self.assertFalse(waiting())
        service_projects.hand(row, self.me, self.founder)
        first, = waiting()
        self.assertContains(self.client.get(home), "You have been given this work: Visit Repair the path")
        service_projects.hand(row, self.founder, self.founder)
        self.assertFalse(waiting())
        self.assertFalse(my_service.waiting(self.founder, database_now()))
        service_projects.hand(row, self.me, self.founder)
        fresh, = waiting()
        self.assertNotEqual(first["gift"], fresh["gift"])
        self.assertRedirects(self.client.post(reverse("open_given", args=[first["gift"]])), home,
                             fetch_redirect_response=False)
        tab = self.client.get(self.tab)
        event = reverse("open_given", args=[fresh["gift"]])
        self.assertContains(tab, event)
        self.assertContains(tab, "In progress")
        self.assertContains(tab, "Nothing yet.")
        self.assertNotContains(tab, "Start it, or put it back.")
        self.assertRedirects(self.client.post(event), fresh["url"])
        self.assertFalse(waiting())
        row.refresh_from_db()
        self.assertEqual(row.status, "IN_PROGRESS")
        service_projects.put_back(row, self.me)
        service_projects.hand(row, self.me, self.founder)
        self.assertTrue(waiting())
        service_projects.put_back(row, self.me)
        service_projects.take(row, self.me)
        self.assertFalse(waiting())

    def test_delivery_failure(self):
        """A failed notice write leaves the new holder in place."""
        project = self.project("Signs")
        row = project.activities.get()

        def fail_insert(execute, sql, params, many, context):
            if "INSERT INTO public.core_homenotice" in sql:
                return execute("SELECT 1/0", None, False, context)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(fail_insert), self.assertLogs("core.home_notices", level="WARNING"):
            service_projects.hand(row, self.founder, self.me)
        row.refresh_from_db()
        self.assertEqual(row.holder, self.founder)
