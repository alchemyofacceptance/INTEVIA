"""Check committed submission evidence on the viewer and occurrence read paths."""

import json
from copy import copy
from dataclasses import replace

from django.db import connection, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import service_activity_read_service as reads
from src.intevia.services import service_activity_service as activities
from src.intevia.services.service_work_scope import Body, WorkScope
from tests import s015_0021_support as support
from tests import service_work_support as work
from tests import test_law_acts as law


class _Visibility:
    def __init__(self, grant=None):
        self.grant = grant
        self.requests = []

    def check_visibility(self, *, request):
        key = (request.viewer_identity_id, request.viewer_access_epoch, request.activity_id)
        self.requests.append(key)
        return reads.ServiceActivityVisibilityResponse(
            database_alias=request.database_alias,
            viewer_identity_id=request.viewer_identity_id,
            viewer_access_epoch=request.viewer_access_epoch,
            activity_id=request.activity_id,
            evaluated_at=request.evaluated_at,
            visible=key == self.grant,
            authority_reference="fixture:n72w-visibility",
        )


class _AlteredEvidenceReader(reads.ServiceActivityReadService):
    def _validate_lineage(
        self, activity, transitions, head, assignment, submission, review, all_evidence,
    ):
        # Change only the reader's copy after lock acquisition. No database guard is disabled.
        rows = list(all_evidence)
        for index, row in enumerate(rows):
            if row.evidence_kind == activities.ServiceActivityEvidenceKind.SUBMISSION_SUPPORT.value:
                rows[index] = copy(row)
                rows[index].reference = row.reference + "-altered"
                break
        else:
            raise AssertionError("This control needs one support reference to alter.")
        return super()._validate_lineage(
            activity, transitions, head, assignment, submission, review, rows,
        )


class N72W1SupportReferenceOrderWitness(work.WorkChecks, TransactionTestCase):
    def setUp(self):
        owner, self.creator = law.ordinary_birth()
        self.owner = owner
        self.worker = law.add_member(owner)
        self.scope = WorkScope(owner.organism_id, Body.ORGANISATION)
        # As in the carried W1, establish the contributor role before catalogue publication.
        law.Document(self.creator)
        self.version = work.publication(self.creator)
        self.visibility = _Visibility()
        self.reader = reads.ServiceActivityReadService(
            visibility_provider=self.visibility, clock=support.database_now,
        )

    def _submit(self, references):
        start = work.opening(self.creator, self.version)
        self.allowed(self.scope, start)
        key = start.activity_id
        self.allowed(self.scope, work.offer(self.creator, key, self.worker))
        self.allowed(self.scope, work.command(
            activities.AcceptServiceAssignmentCommand, self.worker, key,
        ))
        request = replace(
            work.submission(self.worker, key), submission_support_references=tuple(references),
        )
        result = self.allowed(self.scope, request)
        self.assertFalse(
            connection.in_atomic_block, "The submission must have committed before either read.",
        )
        return request, result

    def _supports(self, result, *order):
        return tuple(models.ServiceActivityEvidenceReference.objects.filter(
            transition_id=result.transition_id,
            evidence_kind=activities.ServiceActivityEvidenceKind.SUBMISSION_SUPPORT.value,
        ).order_by(*order).values_list("reference", flat=True))

    def _check_both(self, request, result, case):
        references = request.submission_support_references
        event = models.ServiceActivityTransition.objects.get(pk=result.transition_id)
        self.assertEqual(
            self._supports(result, "pk"), references,
            f"{case}: the stored keys must recover the order accepted by the writer.",
        )
        # Rebuild the existing writer's inputs independently of the reader.
        kind = activities.ServiceActivityEvidenceKind.SUBMISSION_SUPPORT.value
        expected = activities._payload_fingerprint(
            activities.ServiceCommandAction.SUBMIT_WORK, self.worker.identity_id,
            self.worker.access_epoch, request.request_reference, request.idempotency_key,
            request.occurred_at, {"activity_id": str(request.activity_id)},
            {"submission_reference": request.submission_reference,
             "submission_support_references": list(references)},
            activities._sorted_evidence_dicts(
                [(kind, ref) for ref in references], self.worker.identity_id,
            ),
        )
        self.assertEqual(
            event.payload_fingerprint, expected,
            f"{case}: the committed fingerprint must bind the original command order.",
        )
        before = work.records()
        with self.subTest(case=case, entry="viewer"):
            try:
                dto = self.reader.read_service_activity(
                    credential=self.creator.credential, activity_id=request.activity_id,
                )
            except reads.ServiceActivityReadError as error:
                self.fail(f"{case}: the creator cannot read the committed submission. {error}")
            submitted = [
                row for row in dto.history if row.action == activities.ServiceCommandAction.SUBMIT_WORK
            ]
            self.assertEqual(len(submitted), 1, f"{case}: the history needs one submission.")
            row = submitted[0]
            self.assertEqual(
                (dto.activity_id, dto.work_submission.submission_reference, row.lineage_reference,
                 tuple(e.reference for e in row.evidence)),
                (request.activity_id, request.submission_reference, result.lineage_reference,
                 tuple(sorted(references, key=lambda ref: ref.encode("utf-8")))),
                f"{case}: history must show the same submission in the established display order.",
            )
        with self.subTest(case=case, entry="occurrence"):
            try:
                with transaction.atomic():
                    occurrence = self.reader.qualify_submission_occurrence(activity_id=request.activity_id)
            except reads.ServiceActivityReadError as error:
                self.fail(f"{case}: the committed submission could not be qualified. {error}")
            self.assertEqual(
                (occurrence.activity_id, occurrence.submit_transition_pk,
                 occurrence.submit_transition_lineage_reference, occurrence.subject_identity_id,
                 occurrence.actor_identity_id, occurrence.source_authority_reference),
                (request.activity_id, event.pk, result.lineage_reference, self.worker.identity_id,
                 self.worker.identity_id, result.authority_reference),
                f"{case}: qualification must identify this worker's original recorded act.",
            )
        self.unchanged(before, f"{case}: neither read may repair or rewrite the stored record.")

    def test_w1_support_references_given_in_reverse_of_database_order(self):
        """W1. Both reads preserve the committed submission in database, reverse, mixed, single and empty order."""
        pair = ("n72w-support-a", "n72w-support-b")
        first = self._submit(pair)
        # Measure the very column and ordering used by both locked queries.
        order = ("transition_id", "evidence_kind", "reference")
        database = self._supports(first[1], *order)
        self.assertCountEqual(database, pair, "Both distinct references must be on the submission.")
        reverse = tuple(reversed(database))
        self.assertNotEqual(database, reverse, "The witness needs two distinguishable orders.")
        second = self._submit(reverse if pair == database else database)
        control, witness = (first, second) if pair == database else (second, first)
        for case, (request, result), supplied in (
            ("database order", control, database), ("reverse order", witness, reverse),
        ):
            self.assertEqual(request.submission_support_references, supplied,
                             f"{case}: the writer must receive the intended order.")
            self.assertEqual(self._supports(result, *order), database,
                             f"{case}: both queries must meet the same database order.")
            self._check_both(request, result, case)
        third = self._submit((*database, "n72w-support-c"))
        ordered = self._supports(third[1], *order)
        self.assertEqual(len(ordered), 3, "The mixed-order control needs three stored references.")
        mixed = (ordered[1], ordered[2], ordered[0])
        for case, refs in (("mixed", mixed), ("single", pair[:1]), ("empty", ())):
            self._check_both(*self._submit(refs), case)
        self.assertEqual(self.visibility.requests, [],
                         "Direct creator reads and occurrence checks must not use a third-party grant.")

    def test_changed_support_is_rejected_on_both_reads(self):
        """N72-1 integrity. Neither read accepts a changed support reference on the original fingerprint."""
        request, result = self._submit(("original-support",))
        self._check_both(request, result, "unchanged control")
        reader = _AlteredEvidenceReader(visibility_provider=self.visibility, clock=support.database_now)
        before = work.records()
        for entry in ("viewer", "occurrence"):
            with self.subTest(entry=entry):
                with self.assertRaisesRegex(
                    reads.ServiceActivityReadLineageError, "^payload fingerprint mismatch$",
                    msg=f"The {entry} path must reject altered evidence at the payload comparison.",
                ):
                    if entry == "viewer":
                        reader.read_service_activity(
                            credential=self.creator.credential, activity_id=request.activity_id,
                        )
                    else:
                        with transaction.atomic():
                            reader.qualify_submission_occurrence(activity_id=request.activity_id)
        self.unchanged(before, "A rejected read must leave the original evidence intact.")

    def test_reordered_support_is_not_a_replay(self):
        """N72-1 replay. The same request key cannot turn reordered support into an identical submission."""
        request, result = self._submit(("second", "first"))
        before = work.records()
        self.assertEqual(
            self.allowed(self.scope, request), result,
            "An identical retry must return the original submission receipt.",
        )
        changed = replace(
            request, submission_support_references=tuple(reversed(request.submission_support_references)),
        )
        self.refused(self.scope, changed, "Changing only support order must conflict with the old key.")
        self.unchanged(before, "Neither retry may change the submission or create another act.")

    def test_non_holder_needs_exact_visibility(self):
        """N72-1 visibility. An unrelated viewer can read only the activity covered by their grant."""
        viewer = law.add_member(self.owner)
        first, _ = self._submit(("b", "a"))
        second, _ = self._submit(("b", "a"))
        grant = (viewer.identity_id, viewer.access_epoch, first.activity_id)
        other = (viewer.identity_id, viewer.access_epoch, second.activity_id)
        policy = _Visibility(grant)
        reader = reads.ServiceActivityReadService(visibility_provider=policy, clock=support.database_now)
        before = work.records()
        held = reader.read_service_activity(credential=self.worker.credential, activity_id=second.activity_id)
        self.assertEqual(held.activity_id, second.activity_id,
                         "The assigned worker needs no outside grant to read their own work.")
        dto = reader.read_service_activity(credential=viewer.credential, activity_id=first.activity_id)
        self.assertEqual(dto.activity_id, first.activity_id, "The grant must return only the named activity.")
        with self.assertRaises(
            reads.ServiceActivityReadNotAuthorised,
            msg="The first activity's grant must not disclose another submission.",
        ):
            denied = _AlteredEvidenceReader(visibility_provider=policy, clock=support.database_now)
            try:
                denied.read_service_activity(credential=viewer.credential, activity_id=second.activity_id)
            except reads.ServiceActivityReadLineageError as error:
                self.fail(f"A refused viewer learned the state of private evidence before denial. {error}")
        self.assertEqual(policy.requests, [grant, other],
                         "Each third-party read must check the actual viewer, epoch and activity.")
        self.unchanged(before, "A visibility decision must not change the work.")


class N72W2CreateTrueKeyWitness(work.WorkChecks, TransactionTestCase):
    reset_sequences = True
    setUp = N72W1SupportReferenceOrderWitness.setUp
    _submit = N72W1SupportReferenceOrderWitness._submit
    _supports = N72W1SupportReferenceOrderWitness._supports
    _check_both = N72W1SupportReferenceOrderWitness._check_both

    def test_w2_create_given_json_true_for_the_integer_key(self):
        """W2. CREATE keeps Boolean keys out of the record while integer 1 remains readable both ways."""
        self.assertIs(type(self.version), int, "The control needs a real integer version key.")
        self.assertEqual(self.version, 1, "This witness needs the published version at key 1.")
        version_table = activities.ServiceVersion._meta.db_table
        lookups = []

        def observe(execute, sql, params, many, context):
            if version_table in str(sql):
                lookups.append(True)
            return execute(sql, params, many, context)

        for raw in ("true", "false"):
            key = json.loads(raw)
            self.assertIs(type(key), bool, "The invalid input must be a JSON Boolean.")
            request = work.opening(self.creator, key)
            with connection.execute_wrapper(observe):
                self.refused(
                    self.scope, request,
                    f"JSON {raw} is not a service version key and must leave no activity or child rows.",
                )
            self.assertFalse(lookups, "A Boolean reached the service version lookup before refusal.")
            self.assertTrue(connection.get_autocommit(), "A failed opening left a transaction open.")

        with connection.execute_wrapper(observe):
            request, result = self._submit(("n72w-support-a", "n72w-support-b"))
        self.assertTrue(lookups, "The integer control must reach the real version lookup.")
        activity = models.ServiceActivity.objects.get(activity_id=request.activity_id)
        self.assertEqual(activity.service_version_id, 1, "The opening must cite the published version 1.")
        self._check_both(request, result, "W2 integer 1")
