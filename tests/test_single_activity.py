from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_projects
from tests.test_circle_vacancy_episode import form_with_members
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class SingleActivityTests(TransactionTestCase):
    def setUp(self):
        fixture, circle = form_with_members()
        self.owner, self.circle = fixture.lo, circle
        self.me = fixture.fx.founder_member.identity
        self.other = fixture.seat(circle, fixture.fx._bystander()).membership.identity
        self.start, self.member = signed_in(self.me), signed_in(self.other)
        self.place = [self.owner.organism_id, circle.circle_uuid]
        self.form = reverse("service_activity_new", args=self.place)
        self.data = dict(key=uuid4(), name="Label the archive boxes", description="Use **pencil** on the labels.",
                         holder=self.me.pk, due="2027-03-31")

    def test_a_single_activity_stays_on_its_own_page(self):
        """668. A repeated start, correction, completion and reopening keep one activity without Board work."""
        form = self.start.get(self.form)
        self.assertContains(form, "data-text-editor")
        self.assertEqual(form.context["form"]["holder"].value(), str(self.me.pk))
        self.assertEqual(self.member.get(self.form).status_code, 404)
        self.assertEqual(self.member.post(self.form, self.data).status_code, 404)
        url = self.start.post(self.form, self.data).url
        self.assertEqual(self.start.post(self.form, self.data).url, url)
        project = models.ServiceProject.objects.get(template_key=service_projects.SINGLE)
        args = [*self.place, project.project_uuid]
        row = project.activities.get()
        self.assertEqual(url, reverse("service_activity", args=[*args, row.activity_uuid]))
        self.assertEqual(self.start.get(reverse("service_project", args=args)).url, url)
        self.assertFalse(models.ServiceWork.objects.filter(project=project).exists())
        self.assertEqual(self.start.post(reverse("service_project_add", args=args), {"title": "More"}).status_code, 404)
        self.assertEqual(project.activities.count(), 1)
        page = self.start.get(url)
        self.assertContains(page, "Mark this activity complete")
        self.assertContains(page, "31 March 2027")
        self.assertNotContains(page, "Back to the project")
        fix = page.context["correct_url"]
        self.assertEqual(self.start.post(fix, dict(name="Label the boxes", about="Keep the lids.",
                                                   shown=self.start.get(fix).context["shown"])).url, url)
        page = self.start.get(url)
        self.assertContains(page, "Keep the lids.")
        self.assertEqual(self.start.post(url, dict(do="complete", did="Labelled.", shown=page.context["shown"])).url, url)
        self.assertContains(self.start.get(url), "Labelled.")
        self.assertEqual(self.start.post(url, dict(do="reopen")).url, url)
        self.assertContains(self.start.get(url), "What was found before")

    def test_a_completed_activity_that_is_stopped_still_shows_what_was_done(self):
        """671. Stopping a completed activity hides neither its words nor who completed it."""
        url = self.start.post(self.form, self.data).url
        self.start.post(url, dict(do="complete", did="Shelf seven.", shown=self.start.get(url).context["shown"]))
        project = models.ServiceProject.objects.get(template_key=service_projects.SINGLE)
        self.start.post(reverse("service_project_remove", args=[*self.place, project.project_uuid]), dict(do="stop", why="No."))
        for page in (self.start.get(url), self.start.get(reverse("service_circle", args=self.place))):
            self.assertContains(page, "Completed by")
            self.assertContains(page, "Stopped")
        self.assertContains(self.start.get(url), "Shelf seven.")

    def test_open_activity_goes_to_the_first_claimant(self):
        """668. An unclaimed activity can be removed, but once taken it has a single holder and can only be stopped."""
        data = dict(self.data, holder="any", description="", due="")
        self.start.post(self.form, data)
        project = models.ServiceProject.objects.get(template_key=service_projects.SINGLE)
        remove = reverse("service_project_remove", args=[*self.place, project.project_uuid])
        self.assertContains(self.start.get(remove), "Yes, remove it")
        self.assertEqual(self.start.post(remove, dict(do="remove")).status_code, 302)
        self.assertFalse(models.ServiceProject.objects.filter(pk=project.pk).exists())
        url = self.start.post(self.form, dict(data, key=uuid4())).url
        self.assertEqual(self.member.post(url, dict(do="take")).url, url)
        self.assertEqual(self.start.post(url, dict(do="take")).status_code, 409)
        project = models.ServiceProject.objects.get(template_key=service_projects.SINGLE)
        self.assertEqual(project.activities.get().holder, self.other)
        self.member.post(url, dict(do="back"))
        stop = reverse("service_project_remove", args=[*self.place, project.project_uuid])
        self.assertContains(self.start.get(stop), "Yes, stop it")
        self.assertEqual(self.start.post(stop, dict(do="stop", why="Shelves replaced.")).url, url)
        self.assertContains(self.start.get(url), "Shelves replaced.")
        self.assertEqual(self.member.post(url, dict(do="take")).status_code, 409)

    def test_both_lists_keep_the_single_activity_beside_projects(self):
        """668. Both Service lists offer the same starters both buttons and link directly to one held activity."""
        org = reverse("service_org", args=self.place[:1])
        circle = reverse("service_circle", args=self.place)
        where = reverse("service_activity_where", args=self.place[:1])
        service_projects.start_plain(self.circle, self.me, key=uuid4(), name="Catalogue the photographs",
                                     description="", leader=self.me, due_at=None, activities=["Scan", "File"])
        url = self.start.post(self.form, self.data).url
        choose = self.start.get(where)
        if choose.status_code == 302:
            self.assertEqual(choose.url, self.form)
        else:
            self.assertContains(choose, self.form)
        for listing, new in ((org, where), (circle, self.form)):
            page = self.start.get(listing)
            self.assertContains(page, "New Service Project")
            self.assertContains(page, "New Service Activity")
            self.assertContains(page, new)
            self.assertContains(page, url)
            self.assertContains(page, "Label the archive boxes")
            self.assertContains(page, "Held by")
            self.assertContains(page, "In progress")
            self.assertContains(page, "0 of 2 activities complete")
            self.assertNotContains(page, "0 of 1 activity complete")
            reader = self.member.get(listing)
            self.assertNotContains(reader, "New Service Project")
            self.assertNotContains(reader, "New Service Activity")

    def test_a_handoff_waits_until_opened_and_a_decline_goes_to_the_giver(self):
        """668. Home follows each assignment once while You keeps the activity until completion and a decline tells its giver."""
        from core import home_notices, my_service
        from src.intevia.services.clock import database_now

        url = self.start.post(self.form, dict(self.data, holder=self.other.pk)).url
        home, tab = reverse("shell"), reverse("f0-you") + "?tab=service"
        gift, = my_service.waiting(self.other, database_now())
        opening = reverse("open_given", args=[gift["gift"]])
        self.assertContains(self.member.get(home), opening)
        self.assertEqual(self.member.post(opening).url, url)
        self.assertNotContains(self.member.get(home), opening)
        work = self.member.get(tab).context["work"]
        self.assertEqual((work["projects"]["total"], work["activities"]["total"]), (0, 1))
        self.assertContains(self.member.get(url), "You have been given this work")
        self.assertEqual(self.member.post(url, dict(do="back")).url, url)
        note, = home_notices.read(self.me)
        self.assertEqual(note["url"], url)
        self.assertContains(self.start.get(home), "Work was put back")
        self.assertEqual(self.start.post(reverse("open_notice", args=[note["notice"]])).url, url)
        self.assertFalse(home_notices.read(self.me))
        self.assertEqual(self.start.post(url, dict(do="hand", to=self.other.pk)).url, url)
        again, = my_service.waiting(self.other, database_now())
        self.assertNotEqual(again["gift"], gift["gift"])
        self.assertEqual(self.member.post(opening).url, home)
        self.assertEqual(self.member.post(url, dict(do="begin")).url, url)
        self.assertContains(self.member.get(tab), self.data["name"])
        self.assertEqual(self.member.post(url, dict(do="complete", did="Done",
                                                   shown=self.member.get(url).context["shown"])).url, url)
        self.assertNotContains(self.member.get(tab), self.data["name"])
        self.assertContains(self.member.get(tab + "&show=completed"), self.data["name"])
