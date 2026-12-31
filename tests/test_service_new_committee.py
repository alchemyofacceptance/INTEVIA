"""New Service Project in a committee (direction 146, box 2; ruling WH2): SERVICE's own rule decides who may start one."""

from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core import models, service_projects
from tests import committee_support as committees
from tests import test_election_mandates as mandates
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class CommitteeServiceProjectTests(TransactionTestCase):
    topic = mandates.ElectionMandateTests.topic
    activate_board = mandates.ElectionMandateTests.activate_board

    def setUp(self):
        """A committee the Board has formed, with its Chair and two more members: main's own fixture for committee work."""
        owner, general, board, self.voters = committees.formation_board(self, offering="FREE")
        self.chair = self.voters[0]
        self.committee = mandates.ElectionMandateTests.committee(self, general)
        for person in self.voters[1:]:
            committees.join(general, self.committee, person)
        rule = {"committee_work": {"return_to": "CHAIR"}}
        forming, _ = committees.mandate(
            owner, self.chair, self.committee, "1", kind="AD_HOC", task="Prepare a reading list",
            completion_body="GOVERNANCE", terms=rule, policy_fields=rule, publisher=committees.first_version)
        committees.decide_instrument(self, board, forming, self.voters)
        place = [owner.organism_id, self.committee.circle_uuid]
        self.list, self.form = reverse("service_circle", args=place), reverse("service_new", args=place)

    def test_the_committees_chair_starts_a_project_and_another_member_sees_no_button(self):
        """TAR-1: WH2 committee. The Chair of a live committee has the button and the form makes a project; a member who is not its Chair has neither."""
        chair, member = signed_in(self.chair), signed_in(self.voters[1])
        self.assertContains(chair.get(self.list), "New Service Project")
        self.assertNotContains(member.get(self.list), "New Service Project")
        self.assertEqual(member.get(self.form).status_code, 404)
        sent = chair.post(self.form, {"key": str(uuid4()), "name": "Read the candidates' statements",
                                      "description": "Each member reads three.", "leader": str(self.chair.pk),
                                      "activities": "Statements one to three"})
        self.assertEqual(sent.status_code, 302)
        project = models.ServiceProject.objects.get()
        self.assertEqual((project.circle, project.leader, project.template_key),
                         (self.committee, self.chair, service_projects.PLAIN))
        service_projects.take(project.activities.get(), self.voters[1])

    def test_only_the_chair_can_start_work_in_a_mandated_circle_from_the_organisation(self):
        """D612: The organisation's batched starter check and the creation endpoint admit only the mandated Circle's Chair."""
        chair, member = signed_in(self.chair), signed_in(self.voters[1])
        owner = self.committee.parent_organism
        picker = reverse("service_new_where", args=[owner.organism_id])
        self.assertTrue(service_projects.may_start_any([self.committee], self.chair))
        self.assertFalse(service_projects.may_start_any([self.committee], self.voters[1]))
        for client, allowed in ((chair, True), (member, False)):
            response = client.get(picker)
            if response.status_code == 302:
                self.assertEqual(response["Location"] == self.form, allowed)
            elif response.status_code == 200:
                if allowed:
                    self.assertContains(response, self.form)
                else:
                    self.assertNotContains(response, self.form)
            else:
                self.assertFalse(allowed)
                self.assertEqual(response.status_code, 404)
        data = {"key": str(uuid4()), "name": "Mandated reading list",
                "description": "Read the proposed list.", "leader": str(self.chair.pk),
                "activities": "Read the list"}
        before = models.ServiceProject.objects.filter(circle=self.committee).count()
        self.assertEqual(member.post(self.form, data).status_code, 404)
        self.assertEqual(models.ServiceProject.objects.filter(circle=self.committee).count(), before)
        self.assertEqual(chair.post(self.form, data).status_code, 302)
        self.assertEqual(models.ServiceProject.objects.filter(circle=self.committee).count(), before + 1)

    def test_nobody_has_the_button_in_the_application_circle(self):
        """TAR-1: WL2, WL3. The Application Circle has no button, because an application is a CSA and not a project. In Finance and Operations a member who is not the Circle Coordinator has none either."""
        for kind in ("APPLICATION", "FINANCE", "OPERATIONS"):
            self.assertFalse(service_projects.may_start(models.Circle(kind=kind, parent_organism_id=self.committee.parent_organism_id),
                                                        self.chair), kind)


@override_settings(ALLOWED_HOSTS=["testserver"])
class FinanceCoordinatorStartsAProjectTests(TransactionTestCase):
    def test_a_finance_coordinator_opens_new_service_project_and_starts_one(self):
        """TAR-1: WL2, direction 167. The Finance Circle's Coordinator is shown the button and the form, and the project they start is listed; a member who has only applied to the Circle is told the form is not there."""
        from tests.test_special_circle_join import journey
        lo, coordinator, circle, applicant, _ = journey("FINANCE")
        coordinates = [lo.organism_id, circle.circle_uuid]
        listing, form = reverse("service_circle", args=coordinates), reverse("service_new", args=coordinates)
        officer = signed_in(coordinator)
        self.assertContains(officer.get(listing), "New Service Project")
        self.assertContains(officer.get(form), "Start this Service Project")
        sent = officer.post(form, {"key": str(uuid4()), "name": "Close the year's accounts",
                                   "description": "The year's books are closed and reported to the Board.",
                                   "leader": str(coordinator.pk), "activities": "Reconcile the bank\nDraft the report"})
        self.assertEqual(sent.status_code, 302, sent.content[:300])
        project = models.ServiceProject.objects.get(circle__circle_uuid=circle.circle_uuid)
        self.assertEqual((project.created_by, project.activities.count()), (coordinator, 2))
        self.assertContains(officer.get(listing), escape("Close the year's accounts"))
        self.assertEqual(signed_in(applicant).get(form).status_code, 404)
