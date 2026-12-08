"""O-24 application terminal finality; re-application remains unqualified by this slice.

The Coordinator has no identity history, so its visibility of decision results
(an audience check) is not qualified by this slice; the tests reload stored
rows directly.
"""

import hashlib
import threading
import time
import uuid
from dataclasses import asdict
from datetime import timedelta
from queue import Empty, Queue
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import ValidationError
from django.db import IntegrityError, close_old_connections, connection, connections, transaction
from django.test import TransactionTestCase

from core.models import (
    LOApplicationQuestionVersion,
    Application,
    ApplicationDecision,
    ApplicationEngagement,
    ApplicationWithdrawal,
    CSAAssignment,
    Identity,
    IdentityTransition,
    LivingOrganism,
)
from src.intevia.services.organism_application_service import (
    ClaimApplicationCommand,
    DecideApplicationCommand,
    OrganismApplicationService,
    SubmitApplicationCommand,
    WithdrawApplicationCommand,
)
from src.intevia.services.organism_authority import (
    S015Authority,
    S015OwnApplicantAuthorityRequest,
    S015OwnApplicantAuthorityResponse,
    S015PostFoundingAuthorityResponse,
)
from tests.s015_0021_support import (
    database_now,
    found_nonroot,
    seed_identity,
    seed_test_gateway,
)


POSTGRESQL_ONLY = skipUnless(
    connection.vendor == "postgresql",
    "O-24 terminal-finality checks require PostgreSQL",
)


class _O24AuthorityProvider:
    def evaluate_organism_authority(self, request):
        fields = asdict(request)
        if isinstance(request, S015OwnApplicantAuthorityRequest):
            return S015OwnApplicantAuthorityResponse(
                **fields,
                authority_reference="o24:test:applicant",
            )
        return S015PostFoundingAuthorityResponse(
            **fields,
            authority_reference="o24:test:coordinator",
        )


@POSTGRESQL_ONLY
class ApplicationTerminalFinalityTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        super().setUp()
        self.tag = uuid.uuid4().hex
        with transaction.atomic(), connection.cursor() as cursor:
            self.ids = found_nonroot(cursor, tag=f"o24-{self.tag}")
            seed_test_gateway(
                cursor,
                self.ids,
                include_governance_configuration=True,
            )
            applicant_id = seed_identity(cursor, f"o24-applicant-{self.tag}")

        self.organism = LivingOrganism.objects.get(pk=self.ids["lo"])
        self.coordinator = Identity.objects.get(pk=self.ids["identity"])
        self.applicant = Identity.objects.get(pk=applicant_id)
        with transaction.atomic():
            provision = IdentityTransition.objects.create(
                identity=self.applicant,
                action=IdentityTransition.Action.PROVISION,
                prior_state=None,
                resulting_state=Identity.AccessState.PENDING,
                authority_reference="o24:test:provision",
                technical_executor="O24_TEST",
                evidence_reference="o24:test:history",
                reason_category=IdentityTransition.ReasonCategory.PROVISIONING,
                correlation_id=uuid.uuid4(),
                occurred_at=database_now(),
            )
            IdentityTransition.objects.create(
                identity=self.applicant,
                action=IdentityTransition.Action.ACTIVATE,
                prior_state=Identity.AccessState.PENDING,
                resulting_state=Identity.AccessState.ACTIVE,
                authority_reference="o24:test:activate",
                technical_executor="O24_TEST",
                evidence_reference="o24:test:history",
                reason_category=IdentityTransition.ReasonCategory.GOVERNED_ACTIVATION,
                correlation_id=uuid.uuid4(),
                occurred_at=database_now(),
                previous_transition=provision,
            )
        self.service = OrganismApplicationService(
            authority=S015Authority(provider=_O24AuthorityProvider()),
            clock=database_now,
        )

    def _keys(self, action):
        token = uuid.uuid4().hex
        return f"o24:{action}:{token}", f"o24:{action}:key:{token}"

    def _authority_decision_reference(self, action):
        digest = hashlib.sha256(
            f"{self.tag}:{action}:{uuid.uuid4()}".encode("utf-8")
        ).hexdigest()
        return "s015d1:" + digest

    def _new_application(self):
        now = database_now()
        request_reference, idempotency_key = self._keys("submit")
        result = self.service.submit_application(SubmitApplicationCommand(
            credential=self.applicant.credential,
            living_organism_id=self.organism.organism_id,
            request_reference=request_reference,
            idempotency_key=idempotency_key,
            occurred_at=now,
            effective_at=now,
            question_version_uuid=LOApplicationQuestionVersion.objects.get(living_organism=self.organism).version_uuid,
            answer=("I would like to help the organisation welcome new members, organise meetings and "
                    "keep an accurate record of our decisions. I can also help the team plan activities "
                    "and check that volunteers have the support they need."),
        ))
        return Application.objects.get(application_uuid=result.application_uuid)

    def _claim(self, application):
        now = database_now()
        request_reference, idempotency_key = self._keys("claim")
        self.service.claim_application(ClaimApplicationCommand(
            credential=self.coordinator.credential,
            application_uuid=application.application_uuid,
            request_reference=request_reference,
            idempotency_key=idempotency_key,
            occurred_at=now,
            effective_at=now,
        ))
        return CSAAssignment.objects.get(application=application)

    def _decide(self, application):
        now = database_now()
        request_reference, idempotency_key = self._keys("decide")
        self.service.decide_application(DecideApplicationCommand(
            credential=self.coordinator.credential,
            application_uuid=application.application_uuid,
            request_reference=request_reference,
            idempotency_key=idempotency_key,
            occurred_at=now,
            effective_at=now,
            outcome="DECLINE",
        ))
        return ApplicationDecision.objects.get(application=application)

    def _withdraw(self, application):
        now = database_now()
        request_reference, idempotency_key = self._keys("withdraw")
        self.service.withdraw_application(WithdrawApplicationCommand(
            credential=self.applicant.credential,
            application_uuid=application.application_uuid,
            request_reference=request_reference,
            idempotency_key=idempotency_key,
            occurred_at=now,
            effective_at=now,
        ))
        return ApplicationWithdrawal.objects.get(application=application)

    def _decision_values(self, application, claim, effective_at, *, reference=None, authority=None):
        return {
            "application_id": application.pk,
            "route": "LO_CSA",
            "deciding_party_id": application.living_organism_id,
            "outcome": "DECLINE",
            "assignment_reference_id": claim.pk,
            "responsible_coordinator_id": self.coordinator.pk,
            "responsible_capacity": "COORDINATOR",
            "qualifying_office_id": claim.assignee_office_id,
            "authority_decision_reference": reference or self._authority_decision_reference(
                "decision"
            ),
            "authority_reference": authority or "o24:test:coordinator",
            "executor_id": self.coordinator.pk,
            "enterer_id": self.coordinator.pk,
            "occurred_at": effective_at,
            "effective_at": effective_at,
            "received_at": max(effective_at, database_now()),
        }

    def _withdrawal_values(self, application, effective_at, reference, authority):
        return {
            "application_id": application.pk,
            "actor_id": self.applicant.pk,
            "enterer_id": self.applicant.pk,
            "authority_decision_reference": reference,
            "authority_reference": authority,
            "actor_access_epoch": self.applicant.access_epoch,
            "occurred_at": effective_at,
            "effective_at": effective_at,
            "received_at": max(effective_at, database_now()),
        }

    @staticmethod
    def _integrity_refusal_message(error):
        cause = error.__cause__
        sqlstate = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
        if sqlstate != "23000":
            return None
        diagnostic = getattr(cause, "diag", None)
        return getattr(diagnostic, "message_primary", None)

    def _attempt_guarded_write(self, write, expected_message):
        with transaction.atomic():
            try:
                write()
            except IntegrityError as exc:
                message = self._integrity_refusal_message(exc)
                if message not in {
                    expected_message,
                    "VERIFICATION MUTATION: an unrelated refusal",
                }:
                    raise
                return message
            transaction.set_rollback(True)
            return "admitted"

    def _assert_counts(self, application, *, decisions, withdrawals):
        self.assertEqual(
            ApplicationDecision.objects.filter(application=application).count(),
            decisions,
        )
        self.assertEqual(
            ApplicationWithdrawal.objects.filter(application=application).count(),
            withdrawals,
        )

    def test_decision_then_withdrawal_refuses_at_earlier_and_later_effective_times(self):
        """A committed decision excludes later withdrawals regardless of effective time."""
        application = self._new_application()
        self._claim(application)
        decision = self._decide(application)
        observed = []
        effective_times = (
            decision.effective_at - timedelta(days=1),
            decision.effective_at + timedelta(days=1),
        )
        for attempt, effective_at in enumerate(effective_times):
            values = self._withdrawal_values(
                application,
                effective_at,
                self._authority_decision_reference(f"conflicting-withdrawal-{attempt}"),
                "o24:test:applicant",
            )
            observed.append(
                self._attempt_guarded_write(
                    lambda: ApplicationWithdrawal.objects.create(**values),
                    "S3 terminal exclusion",
                )
            )

        expected = ["S3 terminal exclusion", "S3 terminal exclusion"]
        self._assert_counts(application, decisions=1, withdrawals=0)
        self.assertEqual(
            ApplicationDecision.objects.get(application=application).pk,
            decision.pk,
        )
        self.assertEqual(
            observed,
            expected,
            f"expected refusal outcomes {expected!r}; observed {observed!r}",
        )

    def test_withdrawal_then_decision_and_engagement_refuse_independently(self):
        """A committed withdrawal excludes decisions and engagements regardless of effective time."""
        application = self._new_application()
        claim = self._claim(application)
        withdrawal = self._withdraw(application)
        engagement = ApplicationEngagement.objects.get(application=application)
        observed = []
        expected = []

        for effective_at in (
            withdrawal.effective_at - timedelta(days=1),
            withdrawal.effective_at + timedelta(days=1),
        ):
            values = self._decision_values(application, claim, effective_at)
            observed.append(
                self._attempt_guarded_write(
                    lambda: ApplicationDecision.objects.create(**values),
                    "S3 terminal exclusion",
                )
            )
            expected.append("S3 terminal exclusion")

            engagement_values = {
                "application_id": application.pk,
                "engagement_ordinal": 2,
                "route": "LO_CSA",
                "deciding_party_id": application.living_organism_id,
                "engagement_reference": engagement.engagement_reference,
                "settings_basis": engagement.settings_basis,
                "actor_id": self.coordinator.pk,
                "enterer_id": self.coordinator.pk,
                "occurred_at": effective_at,
                "effective_at": effective_at,
                "received_at": max(effective_at, database_now()),
            }
            observed.append(
                self._attempt_guarded_write(
                    lambda: ApplicationEngagement.objects.create(**engagement_values),
                    "S3 engagement refused",
                )
            )
            expected.append("S3 engagement refused")

        self._assert_counts(application, decisions=0, withdrawals=1)
        self.assertEqual(
            ApplicationWithdrawal.objects.get(application=application).pk,
            withdrawal.pk,
        )
        self.assertEqual(
            observed,
            expected,
            f"expected refusal outcomes {expected!r}; observed {observed!r}",
        )

    def test_second_decision_is_refused_by_application_uniqueness(self):
        """A second decision is refused by the model's uniqueness check and by the application unique key."""
        application = self._new_application()
        claim = self._claim(application)
        first = self._decide(application)
        values = self._decision_values(
            application,
            claim,
            first.effective_at,
        )

        with self.assertRaises(ValidationError) as model_refusal:
            ApplicationDecision.objects.create(**values)
        self.assertIn("application", model_refusal.exception.message_dict)

        try:
            with transaction.atomic():
                ApplicationDecision.objects.bulk_create([ApplicationDecision(**values)])
        except IntegrityError as refused:
            cause = refused.__cause__
            sqlstate = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
            self.assertEqual(sqlstate, "23505", str(refused))
            constraint_name = getattr(getattr(cause, "diag", None), "constraint_name", None)
            prefix = (
                f"{ApplicationDecision._meta.db_table}_"
                f"{ApplicationDecision._meta.get_field('application').column}_"
            )
            self.assertIsNotNone(constraint_name, str(refused))
            self.assertTrue(constraint_name.startswith(prefix), str(refused))
        else:
            self.fail("second decision must be refused by the application uniqueness guard")

        self._assert_counts(application, decisions=1, withdrawals=0)
        self.assertEqual(ApplicationDecision.objects.get(application=application).pk, first.pk)

    def _wait_for_contenders_at_application_lock(self, blocker_pid, contender_pids):
        contender_set = set(contender_pids)
        deadline = time.monotonic() + 10
        while True:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT pid, wait_event_type, pg_blocking_pids(pid)
                      FROM pg_catalog.pg_stat_activity
                     WHERE pid = ANY(%s)
                    """,
                    [list(contender_set)],
                )
                activity = {
                    pid: (wait_event_type, set(blockers or ()))
                    for pid, wait_event_type, blockers in cursor.fetchall()
                }

            def reaches_blocker(pid, visited):
                if pid == blocker_pid:
                    return True
                if pid not in contender_set or pid in visited:
                    return False
                state = activity.get(pid)
                if state is None or state[0] != "Lock":
                    return False
                next_visited = visited | {pid}
                return any(
                    reaches_blocker(blocker, next_visited)
                    for blocker in state[1]
                )

            observed = {
                pid for pid in contender_set if reaches_blocker(pid, frozenset())
            }
            if observed == contender_set:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    "both terminal writers must share a wait-chain observation "
                    f"to the application-row lock; observed {sorted(observed)!r}"
                )
            time.sleep(min(0.05, remaining))

    def test_threaded_decision_and_withdrawal_leave_one_terminal_row(self):
        """Concurrent decision and withdrawal writes serialize to one terminal outcome and a guardian refusal."""
        application = self._new_application()
        claim = self._claim(application)
        effective_at = database_now()
        decision_values = self._decision_values(application, claim, effective_at)
        withdrawal_values = self._withdrawal_values(
            application,
            effective_at,
            self._authority_decision_reference("race-withdrawal"),
            "o24:test:applicant",
        )
        ready = Queue()
        outcomes = Queue()
        barrier = Barrier(3)
        started_workers = []
        contender_pids = {}

        def contender(kind, values):
            database = None
            backend_pid = None
            startup_error = None
            operation_result = None
            operation_error = None
            cleanup_error = None
            phase = "startup"
            try:
                close_old_connections()
                database = connections["default"]
                database.ensure_connection()
                with transaction.atomic(using="default"):
                    with database.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '15s'")
                        cursor.execute("SELECT pg_backend_pid()")
                        backend_pid = cursor.fetchone()[0]
                    ready.put((kind, backend_pid))
                    phase = "operation"
                    barrier.wait(timeout=10)
                    model = (
                        ApplicationDecision
                        if kind == "decision"
                        else ApplicationWithdrawal
                    )
                    model.objects.using("default").create(**values)
                operation_result = "committed"
            except Exception as exc:
                if phase == "startup":
                    startup_error = exc
                else:
                    operation_error = exc
            finally:
                if database is not None:
                    try:
                        database.close()
                    except Exception as exc:
                        cleanup_error = exc
                outcomes.put({
                    "kind": kind,
                    "backend_pid": backend_pid,
                    "startup_error": startup_error,
                    "operation_result": operation_result,
                    "operation_error": operation_error,
                    "connection_close_error": cleanup_error,
                })

        primary_error = None
        cleanup_errors = []
        try:
            with transaction.atomic():
                Application.objects.select_for_update().get(pk=application.pk)
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    blocker_pid = cursor.fetchone()[0]

                for kind, values in (
                    ("decision", decision_values),
                    ("withdrawal", withdrawal_values),
                ):
                    worker = threading.Thread(
                        target=contender,
                        args=(kind, values),
                        name=f"o24-{kind}-{self.tag}",
                    )
                    worker.start()
                    started_workers.append((kind, worker))

                for _ in started_workers:
                    kind, pid = ready.get(timeout=10)
                    contender_pids[kind] = pid
                if set(contender_pids) != {"decision", "withdrawal"}:
                    raise RuntimeError("both terminal writer connections must start")
                if len(set(contender_pids.values())) != 2:
                    raise RuntimeError("terminal writers must use separate connections")
                if blocker_pid in contender_pids.values():
                    raise RuntimeError("terminal writers must not reuse the blocker connection")
                barrier.wait(timeout=10)
                self._wait_for_contenders_at_application_lock(
                    blocker_pid,
                    list(contender_pids.values()),
                )
        except Exception as exc:
            primary_error = exc
        finally:
            try:
                barrier.abort()
            except Exception as exc:
                cleanup_errors.append(("barrier abort", exc))

            for _, worker in started_workers:
                worker.join(timeout=3)
            survivors = [
                (kind, worker)
                for kind, worker in started_workers
                if worker.is_alive()
            ]

            def signal_survivors(active_workers, action):
                for kind, _ in active_workers:
                    pid = contender_pids.get(kind)
                    if pid is None:
                        cleanup_errors.append((
                            f"pg_{action}_backend for {kind}",
                            RuntimeError("contender backend PID was not captured"),
                        ))
                        continue
                    try:
                        with connection.cursor() as cursor:
                            cursor.execute(
                                f"SELECT pg_{action}_backend(%s)",
                                [pid],
                            )
                            cursor.fetchone()
                    except Exception as exc:
                        cleanup_errors.append((
                            f"pg_{action}_backend for {kind}",
                            exc,
                        ))

            if survivors:
                signal_survivors(survivors, "cancel")
                for _, worker in survivors:
                    worker.join(timeout=3)
                survivors = [
                    (kind, worker)
                    for kind, worker in started_workers
                    if worker.is_alive()
                ]
            if survivors:
                signal_survivors(survivors, "terminate")
                for _, worker in survivors:
                    worker.join(timeout=3)
                survivors = [
                    (kind, worker)
                    for kind, worker in started_workers
                    if worker.is_alive()
                ]
            if survivors:
                cleanup_errors.append((
                    "bounded worker join",
                    TimeoutError(
                        "worker threads remain alive after backend cancellation "
                        f"and termination: {[kind for kind, _ in survivors]!r}"
                    ),
                ))

        worker_records = {}
        for _ in started_workers:
            try:
                record = outcomes.get(timeout=3)
                worker_records[record["kind"]] = record
            except Empty as exc:
                cleanup_errors.append(("worker final outcome", exc))

        committed = []
        refused = []
        worker_errors = []
        for kind, _ in started_workers:
            record = worker_records.get(kind)
            if record is None:
                continue
            if record["startup_error"] is not None:
                worker_errors.append((f"{kind} startup", record["startup_error"]))
            elif record["operation_error"] is not None:
                error = record["operation_error"]
                refusal_message = self._integrity_refusal_message(error)
                if isinstance(error, IntegrityError) and refusal_message in {
                    "S3 terminal exclusion",
                    "S3 withdrawal requires applicant and no decision",
                }:
                    refused.append((kind, refusal_message))
                else:
                    worker_errors.append((f"{kind} operation", error))
            elif record["operation_result"] == "committed":
                committed.append(kind)
            else:
                worker_errors.append((
                    f"{kind} operation result",
                    RuntimeError("worker published no commit or refusal outcome"),
                ))
            if record["connection_close_error"] is not None:
                if (
                    record["operation_error"] is not None
                    and isinstance(record["operation_error"], IntegrityError)
                    and self._integrity_refusal_message(record["operation_error"])
                    in {
                        "S3 terminal exclusion",
                        "S3 withdrawal requires applicant and no decision",
                    }
                ):
                    worker_errors.append((
                        f"{kind} refusal before connection close",
                        record["operation_error"],
                    ))
                worker_errors.append((
                    f"{kind} connection close",
                    record["connection_close_error"],
                ))

        failures = []
        if primary_error is not None:
            failures.append(("race coordination", primary_error))
        failures.extend(cleanup_errors)
        failures.extend(worker_errors)
        if failures:
            description = "; ".join(
                f"{label}: {type(error).__name__}: {error}"
                for label, error in failures
            )
            raise RuntimeError(
                f"O-24 race coordination or cleanup failed: {description}"
            ) from failures[0][1]

        self.assertEqual(len(committed), 1, worker_records)
        self.assertEqual(len(refused), 1, worker_records)
        self.assertEqual(refused[0][1], "S3 terminal exclusion")

        self.assertEqual(
            ApplicationDecision.objects.filter(application=application).count()
            + ApplicationWithdrawal.objects.filter(application=application).count(),
            1,
        )
        if committed[0] == "decision":
            self._assert_counts(application, decisions=1, withdrawals=0)
        else:
            self._assert_counts(application, decisions=0, withdrawals=1)


class ApplicationReasonTests(TransactionTestCase):
    def _route(self, choice):
        from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
        from tests.s015_0021_support import register_test_learner
        from tests.test_law_acts import ordinary_birth

        self.owner, _ = ordinary_birth(offering_choice=choice)
        self.person = register_test_learner(username="direct-" + uuid.uuid4().hex)
        self.question = LOApplicationQuestionVersion.objects.get(living_organism=self.owner).version_uuid
        self.service = OrganismApplicationService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now)

    def _command(self, answer):
        now = database_now()
        key = uuid.uuid4().hex
        return SubmitApplicationCommand(
            credential=self.person.credential, living_organism_id=self.owner.organism_id,
            request_reference="direct:" + key, idempotency_key=key, occurred_at=now, effective_at=now,
            question_version_uuid=self.question, answer=answer)

    def _refuse(self, command, words):
        from core.models import OrganismCommandReceipt
        from src.intevia.services.organism_application_service import S015ApplicationRefused

        with self.assertRaisesRegex(S015ApplicationRefused, words, msg="The command must explain this refusal.") as refused:
            self.service.submit_application(command)
        self.assertIn("an Organisation Coordinator", str(refused.exception),
                      "The applicant must be told which office can help.")
        self.assertFalse(Application.objects.filter(applicant=self.person, living_organism=self.owner).exists(),
                         "A refused submission must leave no application.")
        self.assertFalse(OrganismCommandReceipt.objects.filter(
            actor=self.person, idempotency_key=command.idempotency_key).exists(),
            "The intake binding is not a successful application receipt.")

    def _probe_insert(self, command, canonical, probes):
        seen = []

        def direct(execute, sql, params, many, context):
            if sql.lstrip().startswith('INSERT INTO "core_application"'):
                self.assertEqual(params.count(canonical), 1, "Locate exactly one answer in the real insert.")
                position = params.index(canonical)
                for answer, constraint in probes:
                    changed = list(params)
                    changed[position] = answer
                    with self.assertRaises(IntegrityError, msg="Reject a direct write before recording it.") as err:
                        with transaction.atomic():
                            execute(sql, changed, many, context)
                            transaction.set_rollback(True)
                    self.assertEqual(err.exception.__cause__.diag.constraint_name, constraint,
                                     "Only the intended answer guard proves this rejection.")
                    seen.append(constraint)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(direct):
            sent = self.service.submit_application(command)
        self.assertEqual(seen, [name for _, name in probes], "Every raw insert must reach its guard once.")
        return sent

    def test_free_reason(self):
        """U4C-D201: a direct Free submission obeys its package ceiling."""
        self._route("FREE")
        self._refuse(self._command("x" * 1000), "999 characters")
        sent = self._probe_insert(self._command("x" * 999), "x" * 999,
                                  [("x" * 1000, "application_reason_package_limit")])
        self.assertEqual(Application.objects.get(application_uuid=sent.application_uuid).answer, "x" * 999,
                         "Free must admit exactly 999 characters without losing text.")

    def test_beta_reason(self):
        """U4C-D202: a direct complimentary submission obeys its package ceiling."""
        self._route("COMPLIMENTARY_BETA")
        self._refuse(self._command("x" * 10000), "9,999 characters")
        sent = self._probe_insert(self._command("x" * 9999), "x" * 9999,
                                  [("x" * 10000, "application_reason_canonical_length")])
        self.assertEqual(Application.objects.get(application_uuid=sent.application_uuid).answer, "x" * 9999,
                         "The full complimentary reason must survive, including text beyond 4096.")

    def test_bound_reason(self):
        """U4C-D203: only the confirmed question and canonical reason can be recorded and retried."""
        from dataclasses import replace
        from src.intevia.services.organism_command_support import S015CommandReplayMismatch

        self._route("FREE")
        text = "é\n" + "x" * 177 + "🌱"
        command = self._command("  e\u0301\r\n" + "x" * 177 + "🌱  ")
        self._refuse(self._command("  " + text[:-1] + "  "), "Add 1 more character ")
        self._refuse(self._command(" \r\n "), "Add 180 more characters")
        self._refuse(self._command(None), "invalid text")
        self._refuse(replace(self._command(text), question_version_uuid=uuid.uuid4()), "question")
        self._refuse(replace(self._command(text), question_version_uuid=None), "question")
        sent = self._probe_insert(command, text, [
            (candidate, "application_reason_canonical_length") for candidate in (
                text[:-1], " " + text, text + "\u3000", text.replace("é", "e\u0301"),
                text.replace("\n", "\r\n"), text.replace("\n", "\r"),
            )
        ])
        stored = Application.objects.get(application_uuid=sent.application_uuid)
        self.assertEqual((stored.question_version.version_uuid, stored.answer), (self.question, text),
                         "Keep exactly the confirmed question and its 180-character answer.")
        from core.models import CommandIntake, OrganismCommandReceipt
        from core.organism_contract import OrganismAction
        from src.intevia.services import command_intake, organism_application_service as submission

        action = OrganismAction.SUBMIT_APPLICATION
        lookup = dict(actor=self.person, action=action.value, idempotency_key=command.idempotency_key)
        intake = CommandIntake.objects.get(**lookup)
        receipt = OrganismCommandReceipt.objects.get(**lookup)
        fields = dict(actor_identity_id=intake.actor_identity_id, actor_access_epoch=intake.actor_access_epoch,
                      request_reference=command.request_reference, idempotency_key=command.idempotency_key)
        expected_intake = command_intake.intake_fingerprint(
            entry=command_intake.IntakeEntry.SUBMIT_APPLICATION, action=action.value, **fields,
            target={"living_organism_id": self.owner.organism_id}, omitted=(),
            command={"occurred_at": command.occurred_at, "effective_at": command.effective_at,
                     "predecessor_reference": None, "answer": text, "question_version_uuid": self.question})
        expected_receipt = submission._command_payload(
            domain=submission._COMMAND_DOMAIN, schema="s015-application-v1", action=action, **fields,
            occurred_at=command.occurred_at,
            target={"action": action.value, "organism": self.owner.organism_id, "applicant": intake.actor_identity_id},
            command={"effective_at": command.effective_at, "received_at": intake.received_at,
                     "predecessor": None, "answer": text, "question_version_uuid": self.question})
        self.assertEqual((intake.request_fingerprint, receipt.payload_fingerprint),
                         (expected_intake, expected_receipt), "Both fingerprints must bind question and reason.")
        same = self.service.submit_application(replace(command, answer=text))
        self.assertEqual(same.application_uuid, sent.application_uuid, "Equivalent input must replay the first act.")
        for change in ({"answer": text + "x"}, {"question_version_uuid": uuid.uuid4()}):
            with self.assertRaises(S015CommandReplayMismatch, msg="A changed request cannot inherit a receipt."):
                self.service.submit_application(replace(command, **change))
        self.assertEqual(Application.objects.filter(applicant=self.person, living_organism=self.owner).count(), 1,
                         "A retry must leave only one application.")

    def test_unavailable_package(self):
        """U4C-D204: a failed package read refuses rather than guessing a tier."""
        self._route("COMPLIMENTARY_BETA")
        command = self._command("x" * 180)
        seen = []

        def fail_read(execute, sql, params, many, context):
            if "s015_entitlement_limit" in sql and "application_reason_length" in sql:
                seen.append(True)
                return execute("SELECT 1 / 0", None, False, context)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(fail_read):
            self._refuse(command, "could not check the organisation’s limit")
        self.assertEqual(seen, [True], "Reach the real package lookup exactly once.")
        sent = self.service.submit_application(command)
        self.assertTrue(Application.objects.filter(application_uuid=sent.application_uuid,
                                                   applicant=self.person).exists(),
                        "The same admitted request must succeed after the read recovers.")


class _ApplicationReaderCase(TransactionTestCase):
    def setUp(self):
        super().setUp()
        from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
        from src.intevia.services.organism_application_reads import OrganismApplicationReader
        from tests.test_law_acts import ordinary_birth

        self.owner, self.founder = ordinary_birth()
        self.authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
        self.service = OrganismApplicationService(authority=self.authority, clock=database_now)
        self.reader = OrganismApplicationReader(authority=self.authority, clock=database_now)
        self.person = self._new_person()
        self.submission = self._submission(self.person)
        self.key = self.service.submit_application(self.submission).application_uuid

    def _withdraw(self):
        self.withdrawal = WithdrawApplicationCommand(**self._fields(self.person), application_uuid=self.key)
        return self.service.withdraw_application(self.withdrawal)

    def _new_person(self):
        from tests.s015_0021_support import register_test_learner

        return register_test_learner(username="reason-" + uuid.uuid4().hex)

    def _fields(self, person):
        now = database_now()
        key = uuid.uuid4().hex
        return dict(credential=person.credential, request_reference="reason:" + key,
                    idempotency_key=key, occurred_at=now, effective_at=now)

    def _submission(self, person):
        return SubmitApplicationCommand(
            **self._fields(person), living_organism_id=self.owner.organism_id,
            question_version_uuid=LOApplicationQuestionVersion.objects.get(living_organism=self.owner).version_uuid,
            answer=("I would like to help families who are new to the area. I can organise the weekly "
                    "welcome meeting and help the trustees keep track of which families have asked for "
                    "transport and which volunteers are available. My example is " + uuid.uuid4().hex),
        )

    def _claim(self, key):
        self.service.claim_application(ClaimApplicationCommand(**self._fields(self.founder), application_uuid=key))

    def _decide(self, key, outcome):
        self.service.decide_application(DecideApplicationCommand(
            **self._fields(self.founder), application_uuid=key, outcome=outcome))


class WithdrawalDisclosureTests(_ApplicationReaderCase):
    def _appoint_another(self):
        from core import models
        from src.intevia.services import organism_office_consent_service as consent
        from src.intevia.services import organism_role_service as roles

        person = self._new_person()
        key = self.service.submit_application(self._submission(person)).application_uuid
        self._claim(key)
        self._decide(key, "ACCEPT")
        member = models.OrganismMembership.objects.get(living_organism=self.owner, identity=person)
        seat = models.ContextualRoleAssignment.objects.get(
            membership__living_organism=self.owner, membership__identity=self.founder,
            role_definition__scope="LIVING_ORGANISM", role_definition__code="COORDINATOR")
        offices = roles.OrganismRoleService(authority=self.authority, clock=database_now)
        proposal = offices.propose_assignment(roles.ProposeAssignmentCommand(
            **self._fields(self.founder), membership_uuid=member.membership_uuid,
            role_definition_uuid=seat.role_definition.role_uuid, effective_until_state="NOT_ESTABLISHED",
            effective_until=None))
        event = models.ContextualRoleAssignmentStateEvent.objects.get(
            assignment__assignment_uuid=proposal.assignment_uuid, sequence=1)
        consent.OfficeAppointmentConsentService(
            authority=self.authority, clock=database_now
        ).record_office_consent(consent.RecordOfficeConsentCommand(
            **self._fields(person), assignment_uuid=proposal.assignment_uuid,
            proposal_event_uuid=event.event_uuid, action="CONSENT"))
        offices.transition_assignment(roles.TransitionAssignmentCommand(
            **self._fields(self.founder), assignment_uuid=proposal.assignment_uuid,
            action="ASSIGN", resulting_state="ACTIVE", effective_until_state="NONE"))
        return person, offices, proposal.assignment_uuid

    def test_application_capacity(self):
        """U4C-F05. Only officers see why capacity fails, and both time cuts protect new submissions."""
        from types import SimpleNamespace
        from unittest.mock import patch

        from src.intevia.services import cq, organism_application_authority as authority
        from src.intevia.services.organism_authority import S015AuthorityDenied

        lo = self.owner
        visitor = self._new_person()
        link = self.reader.application_link(lo.organism_id, self.founder)
        def status():
            return self.reader.read_application_availability(lo.organism_id, self.founder)

        # Vary input facts only. The normal office checks, decision and SQL projection still run.
        fragment = authority._APPLICATION_CAPACITY
        for before, after, reason in (
            ("vote.enabled", "NULL::boolean", "VOTING_UNKNOWN"),
            ("WHERE seat.role_scope", "WHERE FALSE AND seat.role_scope", "NO_COORDINATOR"),
            ("bool_or(i.access_state", "bool_or(FALSE AND i.access_state", "NO_COORDINATOR_SIGN_IN"),
        ):
            with self.subTest(reason=reason), patch.object(authority, "_APPLICATION_CAPACITY",
                                                          fragment.replace(before, after)):
                self.assertEqual(status(), reason, "The office needs the specific reason for unavailable capacity.")
                self.assertIsNone(self.reader.read_apply_target(link, visitor),
                                  "The applicant must receive neither the cause nor any organisation details.")
        for automatic, route in ((True, "LO"), (False, "APPLICATION_CIRCLE")):
            choice = SimpleNamespace(applications_open=True, automatic_acceptance=automatic,
                                     processing_responsibility=route)
            with patch.object(authority, "_effective_version", return_value=choice):
                self.assertEqual(status(), "NOT_MANUAL", "Only the manual organisation route is supported.")
        existing = self.reader.read_apply_target(link, self.person)
        self.assertIsNotNone(existing, "The applicant must be able to follow an open shared link.")
        self.assertEqual(existing.state, "APPLIED",
                         "A shared link must recognise the applicant's own waiting case.")
        user = self.founder.credential
        with transaction.atomic():
            type(user).objects.filter(pk=user.pk).update(is_active=False)
            self.assertIsNone(self.reader.read_apply_target(link, visitor),
                              "Voting off cannot open a route without an officer able to act.")
            transaction.set_rollback(True)
        self.assertIsNotNone(self.reader.read_apply_target(link, visitor),
                             "The same link must work as soon as someone can act again.")
        self._appoint_another()
        self.assertIsNotNone(self.reader.read_apply_target(link, visitor),
                             "Voting off permits more than one eligible Coordinator.")
        earlier = self._submission(visitor)
        cq.change_settings(credential=self.founder.credential, organism_uuid=lo.organism_id,
                           request_uuid=uuid.uuid4(), predecessor=None, changes={"enabled": True})
        self.assertIsNone(self.reader.read_apply_target(link, visitor),
                          "Two eligible officers cannot use the sole-officer route while voting is on.")
        self.assertEqual(status(), "VOTE_REQUIRED", "Multiple qualifying seats require a vote when enabled.")
        with self.assertRaises(S015AuthorityDenied, msg="Direct submission must recheck capacity.") as denied:
            self.service.submit_application(self._submission(visitor))
        self.assertEqual(denied.exception.refusal_code.value, "C_GATEWAY_NOT_OPEN",
                         "The command must decline specifically for the unavailable route.")
        now = database_now()
        self.assertTrue(authority._manual_applications_ready(connection.alias, lo, earlier.effective_at, now),
                        "The earlier command must start at a cut where the manual route was available.")
        with self.assertRaises(S015AuthorityDenied, msg="An earlier open cut cannot override current voting.") as stale:
            self.service.submit_application(earlier)
        self.assertEqual(stale.exception.refusal_code.value, "C_GATEWAY_NOT_OPEN",
                         "The second cut must refuse the previously eligible submission for route capacity.")
        self.assertEqual(self.reader.read_my_applications(self.person).attempts[0].application_uuid, self.key,
                         "Losing the route must leave the existing case with its applicant.")


    def _hidden(self, person):
        view = self.reader.read_application(self.key, person)
        self.assertEqual(view.application_uuid, self.key, "The reader must still return the right application.")
        self.assertIsNone(view.answer, "A withdrawn application must have no visible reason.")
        self.assertNotIn(self.submission.answer, repr(asdict(view)), "No other view field may return the reason.")

    def test_applicant(self):
        """U4C-B01: withdrawal hides the applicant's own reason without erasing the record."""
        self.assertEqual(self.reader.read_application(self.key, self.person).answer, self.submission.answer,
                         "The applicant must see the original reason before withdrawal.")
        self._withdraw()
        self._hidden(self.person)
        self.assertEqual(Application.objects.get(application_uuid=self.key).answer, self.submission.answer,
                         "Withdrawal must preserve the submitted reason in the record.")

    def test_holder(self):
        """U4C-B02: holding the claim does not preserve access to a withdrawn reason."""
        self._claim(self.key)
        self.assertEqual(self.reader.read_application(self.key, self.founder).answer, self.submission.answer,
                         "The current holder must be able to read the live application.")
        self._withdraw()
        self._hidden(self.founder)

    def test_later_officer(self):
        """U4C-B03: a later Coordinator sees a live reason but not an earlier withdrawal."""
        self._withdraw()
        other = self._submission(self._new_person())
        live = self.service.submit_application(other).application_uuid
        officer, _, _ = self._appoint_another()
        self.assertEqual(self.reader.read_application(live, officer).answer, other.answer,
                         "A later officer must see the live reason submitted before appointment.")
        self._hidden(officer)

    def test_wrong_organisation(self):
        """U4C-B04: another organisation's Coordinator has no access to the application."""
        from src.intevia.services.organism_application_service import S015ApplicationRefused
        from tests.test_law_acts import ordinary_birth

        other, outsider = ordinary_birth()
        with self.assertRaises(S015ApplicationRefused, msg="An outside officer must not open this queue."):
            self.reader.read_application_queue(self.owner.organism_id, outsider)
        self.assertEqual(self.reader.read_application_queue(other.organism_id, outsider).items, (),
                         "A valid office in a different organisation must not collect this application.")
        from src.intevia.services.organism_application_service import S015ApplicationNotFound

        with self.assertRaises(S015ApplicationNotFound, msg="A foreign attempt cannot locate a queue page."):
            self.reader.read_application_queue(other.organism_id, outsider, after=self.key)
        for phase in ("live", "withdrawn"):
            if phase == "withdrawn":
                self._withdraw()
            for read in (self.reader.read_application, self.reader.read_application_history):
                with self.assertRaises(S015ApplicationRefused, msg=f"Another organisation must not see a {phase} case."):
                    read(self.key, outsider)

    def test_receipt_and_replay(self):
        """U4C-B05: retrying either command cannot return the withdrawn reason."""
        from core.models import OrganismCommandReceipt

        from src.intevia.services.organism_application_service import _reason_maximum

        cut = database_now()
        with connection.cursor() as cursor:
            cursor.execute("SELECT kind, value FROM public.s015_entitlement_limit(%s, 'application_reason_length', %s)",
                           [self.owner.organism_id, cut])
            selected = cursor.fetchall()
        self.assertEqual(selected, [("LIMIT", _reason_maximum(connection.alias, self.owner.organism_id, cut))],
                         "The submission limit must agree with the engine at the same cut.")
        first = self._withdraw()
        submitted = self.service.submit_application(self.submission)
        replayed = self.service.withdraw_application(self.withdrawal)
        self.assertEqual(submitted.application_uuid, self.key, "A retry must identify the original application.")
        receipts = list(OrganismCommandReceipt.objects.filter(
            actor=self.person, idempotency_key__in=[self.submission.idempotency_key, self.withdrawal.idempotency_key]
        ).values_list("result_payload", flat=True))
        self.assertEqual(len(receipts), 2, "There must be exactly one receipt per original command.")
        for payload in [*receipts, asdict(first), asdict(submitted), asdict(replayed)]:
            self.assertNotIn(self.submission.answer, repr(payload), "Receipts and replay must never carry the reason.")
        self.assertEqual(replayed.lineage_reference, first.lineage_reference,
                         "A retry must identify the original withdrawal.")
        self._hidden(self.person)

    def test_history(self):
        """U4C-B06: the withdrawn case's history remains readable without the reason."""
        self._withdraw()
        for person in (self.person, self.founder):
            history = self.reader.read_application_history(self.key, person)
            self.assertEqual([row.resulting_state for row in history], ["SUBMITTED", "WITHDRAWN"],
                             "History must retain both acts in order.")
            self.assertNotIn(self.submission.answer, repr([asdict(row) for row in history]),
                             "History must not re-expose a withdrawn reason.")

    def test_withdraw_during_read(self):
        """U4C-B07: withdrawal after the initial audience check hides the reason on that read."""
        from unittest.mock import patch

        resolve = self.reader._actor_ref
        withdrawals = []

        def resolve_then_withdraw(identity_id):
            ref = resolve(identity_id)
            withdrawals.append(self._withdraw().application_uuid)
            return ref

        with patch.object(self.reader, "_actor_ref", side_effect=resolve_then_withdraw):
            view = self.reader.read_application(self.key, self.founder)
        self.assertEqual(ApplicationWithdrawal.objects.filter(application__application_uuid=self.key).count(), 1,
                         "The withdrawal must be recorded for this application.")
        self.assertEqual(withdrawals, [self.key], "The single withdrawal must have committed during the read.")
        self.assertIsNone(view.answer, "An earlier application lookup cannot restore the withdrawn reason.")

    def test_office_ends_during_read(self):
        """U4C-B08: losing office ends access to both the reason and the queue."""
        from unittest.mock import patch

        from src.intevia.services import organism_role_service as roles
        from src.intevia.services.organism_application_service import S015ApplicationRefused

        person, offices, assignment = self._appoint_another()
        resolve = self.reader._actor_ref
        ended = []

        def resolve_then_end(identity_id):
            ref = resolve(identity_id)
            offices.transition_assignment(roles.TransitionAssignmentCommand(
                **self._fields(person), assignment_uuid=assignment, action="END", resulting_state="ENDED"))
            ended.append(assignment)
            return ref

        with patch.object(self.reader, "_actor_ref", side_effect=resolve_then_end):
            with self.assertRaises(S015ApplicationRefused, msg="A former officer must not receive the reason."):
                self.reader.read_application(self.key, person)
        self.assertEqual(ended, [assignment], "The reader must have reached the real office ending.")

        with patch.object(self.reader, "_queue_records", wraps=self.reader._queue_records) as select:
            with self.assertRaises(S015ApplicationRefused, msg="A former officer cannot open the queue.") as err:
                self.reader.read_application_queue(self.owner.organism_id, person)
        self.assertEqual(str(err.exception), "Access to this organisation's application processing is required.",
                         "The office check must refuse access.")
        self.assertFalse(select.called, "A former officer must be refused before selecting any queue rows.")

    def test_old_snapshot(self):
        """U4C-B09: a transaction with a fixed snapshot cannot release a possibly stale reason."""
        from src.intevia.services.organism_application_service import S015ApplicationRefused

        with transaction.atomic():
            view = self.reader.read_application(self.key, self.person)
            self.assertEqual(view.answer, self.submission.answer,
                             "A normal transaction must return the current reason.")

        for level in ("REPEATABLE READ", "SERIALIZABLE"):
            with self.subTest(level=level), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
                with self.assertRaises(S015ApplicationRefused,
                                       msg="A fixed snapshot must refuse this read.") as caught:
                    self.reader.read_application(self.key, self.person)
                self.assertEqual(str(caught.exception),
                                 "This read needs current records. Run it outside a fixed-snapshot transaction.",
                                 "The refusal must identify the fixed snapshot, not an access failure.")

    def test_decision_is_not_withdrawal(self):
        """U4C-B10: a decline does not hide a reason from its authorised readers."""
        self._claim(self.key)
        self._decide(self.key, "DECLINE")
        for person in (self.person, self.founder):
            self.assertEqual(self.reader.read_application(self.key, person).answer, self.submission.answer,
                             "A decision alone must leave the reason visible to authorised readers.")


class ApplicationQueueTests(_ApplicationReaderCase):
    def test_queue_names(self):
        """U4C-C203: severance removes both names without hiding or transferring the assignment."""
        from django.db import connection

        self._claim(self.key)
        with connection.cursor() as cursor:
            for person, name in ((self.person, "Alex Spring"), (self.founder, "Robin Winter")):
                cursor.execute("UPDATE public.core_identityresolution SET display_name=%s WHERE identity_id=%s",
                               [name, person.pk])
        before, = self.reader.read_application_queue(self.owner.organism_id, self.founder).items
        self.assertEqual((before.applicant.display_name, before.holder.display_name), ("Alex Spring", "Robin Winter"),
                         "Both names must come from their current resolutions.")
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id IN (%s, %s)",
                           [self.person.pk, self.founder.pk])
            cursor.execute("SELECT count(*) FROM public.core_identityresolutionsevered WHERE identity_id IN (%s, %s)",
                           [self.person.pk, self.founder.pk])
            self.assertEqual(cursor.fetchone()[0], 2, "Both name links must actually have been severed.")
        after, = self.reader.read_application_queue(self.owner.organism_id, self.founder).items
        self.assertEqual((after.application_uuid, after.held_by_me, after.status), (self.key, True, "CLAIMED"),
                         "Losing the names must not remove the case or change who holds it.")
        for ref in (after.applicant, after.holder):
            self.assertEqual((ref.resolution, ref.display_name), ("SEVERED", None),
                             "A severed person must have no name, including a fallback name.")

    def test_queue_work(self):
        """U4C-C204: pages preserve exactly the open cases and their current claim evidence."""
        from src.intevia.services.organism_application_service import S015ApplicationRefused

        def page(**kwargs):
            return self.reader.read_application_queue(self.owner.organism_id, self.founder, **kwargs)

        second = self.service.submit_application(self._submission(self._new_person())).application_uuid
        self._claim(second)
        claim = CSAAssignment.objects.get(application__application_uuid=second)
        third = self.service.submit_application(self._submission(self._new_person())).application_uuid
        first = page(limit=1)
        self.assertEqual([(r.application_uuid, r.status, r.holder, r.due_at) for r in first.items],
                         [(self.key, "WAITING", None, None)], "The oldest case must be first and unassigned.")
        self.assertEqual(first.next_after, self.key, "Continue after the last case shown.")
        self.assertNotIn(self.submission.answer, repr(asdict(first)), "The waiting list must never carry the reason.")
        self._withdraw()
        last = page(after=first.next_after, limit=1)
        self.assertEqual([(r.application_uuid, r.status, r.held_by_me, r.due_at, r.overdue) for r in last.items],
                         [(second, "CLAIMED", True, claim.completion_due_at, False)],
                         "Closing the boundary must leave exactly the later live claim with its own due date.")
        self.assertEqual(last.next_after, second, "The third case must still follow the claim.")
        self._decide(second, "DECLINE")
        self.assertEqual([(r.application_uuid, r.status) for r in page(limit=20).items],
                         [(third, "WAITING")], "Only the third case should remain after withdrawal and decision.")
        for invalid in (0, True, 21):
            with self.assertRaises(S015ApplicationRefused, msg="Invalid queue limits must be refused."):
                page(limit=invalid)


class MyApplicationsTests(_ApplicationReaderCase):
    def test_own_only(self):
        """U4C-C101: an applicant's list excludes every other person's attempts."""
        other = self._new_person()
        self.service.submit_application(self._submission(other))
        page = self.reader.read_my_applications(self.person)
        self.assertEqual([row.application_uuid for row in page.attempts], [self.key],
                         "Only the signed-in applicant's attempt should be listed.")
        self.assertIsNone(page.next_before, "Someone else's attempt must not create another page.")

    def test_inactive(self):
        """U4C-C102: a previously active applicant loses list access on restriction."""
        from src.intevia.services.organism_application_service import S015ApplicationRefused

        self.assertTrue(self.reader.read_my_applications(self.person).attempts,
                        "The active applicant must have a real result before restriction.")
        from unittest.mock import patch
        from src.intevia.services.identity_service import IdentityLifecycleService

        append = IdentityLifecycleService._transition

        def check_saved_state(**fields):
            # Inside the real transaction, the epoch already matches the
            # saved object and the previous transition still says active.
            with self.assertRaises(S015ApplicationRefused, msg="Stored restriction alone must bar the list.") as denied:
                self.reader.read_my_applications(fields["identity"])
            self.assertEqual(str(denied.exception), "Your account must still be active to read your applications.",
                             "The stored account state must stop the read before the transition is appended.")
            return append(**fields)

        with patch.object(IdentityLifecycleService, "_transition", side_effect=check_saved_state) as observed:
            event = IdentityLifecycleService.change_access(
                identity_id=self.person.identity_id, action=IdentityTransition.Action.RESTRICT,
                requesting_actor=self.founder, authority_reference="test:account-review",
                technical_executor="identity-service", evidence_reference="test:review-C102",
                reason_category=IdentityTransition.ReasonCategory.ACCESS_REVIEW,
                correlation_id=uuid.uuid4(), occurred_at=database_now(),
            )
        self.assertEqual(observed.call_count, 1, "One restriction must have reached the transition writer.")
        self.assertEqual(event.resulting_state, Identity.AccessState.RESTRICTED,
                         "The recorded restriction must precede the stale read.")
        with self.assertRaises(S015ApplicationRefused, msg="The old identity object must no longer grant access.") as err:
            self.reader.read_my_applications(self.person)
        self.assertEqual(str(err.exception), "Your account must still be active to read your applications.",
                         "The current account check must refuse the stale identity.")

    def test_officer_is_not_applicant(self):
        """U4C-C103: an officer cannot use another person's attempt on either personal route."""
        from src.intevia.services.organism_application_service import S015ApplicationNotFound

        self.assertEqual(self.reader.read_application(self.key, self.founder).answer, self.submission.answer,
                         "The officer must qualify for the separate processing read.")
        for boundary in (self.key, uuid.uuid4()):
            with self.assertRaises(S015ApplicationNotFound, msg="Both boundaries must be unavailable.") as err:
                self.reader.read_my_applications(self.founder, before=boundary)
            self.assertEqual(str(err.exception), "application not found",
                             "A private application and an unknown one must be indistinguishable.")
        with self.assertRaises(S015ApplicationNotFound, msg="Personal detail must require ownership."):
            self.reader.read_my_application(self.key, self.founder)

    def test_attempt_boundaries(self):
        """U4C-C104: reapplying preserves distinct attempts on strictly separated pages."""
        from dataclasses import replace

        self._withdraw()
        second = self.service.submit_application(replace(self._submission(self.person),
                                                         predecessor_reference=self.key))
        page = self.reader.read_my_applications(self.person, limit=1)
        self.assertEqual([(r.application_uuid, r.status) for r in page.attempts],
                         [(second.application_uuid, "WAITING")], "The new submission must be first and waiting.")
        self.assertEqual(page.next_before, second.application_uuid, "The boundary must name the last shown attempt.")
        older = self.reader.read_my_applications(self.person, before=page.next_before, limit=1)
        self.assertEqual([(r.application_uuid, r.status) for r in older.attempts],
                         [(self.key, "WITHDRAWN")], "The next page must contain just the earlier withdrawal.")
        self.assertIsNone(older.next_before, "The oldest attempt must end the list.")

    def test_no_preview(self):
        """U4C-C106: only live personal detail may disclose the reason."""
        page = self.reader.read_my_applications(self.person)
        self.assertEqual(len(page.attempts), 1, "The privacy check requires a visible attempt.")
        self.assertNotIn(self.submission.answer, repr(asdict(page)), "No list field may carry the reason.")
        self.assertEqual(self.reader.read_my_application(self.key, self.person).answer, self.submission.answer,
                         "Only the authorised detail should show this live reason.")
        self._withdraw()
        detail = self.reader.read_my_application(self.key, self.person)
        self.assertEqual(detail.application_uuid, self.key, "The withdrawal must still be findable.")
        self.assertIsNone(detail.answer, "Personal detail must not revive a withdrawn reason.")

    def test_claim_evidence(self):
        """U4C-C107: a live claim displays its own recorded deadline and no membership grant."""
        from core.models import CSAAssignment

        self._claim(self.key)
        claim = CSAAssignment.objects.get(application__application_uuid=self.key)
        row, = self.reader.read_my_applications(self.person).attempts
        self.assertEqual((row.status, row.due_at, row.overdue, row.can_open_organisation),
                         ("CLAIMED", claim.completion_due_at, False, False),
                         "A claim must carry the recorded due date without admitting the applicant.")

    def test_decline(self):
        """U4C-C108: a decline supersedes the claim without conferring access."""
        self._claim(self.key)
        self._decide(self.key, "DECLINE")
        row, = self.reader.read_my_applications(self.person).attempts
        self.assertEqual((row.status, row.due_at, row.can_open_organisation), ("DECLINE", None, False),
                         "A declined case must no longer appear claimed or grant member access.")

    def test_ended_membership(self):
        """U4C-C109: leaving ends the route into the organisation without erasing acceptance."""
        from core.models import OrganismMembership
        from src.intevia.services.organism_membership_service import LeaveOrganismCommand, OrganismMembershipService

        self._claim(self.key)
        self._decide(self.key, "ACCEPT")
        admitted, = self.reader.read_my_applications(self.person).attempts
        self.assertEqual((admitted.status, admitted.can_open_organisation), ("ACCEPT", True),
                         "The recorded admission and live membership must permit opening the organisation.")
        member = OrganismMembership.objects.get(identity=self.person, living_organism=self.owner)
        OrganismMembershipService(authority=self.authority, clock=database_now).leave_organism(
            LeaveOrganismCommand(**self._fields(self.person), membership_uuid=member.membership_uuid,
                                 confirmed=True, reason_class="VOLUNTARY"))
        former, = self.reader.read_my_applications(self.person).attempts
        self.assertEqual((former.application_uuid, former.status, former.can_open_organisation),
                         (self.key, "ACCEPT", False), "Past acceptance must not reopen a membership that ended.")

    def test_page_cap(self):
        """U4C-C112: callers cannot lift the twenty-attempt limit."""
        from src.intevia.services.organism_application_service import S015ApplicationRefused

        self.assertTrue(self.reader.read_my_applications(self.person, limit=20).attempts,
                        "The largest permitted page must still be readable.")
        for limit in (21, 0, -1, True):
            with self.assertRaises(S015ApplicationRefused, msg="An invalid page size must be refused.") as err:
                self.reader.read_my_applications(self.person, limit=limit)
            self.assertEqual(str(err.exception), "Choose a page size from 1 to 20.",
                             "The page-size guard must be the reason for refusal.")
