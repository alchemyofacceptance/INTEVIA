from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import models, service_projects
from tests import test_education_curriculum as curriculum
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_uc1_office_page import signed_in
from tests.test_uc1_record_names import form_generic


@override_settings(ALLOWED_HOSTS=["testserver"])
class ManyCirclePagesTests(TransactionTestCase):
    def start(self):
        self.lo, self.founder = ordinary_birth(offering_choice="COMPLIMENTARY_BETA")
        self.reader = add_member(self.lo)
        self.client = signed_in(self.reader)

    def extend(self, size, *, projects=False):
        current = models.Circle.objects.filter(parent_organism=self.lo).count()
        for number in range(current, size):
            receipt = form_generic(self.lo, self.founder, "Study circle " + str(number), short_label="Study-" + str(number))
            circle = models.Circle.objects.get(circle_uuid=receipt.circle_uuid)
            if projects:
                service_projects.start_plain(
                    circle, self.founder, key=uuid4(), name="Shared work",
                    description="A piece of work", leader=self.founder,
                    due_at=None, activities=("First activity", "Second activity"))
        self.assertEqual(models.Circle.objects.filter(parent_organism=self.lo).count(), size)

    def read(self, name):
        address = reverse(name, args=[self.lo.organism_id])
        self.assertEqual(self.client.get(address).status_code, 200)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(address)
        self.assertEqual(response.status_code, 200)
        return response, len(queries)

    def test_education_query_count_for_member_with_three_and_thirty_circles(self):
        """D607: Education uses the same query count at 3 and 30 Circles for a member with no Circle place."""
        self.start()
        owner = curriculum.circle(self.lo, self.founder)
        curriculum.grant(self.lo, self.founder, owner)
        curriculum.placed_course(self.lo, self.founder, owner)
        self.extend(3)
        self.assertFalse(models.CircleParticipation.objects.filter(membership__identity=self.reader).exists())
        first, small = self.read("education_org")
        self.assertContains(first, "No courses to show here")
        self.extend(30)
        last, large = self.read("education_org")
        self.assertContains(last, "No courses to show here")
        self.assertEqual(small, large)

    def test_service_query_count_with_plain_projects_at_three_and_thirty_circles(self):
        """D607: Service uses the same query count at 3 and 30 Circles with plain projects in the added Circles."""
        self.start()
        self.extend(3, projects=True)
        first, small = self.read("service_org")
        self.assertContains(first, "Shared work", count=models.ServiceProject.objects.filter(living_organism=self.lo, name="Shared work").count())
        self.extend(30, projects=True)
        last, large = self.read("service_org")
        self.assertContains(last, "Shared work", count=models.ServiceProject.objects.filter(living_organism=self.lo, name="Shared work").count())
        self.assertEqual(small, large)

    def test_private_draft_is_visible_only_to_a_member_with_a_place(self):
        """D612: A private draft's title and reference stay absent for a member with no place in its Circle."""
        from src.intevia.services.education_circle_authority import Scope
        from src.intevia.services.education_draft_reads import read_many_drafts

        self.start()
        owner = curriculum.circle(self.lo, self.founder)
        curriculum.grant(self.lo, self.founder, owner)
        placement, version = curriculum.placed_course(self.lo, self.founder, owner)
        version = curriculum.append_definition(self.founder, placement, version)
        address = reverse("education_org", args=[self.lo.organism_id])
        self.assertFalse(models.CircleParticipation.objects.filter(
            circle=owner, membership__identity=self.reader).exists())
        found = signed_in(self.founder).get(address)
        self.assertContains(found, version.course_name)
        self.assertContains(found, str(version.course.course_id))
        hidden = self.client.get(address)
        self.assertNotContains(hidden, version.course_name)
        self.assertNotContains(hidden, str(version.course.course_id))
        scope = Scope(self.reader.credential, self.reader.identity_id, self.reader.access_epoch,
                      self.lo.organism_id, owner.circle_uuid)
        self.assertEqual(read_many_drafts([scope]), {})

    def test_coordinator_home_query_count_at_three_and_six_circles(self):
        """D639: Coordinator Home reads the same number of queries at three and six Circles with real join requests."""
        from src.intevia.services import circle_commands
        from tests.circle_reason_support import REASON

        self.start()
        self.client = signed_in(self.founder)
        membership = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.reader)
        address = reverse("shell")
        counts = []
        asked = set()
        for size in (3, 6):
            self.extend(size)
            for circle in models.Circle.objects.filter(parent_organism=self.lo, kind="GENERIC").order_by("pk"):
                if circle.pk not in asked:
                    key = uuid4()
                    circle_commands.request_place(
                        credential=self.reader.credential, organism_uuid=self.lo.organism_id,
                        circle_uuid=circle.circle_uuid, membership_uuid=membership.membership_uuid,
                        request_uuid=key, consent=f"circle-application:{key}", join_message=REASON)
                    asked.add(circle.pk)
            self.assertEqual(len(asked), size)
            self.assertEqual(self.client.get(address).status_code, 200)
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(address)
            self.assertContains(response, f'aria-label="Requests to join a Circle, {size}"')
            self.assertNotContains(response, "We could not check everything that waits in your Circles just now.")
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])

    def test_service_candidate_query_count_at_three_and_six_circles(self):
        """D648: Service's starter and place readers use the same query count at three and six Circles."""
        from tests import committee_support

        self.start()
        counts = []
        for size in (3, 6):
            self.extend(size)
            circles = list(models.Circle.objects.filter(parent_organism=self.lo, kind="GENERIC").order_by("pk"))
            if size == 3:
                committee_support.join({"credential": self.founder.credential,
                                        "organism_uuid": self.lo.organism_id}, circles[0], self.reader)
            self.assertEqual(len(circles), size)
            founder = {(circle.pk, self.founder.pk) for circle in circles}
            reader = {(circle.pk, self.reader.pk) for circle in circles}
            with CaptureQueriesContext(connection) as queries:
                placed = service_projects._placed_pairs(founder | reader)
                starters = service_projects._generic_starters(circles, None)
                founder_can_start = service_projects.may_start_any(circles, self.founder)
                reader_can_start = service_projects.may_start_any(circles, self.reader)
            self.assertEqual(placed, founder | {(circles[0].pk, self.reader.pk)})
            self.assertEqual(dict(starters), {key: [person] for key, person in founder})
            self.assertTrue(founder_can_start)
            self.assertFalse(reader_can_start)
            counts.append(len(queries))
        self.assertEqual(counts, [4, 4])

    def test_education_admission_query_count_at_three_and_six_circles(self):
        """D648: Education's admission and delivery readers use the same query count at three and six Circles."""
        from src.intevia.services.clock import database_now
        from src.intevia.services.education_draft_reads import _admissions
        from src.intevia.services.education_grant import deliveries
        from tests import committee_support

        self.start()
        references = {}
        counts = []
        for size in (3, 6):
            self.extend(size)
            circles = list(models.Circle.objects.filter(parent_organism=self.lo, kind="GENERIC").order_by("pk"))
            self.assertEqual(len(circles), size)
            for circle in circles:
                if circle.pk not in references:
                    references[circle.pk] = curriculum.grant(self.lo, self.founder, circle)
            if size == 3:
                committee_support.join({"credential": self.founder.credential,
                                        "organism_uuid": self.lo.organism_id}, circles[0], self.reader)
            founder_places = dict(models.CircleParticipation.objects.filter(
                circle__in=circles, membership__identity=self.founder).values_list("circle_id", "participation_uuid"))
            reader_places = dict(models.CircleParticipation.objects.filter(
                circle__in=circles, membership__identity=self.reader).values_list("circle_id", "participation_uuid"))
            at = database_now()
            with CaptureQueriesContext(connection) as queries:
                founder = _admissions(self.lo, self.founder, circles)
                member = _admissions(self.lo, self.reader, circles)
                bindings = deliveries(self.lo, circles, at)
            self.assertEqual(len(founder_places), size)
            self.assertEqual(set(reader_places), {circles[0].pk})
            self.assertEqual(founder, {pk: (place, True) for pk, place in founder_places.items()})
            self.assertEqual(member, {pk: (place, True) for pk, place in reader_places.items()})
            self.assertEqual({pk: binding.reference for pk, binding in bindings.items()}, references)
            counts.append(len(queries))
        self.assertEqual(counts, [12, 12])
