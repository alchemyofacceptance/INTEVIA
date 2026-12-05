"""Prove the committee assignment cannot replace custody at either required time."""

from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import InterfaceError, connection
from django.test import TransactionTestCase

from core import models
from src.intevia.services import service_activity_service as actions
from src.intevia.services import service_work_authority as authority
from src.intevia.services import service_work_entry as entry
from src.intevia.services import service_work_words as words
from src.intevia.services.service_authority import ServiceCommandNotAuthorised
from src.intevia.services.service_work_scope import Body, WorkScope, resolve_circle
from tests import committee_support as committees
from tests import service_work_support as work
from tests import test_election_mandates as mandates
from tests import test_law_acts as law


class CommitteeWorkTests(work.WorkChecks, TransactionTestCase):
    topic = mandates.ElectionMandateTests.topic
    activate_board = mandates.ElectionMandateTests.activate_board

    def setUp(self):
        owner, general, board, self.voters = committees.formation_board(self, offering="FREE")
        self.chair = self.voters[0]
        circle = mandates.ElectionMandateTests.committee(self, general)
        self.local = general | {"circle_uuid": circle.circle_uuid}
        for person in self.voters[1:]:
            committees.join(general, circle, person)
        rule = {"committee_work": {"return_to": "CHAIR"}}
        forming, _ = committees.mandate(
            owner, self.chair, circle, "1", kind="AD_HOC", task="Prepare a reading list",
            completion_body="GOVERNANCE", terms=rule, policy_fields=rule,
            publisher=committees.first_version,
        )
        committees.decide_instrument(self, board, forming, self.voters)
        self.binding = forming["spec"]["proposal"]
        self.scope = WorkScope(owner.organism_id, Body.COMMITTEE, circle.circle_uuid)
        self.activity = self.assigned(
            self.scope, self.chair, self.chair, basis=str(self.binding), place=str(self.binding),
        )

    def bind(self):
        motion = committees.step(self.local, self.binding, "BIND_WORK", activity=str(self.activity))
        return committees.decide_instrument(self, self.local, motion, self.voters)["implementation"]

    def test_offer_is_not_custody(self):
        """P1D-09. The named committee Chair can accept only on an actual binding receipt."""
        accept = actions.AcceptServiceAssignmentCommand
        self.refused(
            self.scope, work.command(accept, self.chair, self.activity),
            "An unbound offer is not proof of committee custody.",
        )
        receipt = UUID(str(self.bind())).hex
        result = self.allowed(self.scope, work.command(accept, self.chair, self.activity))
        member = models.OrganismMembership.objects.get(
            living_organism__organism_id=self.scope.organisation, identity=self.chair,
        )
        expected = (
            f"sw1:committee:{self.scope.organisation.hex}:{self.scope.circle.hex}:custody:"
            f"{receipt}:{receipt}:{UUID(str(self.binding)).hex}:{member.membership_uuid.hex}"
        )
        event = models.ServiceActivityTransition.objects.get(pk=result.transition_id)
        self.assertEqual(
            (event.authority_reference, result.authority_reference), (expected, expected),
            "Acceptance must cite the voted custody receipt at both times, not the initial offer.",
        )

    def test_later_binding_cannot_backdate_decline(self):
        """P1D-10. A later committee binding cannot authorise a decline made before it."""
        def decline():
            return work.command(
                actions.DeclineServiceAssignmentCommand, self.chair, self.activity,
                decline_basis_reference=uuid4().hex,
            )

        early = decline()
        self.bind()
        self.refused(self.scope, early, "There was no custody at the time of this decline.")
        self.allowed(self.scope, decline())

    def test_mandate_history_selects_the_route(self):
        """P3D-01. A generic Circle must use the route its mandate history requires."""
        # The committee was formed and mandated in setUp. Form a second
        # Circle in its own organisation without voting a mandate for it.
        owner, officer = law.ordinary_birth()
        general = {"organism_uuid": owner.organism_id, "credential": officer.credential}
        ordinary = mandates.ElectionMandateTests.committee(self, general)
        committee_version = models.ServiceActivity.objects.get(
            activity_id=self.activity,
        ).service_version_id
        cases = (
            ("mandated as ordinary", self.chair, committee_version, True,
             WorkScope(self.scope.organisation, Body.CIRCLE, self.scope.circle)),
            ("never mandated as committee", officer, work.publication(officer), False,
             WorkScope(owner.organism_id, Body.COMMITTEE, ordinary.circle_uuid)),
        )
        for label, actor, version, mandated, scope in cases:
            with self.subTest(route=label):
                circle = models.Circle.objects.get(
                    circle_uuid=scope.circle, parent_organism__organism_id=scope.organisation,
                )
                self.assertEqual(circle.kind, "GENERIC", "Both routes need a generic Circle.")
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT count(*) FROM public.cmt_mandates "
                        "WHERE organism_id = %s AND circle_id = %s",
                        [circle.parent_organism_id, circle.pk],
                    )
                    count, = cursor.fetchone()
                self.assertEqual(
                    count > 0, mandated, f"{label}: the Circle needs the stated mandate history.",
                )

                # Observe the real resolver. A later missing Chair or a
                # different policy refusal must not pass for the AK check.
                denied = []

                def observe(alias, selection, parent):
                    try:
                        return resolve_circle(alias, selection, parent)
                    except ServiceCommandNotAuthorised:
                        denied.append((selection, parent.pk))
                        raise

                request = work.opening(actor, version)
                with patch.object(authority, "resolve_circle", new=observe):
                    self.refused(scope, request, f"{label}: the wrong route must refuse privately.")
                self.assertEqual(
                    denied, [(scope, circle.parent_organism_id)],
                    f"{label}: the scope check itself must refuse before any later policy check.",
                )

    def test_writer_interface_error_is_uncertain(self):
        """P3D-02. A lost writer connection gives only the uncertain refusal."""
        request = work.command(actions.AcceptServiceAssignmentCommand, self.chair, self.activity)
        before = work.records()
        # The entry captures the outer writer method at import time.
        # Raise inside that method's atomic block, without losing the session.
        with patch.object(
            actions.ServiceActivityService, "_execute_accept",
            side_effect=InterfaceError("simulated writer disconnect"),
        ) as execute:
            with self.assertRaises(
                entry.ServiceWorkRefused, msg="A lost connection must not report success.",
            ) as caught:
                try:
                    entry.perform_service_work(scope=self.scope, command=request)
                except InterfaceError:
                    self.fail("The writer's connection error escaped instead of a safe refusal.")
        self.assertEqual(execute.call_count, 1, "The request must reach the writer exactly once.")
        self.assertEqual(
            str(caught.exception), words.UNCERTAIN,
            "A lost connection cannot tell the person whether the change was saved.",
        )
        self.assertIsNone(
            caught.exception.__context__, "The public refusal must not carry the driver error.",
        )
        self.assertIsNone(
            caught.exception.__cause__, "The driver error must not be attached as a cause.",
        )
        self.unchanged(before, "This injected failure precedes the first write.")

    def test_provider_requires_binding(self):
        """P3F-01. The provider requires voted custody before the named Chair can accept."""
        from django.db import transaction

        from src.intevia.services.service_authority import ServiceCommandAuthorityRequest

        lookups = []

        def observe(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql == authority._BINDING:
                lookups.append(params["activity"])
            return result

        command = work.command(actions.AcceptServiceAssignmentCommand, self.chair, self.activity)
        with transaction.atomic():
            # Match the writer's locks, then stop at the provider's own decision.
            activity = models.ServiceActivity.objects.select_for_update().get(activity_id=self.activity)
            actor = models.Identity.objects.select_for_update().select_related("credential").get(
                credential=command.credential,
            )
            offer = models.ServiceActivityAssignment.objects.select_for_update().get(activity=activity)
            self.assertEqual(offer.assignee_id, actor.pk, "The Chair must be the named assignee.")
            action = authority.Action.ACCEPT_ASSIGNMENT
            provider = authority.CommandProvider(connection.alias, self.scope, action, command)
            request = ServiceCommandAuthorityRequest(
                database_alias=connection.alias,
                actor_pk=actor.pk,
                actor_identity_id=actor.identity_id,
                actor_access_epoch=actor.access_epoch,
                action=action,
                target_fingerprint=actions._target_fingerprint(action, command.activity_id),
                request_reference=command.request_reference,
                idempotency_key=command.idempotency_key,
                evaluated_at=provider.evaluation_time(),
            )
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT EXISTS (SELECT FROM public.core_cmtcustody WHERE activity = %s)",
                    [activity.pk],
                )
                bound, = cursor.fetchone()
            self.assertFalse(bound, "The offer must have no custody receipt before the vote.")
            with connection.execute_wrapper(observe):
                with self.assertRaises(
                    ServiceCommandNotAuthorised,
                    msg="The provider let the Chair accept before the committee bound the work.",
                ):
                    provider.authorise(request=request)
            self.assertEqual(
                lookups, [activity.pk],
                "An earlier refusal cannot prove that the provider checked this offer for custody.",
            )
