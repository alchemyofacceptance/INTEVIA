"""The Board's review of an imported constitution begins (direction 135, box R1)."""

from datetime import date
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation, models, service_project_review as review, service_projects
from core.founding import constitution_words
from src.intevia.services import law_acts, library_policy
from src.intevia.services.clock import database_now
from tests import cq_authority_support as board_support
from tests import test_law_acts as law
from tests.test_uc1_office_page import signed_in


WORDS = {"2": "2.1 The objects are the relief of need in Elm Road.\n2.2 The trustees may raise funds for those objects."}


class ReviewFixture:
    def setUp(self):
        """A Board of three with no Chair, and an approved copy of the constitution whose words are on the record.

        The founder approves and enters the copy while alone on the Board, as at Birth, so that the Coordinator's
        route is open. The other two trustees are seated afterwards (direction 153, from Alpha-9's run). The
        smallest Board stays at three, and the words entered are the copy's own (direction 167).
        """
        self.lo, self.founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=())
        self.scope = {"credential": self.founder.credential, "organism_uuid": self.lo.organism_id}
        self.board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        now = database_now()
        kept = models.ConstitutionFile.objects.create(living_organism=self.lo, sha256="0" * 64, name="our-constitution.pdf",
                                                      kind="pdf", size=1, content=b"%", added_at=now,
                                                      added_by=self.founder)
        copy = models.ConstitutionImport.objects.create(
            living_organism=self.lo, file=kept, jurisdiction="ENGLAND_AND_WALES", title="Our constitution",
            read_at=now, approved_at=now, approved_by=self.founder)
        for position, (number, heading, left_out) in enumerate(
                [("1", "Name", ""), ("2", "Objects", ""), ("3", "A page of signatures", "Not part of the rules.")], start=1):
            models.ConstitutionClause.objects.create(reading=copy, position=position, number=number, heading=heading,
                                                     words=WORDS.get(number, "The words."), checked=True,
                                                     left_out_note=left_out)
        # The same three acts by which Birth records the copy's words as the constitution.
        made = constitution_words.names(self.lo.organism_id)
        version = library_policy.draft_own_document(
            **self.scope, route="COORDINATOR_ROUTE", request_uuid=made["draft"], resource_reference=made["reference"],
            content=constitution_words.wording(copy), agreed_by="MEMBERS", agreed_on=date(2019, 5, 1))
        library_policy.publish_policy(**self.scope, route="COORDINATOR_ROUTE", version_id=version.pk,
                                      request_uuid=made["publication"])
        receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
            credential=self.scope["credential"], idempotency_key=made["adoption"].hex,
            request_reference="law:" + made["adoption"].hex,
            proposal=law_acts.LawProposal(organism=self.lo.organism_id, resource=made["reference"],
                                          proposal=made["binding"], law_class="ARTICLE", operation="ADOPT",
                                          intent="ADOPT", version=1)))
        self.assertEqual(receipt.status, "ADOPT")
        self.people = [self.founder, *(board_support.seat_trustee(self.lo, self.founder, self.board, number)
                                       for number in (1, 2))]
        self.page = reverse("service_circle", args=[self.lo.organism_id, self.board.circle_uuid])

    def seat_a_chair(self):
        board_support.appoint_board_chairs(self.lo, self.founder, self.people[1])


@override_settings(ALLOWED_HOSTS=["testserver"])
class ConstitutionReviewBeginsTests(ReviewFixture, TransactionTestCase):

    def test_the_review_waits_for_a_chair_and_then_appears_with_one_activity_an_article(self):
        """TAR-1: R1 start. With no Chair a trustee reads what the review waits for; once a Chair holds the office it is there, an article an activity, a left-out clause included."""
        trustee = signed_in(self.people[2])
        self.assertContains(trustee.get(self.page), review.WAITS_FOR_A_CHAIR)
        self.assertEqual(models.ServiceProject.objects.count(), 0)
        self.seat_a_chair()
        listed = trustee.get(self.page)
        self.assertContains(listed, "Review the imported constitution")
        self.assertContains(listed, "0 of 3 articles complete")
        self.assertContains(listed, ", Chair")
        project = models.ServiceProject.objects.get()
        self.assertEqual(list(project.activities.values_list("title", flat=True)), ["Article 1: Name", "Article 2: Objects",
                                                                                 "Article 3: A page of signatures (left out of the copy)"])
        self.assertEqual(service_projects.leader(project), self.people[1])
        chair = signed_in(self.people[1])
        home = reverse("shell")
        line = "You have been given this work to lead: Review the imported constitution"
        self.assertContains(chair.get(home), line)
        self.assertNotContains(trustee.get(home), line)
        card, = chair.get(reverse("f0-you") + "?tab=service").context["work"]["projects"]["rows"]
        self.assertRedirects(chair.post(reverse("open_given", args=[card["gift"]])), card["url"])
        self.assertNotContains(chair.get(home), line)
        service_projects.hand(project.activities.first(), self.people[2], self.people[1])
        self.assertContains(trustee.get(home), "You have been given this work: Article 1: Name")

    def test_only_trustees_see_the_review(self):
        """TAR-1: R1 trustees. A member with no place on the Board is shown neither the review nor what it waits for, and cannot open it."""
        member = signed_in(law.add_member(self.lo))
        self.assertNotContains(member.get(self.page), review.WAITS_FOR_A_CHAIR)
        self.seat_a_chair()
        signed_in(self.people[2]).get(self.page)
        project = models.ServiceProject.objects.get()
        self.assertNotContains(member.get(self.page), "Review the imported constitution")
        own = reverse("service_project", args=[self.lo.organism_id, self.board.circle_uuid, project.project_uuid])
        self.assertEqual(member.get(own).status_code, 404)
        self.assertEqual(signed_in(self.people[2]).get(own).status_code, 200)

    def test_a_board_that_has_already_confirmed_its_constitution_gets_no_review(self):
        """TAR-1: R1 ruling WC5. Where the Board's simpler vote has confirmed the entry, no review starts and nothing is said to be waiting."""
        self.seat_a_chair()
        confirmed = {"asked": database_now(), "result": {"carried": True, "at": database_now().isoformat()}}
        with patch.object(board_confirmation, "_asked_in", return_value=confirmed):
            self.assertEqual(service_projects.look(self.board), ([], []))
        self.assertEqual(models.ServiceProject.objects.count(), 0)
