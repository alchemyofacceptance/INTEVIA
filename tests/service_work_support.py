"""Build fresh service work and observe the product entry at real transaction boundaries."""

from uuid import uuid4

from core import models
from src.intevia.services import service_activity_service as commands
from src.intevia.services import service_work_words as words
from src.intevia.services.contribution_authority import ContributionAuthority
from src.intevia.services.service_service import GovernedService
from src.intevia.services.service_work_entry import ServiceWorkRefused, perform_service_work
from tests import s015_0021_support as support
from tests.test_law_records import Document, LibraryFixtureCapability


def publication(author):
    # The fixture capability ends at the catalogue. It cannot authorise
    # an activity. Every activity command below enters the production route.
    # ContributionAuthority checks the publisher's own profile before
    # accepting the capability. Reuse an existing role where available.
    if not models.ProfileRole.objects.filter(identity=author).exists():
        Document(author)
    catalogue = GovernedService(authority=ContributionAuthority(LibraryFixtureCapability()))
    service = catalogue.create_service(
        identity=author.credential, service_id="reading-" + uuid4().hex,
        capability_purpose="Prepare a reading list", domain_intent="Service",
        evidence_reference="publication:" + uuid4().hex,
    )
    catalogue.transition_service(
        identity=author.credential, service_id=service.service_id,
        command="publish_service", evidence_reference="published:" + uuid4().hex,
    )
    return service.current_version_id


def command(kind, actor, activity_id, **fields):
    return kind(
        credential=actor.credential, activity_id=activity_id,
        request_reference=uuid4().hex, idempotency_key=uuid4().hex,
        occurred_at=support.database_now(), **fields,
    )


def opening(actor, version, *, basis=None):
    return command(
        commands.CreateServiceActivityCommand, actor, uuid4(),
        service_version_pk=version,
        initiating_domain=commands.InitiatingDomain.SERVICE,
        initiating_domain_reference="",
        activity_basis_reference=basis or "reading:" + uuid4().hex,
    )


def offer(actor, activity_id, worker, *, basis=None):
    return command(
        commands.AssignServiceActivityCommand, actor, activity_id,
        assignee_identity_id=worker.identity_id, assignment_reference=uuid4().hex,
        assignment_basis_reference=basis or "offer:" + uuid4().hex,
    )


def submission(actor, activity_id):
    return command(
        commands.SubmitServiceWorkCommand, actor, activity_id,
        submission_reference=uuid4().hex, submission_support_references=(uuid4().hex,),
    )


def review(actor, activity_id):
    return command(
        commands.ReviewServiceWorkCommand, actor, activity_id,
        review_reference=uuid4().hex, review_record_reference=uuid4().hex,
    )


def records():
    # Include the Activity head and every child table, even an accidental
    # write against a different activity. Keep only values read on this call.
    return {
        model.__name__: tuple(model.objects.order_by("pk").values_list())
        for model in (
            models.ServiceActivity, models.ServiceActivityTransition,
            models.ServiceActivityEvidenceReference, models.ServiceActivityAssignment,
            models.ServiceWorkSubmission, models.ServiceActivityReview,
        )
    }


class WorkChecks:
    def allowed(self, scope, request):
        try:
            return perform_service_work(scope=scope, command=request)
        except ServiceWorkRefused as error:
            self.fail(
                f"{type(request).__name__} should have recorded or returned the authorised "
                f"act, but the product refused it. The eligible person cannot proceed. {error}"
            )

    def unchanged(self, before, reason):
        after = records()
        for name, rows in before.items():
            self.assertEqual(
                after[name], rows,
                f"{reason} The {name} rows changed, so the record no longer matches the first act.",
            )

    def refused(self, scope, request, reason):
        before = records()
        with self.assertRaises(
            ServiceWorkRefused,
            msg=f"{reason} The product returned a result to someone without authority.",
        ) as caught:
            perform_service_work(scope=scope, command=request)
        self.assertEqual(
            str(caught.exception), words.PRIVATE,
            f"{reason} A different message could disclose whether the work exists.",
        )
        for private in (scope.organisation, scope.circle, request.activity_id,
                        request.request_reference, request.idempotency_key):
            if private is not None:
                self.assertNotIn(
                    str(private), str(caught.exception),
                    f"{reason} The refusal exposed a private selection or request key.",
                )
        self.assertIsNone(
            caught.exception.__context__,
            f"{reason} The public refusal must not carry a lower-level error.",
        )
        self.unchanged(before, reason)

    def assigned(self, scope, officer, worker, *, basis=None, place=None):
        start = opening(officer, publication(officer), basis=basis)
        self.allowed(scope, start)
        self.allowed(scope, offer(officer, start.activity_id, worker, basis=place))
        return start.activity_id
