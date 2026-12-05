"""Witness Board authority across vacancy, voted handover and return of seat work."""

from uuid import UUID, uuid4

from django.db import connection
from django.test import TransactionTestCase

from core import models
from src.intevia.services import committees, elections
from src.intevia.services import service_activity_service as actions
from src.intevia.services.service_work_scope import Body, WorkScope
from tests import committee_support as votes
from tests import service_work_support as work
from tests import test_election_mandates as mandates


class BoardWorkTests(work.WorkChecks, TransactionTestCase):
    topic = mandates.ElectionMandateTests.topic

    def activate_board(self, owner, founder, activation_probe=None):
        return mandates.ElectionMandateTests.activate_board(
            self, owner, founder, activation_probe=activation_probe, appoint_chair=self.with_chair,
        )

    def seat_board(self, *, with_chair=True, notice=False):
        self.with_chair = with_chair

        def remember_article(owner, issuer, binding, version):
            self.article = {"binding_uuid": binding, "version_id": version}

        fields = {}
        if notice:
            fields["resignations"] = {
                "Trustee notice": {"place": "trustee-2", "effect": "ON_NOTICE"},
            }
        self.owner, self.general, self.board, self.voters = votes.formation_board(
            self, offering="COMPLIMENTARY_BETA", seats=4 if notice else 3,
            after_article=remember_article, charter_fields=fields,
        )
        self.founder, self.coordinator, self.worker = self.voters[:3]
        self.scope = WorkScope(self.owner.organism_id, Body.BOARD, self.board["circle_uuid"])

    def delegate(self, *, notice=False):
        self.seat_board(notice=notice)
        self.chair = self.coordinator
        document, version = votes.first_version(
            self.founder, {"committee_work": {"return_to": "CHAIR"}},
        )
        policy = votes.instrument(self.owner, document, version)
        votes.decide_instrument(self, self.board, policy, self.voters)
        self.seat = models.CircleParticipation.objects.get(
            circle__circle_uuid=self.scope.circle, membership__identity=self.worker,
        )
        self.activity = self.assigned(
            self.scope, self.chair, self.chair, basis=str(policy["spec"]["proposal"]),
            place=str(self.seat.participation_uuid),
        )
        target = {"seat": self.seat.seat_id}

        def decide(act, **fields):
            motion = committees.attachment(
                organism_uuid=self.owner.organism_id, act=act, target=target,
                activity=str(self.activity), **fields,
            )
            return votes.decide_instrument(self, self.board, motion, self.voters)["implementation"]

        first = decide("BIND_BOARD_WORK")
        self.accept = work.command(actions.AcceptServiceAssignmentCommand, self.chair, self.activity)
        self.allowed(self.scope, self.accept)
        self.delegation = decide(
            "REASSIGN_BOARD_WORK", predecessor=str(first), assignee_target=target,
            occupancy=str(self.seat.participation_uuid),
        )

    def test_vacant_chair(self):
        """P1D-11. A Board Coordinator cannot open Board work during a Chair vacancy."""
        self.seat_board(with_chair=False)
        start = work.opening(self._vacant_board_coordinator(), work.publication(self.founder))
        self.refused(self.scope, start, "A vacant Chair does not transfer management to the Coordinator.")

    def test_former_holder_replay(self):
        """P1D-12. A Board handover blocks replay by the Chair who accepted before it."""
        self.delegate()
        self.refused(self.scope, self.accept, "The Chair no longer holds this work at recording time.")

    def test_review_after_handover(self):
        """P1D-13. A Chair who handed work on may review the successor's submission on that receipt."""
        self.delegate()
        self.allowed(self.scope, work.submission(self.worker, self.activity))
        result = self.allowed(self.scope, work.review(self.chair, self.activity))
        office = models.ContextualRoleAssignment.objects.get(
            membership__living_organism=self.owner, membership__identity=self.chair,
            role_definition__code="CHAIR", circle__isnull=True,
        ).assignment_uuid.hex
        receipt = UUID(str(self.delegation)).hex
        expected = (
            f"sw1:board:{self.scope.organisation.hex}:{self.scope.circle.hex}:office:"
            f"{office}:{office}:{self.scope.circle.hex}:{receipt}:{receipt}"
        )
        row = models.ServiceActivityReview.objects.select_related("submission", "transition").get(
            transition_id=result.transition_id,
        )
        self.assertEqual(
            (row.submission.submitted_by_id, row.reviewed_by_id, row.transition.authority_reference),
            (self.worker.pk, self.chair.pk, expected),
            "The review must distinguish the actual worker from the original assignee and cite the handover.",
        )

    def test_returned_holder_cannot_review(self):
        """P1D-14. A Chair who regains custody cannot review even when another person submitted."""
        self.delegate(notice=True)
        self.allowed(self.scope, work.submission(self.worker, self.activity))
        elections.resign_board_place(
            **(self.general | {"credential": self.worker.credential}),
            participation_uuid=self.seat.participation_uuid, **self.article,
            provision="Trustee notice", request_uuid=uuid4(),
        )
        # A submitted activity can have a resolved return without a new stored receipt.
        activity = models.ServiceActivity.objects.get(activity_id=self.activity)
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT w.holder, a.membership_id = m.id
                     FROM public.cmt_worker(%s, public.intevia_clock_statement(),
                                            public.intevia_clock_statement()) w
                     JOIN public.core_contextualroleassignment a
                       ON a.id = public.cmt_board_chair(%s, public.intevia_clock_statement(),
                                                       public.intevia_clock_statement())
                     JOIN public.core_organismmembership m
                       ON m.identity_id = %s AND m.living_organism_id = %s""",
                [activity.pk, self.owner.pk, self.chair.pk, self.owner.pk],
            )
            self.assertEqual(
                cursor.fetchall(), [(self.chair.pk, True)],
                "The same person must hold the returned work and still hold the Chair for this check.",
            )
        self.refused(
            self.scope, work.review(self.chair, self.activity),
            "Even a different submitter does not make the current holder an independent reviewer.",
        )

    def _vacant_board_coordinator(self):
        # The Board is a GOVERNANCE Circle. Read its own appointment and
        # membership, independently of the order in which trustees joined.
        offices = models.ContextualRoleAssignment.objects.select_related(
            "membership__identity__credential",
        ).filter(
            circle__circle_uuid=self.scope.circle, circle__kind="GOVERNANCE",
            circle__parent_organism=self.owner, membership__living_organism=self.owner,
            role_definition__living_organism=self.owner, role_definition__scope="CIRCLE",
            role_definition__code="COORDINATOR", state="ACTIVE",
        )
        self.assertEqual(len(offices), 1, "The fixture needs one active Board Circle Coordinator.")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.cmt_board_chair(%s, t, t), public.cq3_board(%s, t, t) "
                "FROM (SELECT public.intevia_clock_statement() AS t) cut",
                [self.owner.pk, self.owner.pk],
            )
            chair, board = cursor.fetchone()
        self.assertEqual(board, offices[0].circle_id, "The office must belong to the current Board.")
        self.assertIsNone(chair, "The Board Chair must be vacant for this refusal.")
        return offices[0].membership.identity
