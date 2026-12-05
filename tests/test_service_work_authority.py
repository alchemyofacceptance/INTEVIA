"""Witness recorded authority, replay and separation on the ordinary product route."""

from uuid import uuid4

from django.test import TransactionTestCase

from core import models
from src.intevia.services import service_activity_service as actions
from src.intevia.services import service_authority as contract
from src.intevia.services.service_work_scope import Body, WorkScope
from tests import committee_support
from tests import service_work_support as work
from tests import test_election_mandates as mandates
from tests import test_law_acts as law


class OrdinaryWorkTests(work.WorkChecks, TransactionTestCase):
    def setUp(self):
        self.owner, self.officer = law.ordinary_birth()
        self.scope = WorkScope(self.owner.organism_id, Body.ORGANISATION)

    def form_circle(self):
        general = {"organism_uuid": self.owner.organism_id, "credential": self.officer.credential}
        circle = mandates.ElectionMandateTests.committee(self, general)
        return general, circle, WorkScope(self.owner.organism_id, Body.CIRCLE, circle.circle_uuid)

    def test_recorded_opening(self):
        """P1D-01. The opening and its evidence cite the officer's actual appointment and decision."""
        actor = self.officer
        member = models.OrganismMembership.objects.get(living_organism=self.owner, identity=actor)
        office = models.ContextualRoleAssignment.objects.get(
            membership=member, circle__isnull=True,
            role_definition__scope="LIVING_ORGANISM", role_definition__code="COORDINATOR",
        )
        start = work.opening(actor, work.publication(actor))
        result = self.allowed(self.scope, start)
        activity = models.ServiceActivity.objects.get(activity_id=start.activity_id)
        event = models.ServiceActivityTransition.objects.get(activity=activity)
        evidence = models.ServiceActivityEvidenceReference.objects.get(transition=event)
        expected = (
            f"sw1:organisation:{self.owner.organism_id.hex}:-:office:"
            f"{office.assignment_uuid.hex}:{office.assignment_uuid.hex}:{member.membership_uuid.hex}"
        )
        action = contract.ServiceCommandAction.CREATE
        # Reconstruct only after the commit, from the requested target and actual office.
        decision = contract.decision_reference_for(contract.ServiceCommandAuthorityResponse(
            database_alias="default", actor_pk=actor.pk, actor_identity_id=actor.identity_id,
            actor_access_epoch=actor.access_epoch, action=action,
            target_fingerprint=actions._target_fingerprint(
                action, start.activity_id, service_version_pk=start.service_version_pk,
            ),
            request_reference=start.request_reference, idempotency_key=start.idempotency_key,
            evaluated_at=event.authority_evaluated_at, authority_reference=expected,
        ))
        self.assertEqual(
            (activity.head_transition_id, event.actor_id, event.action, event.authority_reference,
             event.authority_decision_reference, evidence.reference, evidence.authority_reference,
             result.transition_id, result.authority_reference, result.authority_decision_reference),
            (event.pk, actor.pk, action.value, expected, decision, start.activity_basis_reference,
             expected, event.pk, expected, decision),
            "The opening, evidence and returned receipt must identify the same authorised decision.",
        )

    def test_private_refusal(self):
        """P1D-02. An active member without office gets a private refusal and leaves no opening."""
        member = law.add_member(self.owner)
        start = work.opening(member, work.publication(self.officer))
        self.refused(self.scope, start, "Membership alone must not open organisation work.")

    def test_identical_replay(self):
        """P1D-03. Retrying an opening after assignment returns its original record exactly once."""
        start = work.opening(self.officer, work.publication(self.officer))
        first = self.allowed(self.scope, start)
        worker = law.add_member(self.owner)
        self.allowed(self.scope, work.offer(self.officer, start.activity_id, worker))
        before = work.records()
        repeated = self.allowed(self.scope, start)
        self.assertEqual(
            repeated, first,
            "A retry must return the first decision and its evidence even after the work moved on.",
        )
        self.unchanged(before, "Retrying the same opening must not add or rewrite a record.")

    def test_revoked_replay(self):
        """P1D-04. The original opener cannot recover a Circle receipt after losing the office."""
        general, circle, scope = self.form_circle()
        start = work.opening(self.officer, work.publication(self.officer))
        self.allowed(scope, start)
        successor = law.add_member(self.owner)
        mandates.ElectionMandateTests.hand_over_committee_office(
            self, self.owner, general, circle, self.officer, successor,
        )
        self.refused(scope, start, "The former Circle Coordinator cannot rely on an old grant.")

    def test_wrong_scope(self):
        """P1D-05. A second valid office cannot move an activity out of its recorded scope."""
        _, _, local = self.form_circle()
        start = work.opening(self.officer, work.publication(self.officer))
        self.allowed(self.scope, start)
        cancel = work.command(
            actions.CancelServiceActivityCommand, self.officer, start.activity_id,
            cancellation_basis_reference=uuid4().hex,
        )
        self.refused(local, cancel, "The Circle cannot cancel the organisation's activity.")
        self.allowed(self.scope, cancel)

    def test_circle_recipient(self):
        """P1D-06. An organisation member needs a place in the offering Circle to receive its work."""
        general, circle, local = self.form_circle()
        worker = law.add_member(self.owner)
        start = work.opening(self.officer, work.publication(self.officer))
        self.allowed(local, start)
        self.refused(
            local, work.offer(self.officer, start.activity_id, worker),
            "The proposed worker is outside this Circle.",
        )
        committee_support.join(general, circle, worker)
        self.allowed(local, work.offer(self.officer, start.activity_id, worker))

    def test_self_review(self):
        """P1D-07. The officer who performed the work cannot approve their own submission."""
        actor = self.officer
        activity = self.assigned(self.scope, actor, actor)
        self.allowed(self.scope, work.command(actions.AcceptServiceAssignmentCommand, actor, activity))
        self.allowed(self.scope, work.submission(actor, activity))
        self.refused(self.scope, work.review(actor, activity), "Self-review must leave the work submitted.")

    def test_independent_reviewer_can_complete(self):
        """P1D-08. The independent reviewer may complete the same work under their own authority."""
        officer = self.officer
        worker = law.add_member(self.owner)
        activity = self.assigned(self.scope, officer, worker)
        self.allowed(self.scope, work.command(actions.AcceptServiceAssignmentCommand, worker, activity))
        self.allowed(self.scope, work.submission(worker, activity))
        checked = self.allowed(self.scope, work.review(officer, activity))
        closed = self.allowed(self.scope, work.command(
            actions.CompleteServiceActivityCommand, officer, activity,
            completion_record_reference=uuid4().hex,
        ))
        row = models.ServiceActivityReview.objects.select_related("submission").get(
            transition_id=checked.transition_id,
        )
        end = models.ServiceActivityTransition.objects.get(pk=closed.transition_id)
        self.assertEqual(
            (row.submission.submitted_by_id, row.reviewed_by_id, end.actor_id,
             end.activity_id, end.previous_transition_id, end.to_state, end.authority_reference),
            (worker.pk, officer.pk, officer.pk, row.submission.activity_id, checked.transition_id,
             models.ServiceActivity.State.COMPLETED, checked.authority_reference),
            "The closing act must follow this independent review and name its authorised officer.",
        )
