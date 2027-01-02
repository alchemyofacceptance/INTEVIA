"""Direction 860: a vote that INTEVIA worded itself is no practice decision of the learner's."""
import json
from dataclasses import replace
from functools import partial
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings

from core import demonstration as demo
from core import models, service_projects
from core import service_project_review as review
from core.demo_steps import steps_for
from src.intevia.services import cq, cq_reads, discussion
from tests import election_support
from tests.test_service_project_review import law
from tests.test_service_review_vote import VoteFixture
from tests.test_uc1_office_page import signed_in


def self_proposes(native, lo, founder, member, role, *, self_proposed):
    """The founder proposes themself for the Chair, which is their own consent."""
    return native(lo, founder, member, role, self_proposed=True)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ReviewIsNoPracticeDecisionTests(VoteFixture, TransactionTestCase):
    chair_at = 0

    def setUp(self):
        """A demonstration whose founder is the Chair, with two made-up trustees."""
        service = law.formation.OrganismFormationService
        native = service.found_living_organism

        def made_up(lo):
            people = demo.create_people(lo, lo.founder_identity, 2)
            person = people[models.OrganismMembership.objects.filter(living_organism=lo).count() - 1]
            demo.admit(lo, lo.founder_identity, person)
            return person
        with patch.object(service, "found_living_organism", lambda svc, cmd: native(svc, replace(cmd, demonstration=True))), \
                patch.object(law, "add_member", made_up), \
                patch.object(election_support, "office_proposal", partial(self_proposes, election_support.office_proposal)):
            super().setUp()

    def press(self, person, thread, operation, args):
        key, board = uuid4(), discussion._board_id(self.lo.organism_id, self.board.circle_uuid)
        with transaction.atomic(), connection.cursor() as cursor:
            demo.attribute(self.founder, person, self.lo.pk, board, thread, key, operation)
            cursor.execute("SELECT public.cq_execute(%s,%s,%s,%s,%s,%s::jsonb,%s,%s,public.intevia_clock_statement())",
                           [self.lo.organism_id, board, thread, operation, key, json.dumps(args, default=str), person.pk, person.access_epoch])

    def decide(self, thread, choice):
        journey = self.place | {"thread_uuid": thread}
        version = cq.phase(**journey)["version"]
        cq.mark_prepared(**journey, request_uuid=uuid4())
        if cq.phase(**journey)["phase"] == "CLARITY":
            for person in self.people[1:]:
                self.press(person, thread, "CONFIRM", {"version": version})
        ballot = cq_reads.vote_status(**journey)["ballot"]
        cq.answer(**journey, request_uuid=uuid4(), ballot_uuid=ballot, choice=choice)
        for person in self.people[1:]:
            self.press(person, thread, "ANSWER", {"ballot": ballot, "choice": choice})
        cq.catch_up(credential=self.founder.credential)

    def test_the_closing_vote_of_the_constitutions_review_gives_no_decision_step(self):
        """INTEVIA writes the words of the review's vote. Lost and then carried, it gives neither of the two decision steps."""
        for row in self.rows:
            service_projects.take(row, self.founder)
            service_projects.complete(row, self.founder, {"looked": True, "clauses": {}, "left_out_right": True, "reason": ""})
        for number, choice in enumerate(("NOT_QUALIFIED", "QUALIFIED"), start=1):
            self.assertEqual(signed_in(self.founder).post(self.send).status_code, 302)
            self.decide(review._thread(self.project, number), choice)
        self.assertTrue(review.latest(self.project)["result"]["carried"])
        found = steps_for(self.founder)
        self.assertIsNotNone(found["started"])
        self.assertEqual((found["decision_lost"], found["decision_carried"]), (None, None))
