"""One activity of a Service Project (direction 138, box E3): take it, be handed it, complete it, reopen it."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_projects
from tests import cq_authority_support as board_support
from tests.test_service_projects import Tidy
from tests.test_uc1_office_page import signed_in

Done = service_projects.ActivityStatus.COMPLETE


@override_settings(ALLOWED_HOSTS=["testserver"])
class ServiceActivityTests(TransactionTestCase):
    def setUp(self):
        """A Board of three whose first trustee leads a project of three activities."""
        self.lo, _, self.people, self.circle = board_support.ordinary(3, board=True)
        self.leader, self.kit, self.devi = self.people
        template = Tidy()
        template.lead = self.leader
        service_projects.register(template)
        self.addCleanup(service_projects._templates.pop, Tidy.key, None)
        self.project = service_projects.look(self.circle)[0][0]
        self.first, self.second, self.third = self.project.activities.all()

    def address(self, row):
        return reverse("service_activity", args=[self.lo.organism_id, self.circle.circle_uuid,
                                                 self.project.project_uuid, row.activity_uuid])

    def test_a_member_takes_an_activity_and_marks_it_complete_on_its_page(self):
        """TAR-1: E3 page. Pressing Take puts the member's name on it; pressing Mark complete moves the count to 1 of 3 and the project to In progress."""
        kit = signed_in(self.kit)
        self.assertContains(kit.get(self.address(self.first)), "Take this activity")
        self.assertRedirects(kit.post(self.address(self.first), {"do": "take"}), self.address(self.first),
                             fetch_redirect_response=False)
        self.assertContains(kit.get(self.address(self.first)), "Mark this activity complete")
        self.assertEqual(kit.post(self.address(self.first), {"do": "complete", "shown": kit.get(self.address(self.first)).context["shown"]}).status_code, 302)
        self.first.refresh_from_db()
        self.project.refresh_from_db()
        self.assertEqual((self.first.status, self.first.completed_by, self.project.status),
                         (Done, self.kit, service_projects.Status.IN_PROGRESS))
        own = reverse("service_project", args=[self.lo.organism_id, self.circle.circle_uuid, self.project.project_uuid])
        self.assertContains(kit.get(own), "1 of 3")

    def test_two_people_taking_at_once_one_gets_it_and_the_other_is_told_who(self):
        """TAR-1: E3 once. Of two presses at the same moment one holds the activity; the other is refused in words that say it is held."""
        start = Barrier(2)

        def press(person):
            try:
                start.wait(timeout=15)
                service_projects.take(models.ServiceProjectActivity.objects.get(pk=self.first.pk), person)
                return ""
            except service_projects.Refused as said:
                return str(said)
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            said = sorted(pool.map(press, [self.kit, self.devi]))
        self.assertEqual(said[0], "")
        self.assertTrue(said[1].endswith("holds this now."), said[1])
        self.first.refresh_from_db()
        self.assertIn(self.first.holder, (self.kit, self.devi))

    def test_only_the_holder_changes_it_and_only_the_leader_hands_it_on(self):
        """TAR-1: E3 holder. Another member cannot complete what Kit holds, nor hand it on; the leader hands it to Devi, who then can."""
        service_projects.take(self.first, self.kit)
        with self.assertRaises(service_projects.Refused):
            service_projects.complete(self.first, self.devi, {})
        with self.assertRaises(service_projects.Refused):
            service_projects.hand(self.first, self.devi, self.devi)
        service_projects.hand(self.first, self.devi, self.leader)
        service_projects.complete(self.first, self.devi, {"note": "done"})
        self.first.refresh_from_db()
        self.assertEqual((self.first.holder, self.first.status), (self.devi, Done))

    def test_a_reopened_activity_keeps_what_was_found_and_the_project_follows(self):
        """TAR-1: E3 reopen. With every activity complete the project is Complete; the leader reopens one, its earlier answers are kept, and the project is In progress again."""
        for row in (self.first, self.second, self.third):
            service_projects.take(row, self.kit)
            service_projects.complete(row, self.kit, {"note": row.title})
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, service_projects.Status.COMPLETE)
        with self.assertRaises(service_projects.Refused):
            service_projects.reopen(self.second, self.kit)
        service_projects.reopen(self.second, self.leader)
        self.second.refresh_from_db()
        self.project.refresh_from_db()
        self.assertEqual(self.second.earlier[0]["answers"], {"note": "Clean"})
        self.assertEqual((self.second.status, self.second.answers, self.project.status),
                         (service_projects.ActivityStatus.IN_PROGRESS, {"note": "Clean"}, service_projects.Status.IN_PROGRESS))
