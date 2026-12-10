"""Witness the committed application audience, delivery and recall."""
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch

from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import application_notices as notices
from src.intevia.services import organism_application_service as gateway
from tests import cq_authority_support as boards
from tests import s015_0021_support as support
from tests import test_law_acts as fixtures
from tests import test_seed_o24_application_terminal_finality as cases


class _StopBeforeCommit(Exception):
    pass


class ApplicationNoticeTests(TransactionTestCase):
    _new_person = cases._ApplicationReaderCase._new_person
    _fields = cases._ApplicationReaderCase._fields
    _submission = cases._ApplicationReaderCase._submission
    _claim = cases._ApplicationReaderCase._claim
    _decide = cases._ApplicationReaderCase._decide
    _appoint_another = cases.WithdrawalDisclosureTests._appoint_another

    def _start(self, *, pause=True):
        if pause:
            queue = patch.object(notices, "deliver_pending")
            queue.start()
            self.resume = queue.stop
            self.addCleanup(queue.stop)
        self.owner, self.founder = fixtures.ordinary_birth()
        self.authority = boards.authority()
        self.service = gateway.OrganismApplicationService(authority=self.authority, clock=support.database_now)
        self.person = self._new_person()
        self.question = models.LOApplicationQuestionVersion.objects.get(living_organism=self.owner).question_text

    def _rows(self, key):
        return list(models.ApplicationNoticeRecipient.objects.filter(
            event__application_lineage__application__application_uuid=key
        ).order_by("pk").values_list("event__resulting_state", "kind", "identity_id", "delivered_at"))

    def _snapshot(self):
        return (list(models.ApplicationNoticeRecipient.objects.order_by("pk").values_list(
                    "pk", "event_id", "kind", "identity_id", "delivered_at")),
                list(models.ApplicationLineageEvent.objects.order_by("pk").values_list("pk", flat=True)))

    def _exercise(self, operation, command, expected):
        before = self._snapshot()
        logger = logging.getLogger(gateway.__name__)
        original = self.service._finish
        checked = []

        def interrupt(**values):
            key = values["application"].application_uuid
            self.assertCountEqual(self._rows(key), expected,
                                  "All candidates must already exist before this command can commit.")
            original(**values)
            checked.append(True)
            raise _StopBeforeCommit()

        with patch.object(logger, "warning", wraps=logger.warning) as warnings:
            with patch.object(self.service, "_finish", side_effect=interrupt):
                with self.assertRaises(_StopBeforeCommit, msg="The test must interrupt the actual receipt path."):
                    operation(command)
            self.assertEqual(checked, [True], "Reach the receipt exactly once before the deliberate rollback.")
            self.assertEqual(self._snapshot(), before, "A rollback must leave neither an event nor a candidate.")
            self.assertFalse(models.OrganismCommandReceipt.objects.filter(
                idempotency_key=command.idempotency_key).exists(), "The failed act cannot leave a success receipt.")
            first = operation(command)
            recorded = self._snapshot()
            replay = operation(command)
            self.assertEqual(self._snapshot(), recorded, "A retry must not replace or duplicate any event or notice.")
            self.assertEqual(first.application_uuid, replay.application_uuid, "A retry must identify the same case.")
            self.assertCountEqual(self._rows(first.application_uuid), expected,
                                  "Persist exactly the pending identities for this event and kind.")
            receipt = models.OrganismCommandReceipt.objects.get(idempotency_key=command.idempotency_key)
            observed = repr((recorded, asdict(first), asdict(replay), receipt.result_payload, warnings.call_args_list))
            self.assertFalse(any(value in observed for value in (self.submission.answer, self.question)),
                             "No reason or question belongs in notices, results, receipts or service warnings.")
        return first.application_uuid

    def test_officers_and_withdrawal(self):
        """U4C-J101. All able officers get work, but an unsent candidate does not count as someone told."""
        self._start()
        peer, _, _ = self._appoint_another()
        self.submission = self._submission(self.person)
        incoming = [("SUBMITTED", "NEW_APPLICATION", who.pk, None) for who in (self.founder, peer)]
        key = self._exercise(self.service.submit_application, self.submission, incoming)
        self._claim(key)
        command = gateway.WithdrawApplicationCommand(**self._fields(self.person), application_uuid=key)
        self._exercise(self.service.withdraw_application, command, incoming + [
            ("WITHDRAWN", "WITHDRAWAL", self.person.pk, None),
            ("WITHDRAWN", "WITHDRAWAL", self.founder.pk, None),
        ])

    def test_manual_welcome(self):
        """U4C-J102. Manual admission records the applicant's outcome and welcome on the same acceptance."""
        self._start()
        self.submission = self._submission(self.person)
        key = self.service.submit_application(self.submission).application_uuid
        self._claim(key)
        command = gateway.DecideApplicationCommand(**self._fields(self.founder), application_uuid=key, outcome="ACCEPT")
        self._exercise(self.service.decide_application, command, [
            ("SUBMITTED", "NEW_APPLICATION", self.founder.pk, None),
            ("ACCEPTED", "OUTCOME", self.person.pk, None),
            ("ACCEPTED", "WELCOME", self.person.pk, None),
        ])
        self._admission(key, "LO_CSA")

    def _admission(self, key, route):
        rows = models.ApplicationNoticeRecipient.objects.filter(
            event__application_lineage__application__application_uuid=key, kind__in=("OUTCOME", "WELCOME"))
        self.assertEqual(rows.values("event_id").distinct().count(), 1,
                         "The welcome and outcome must share one acceptance event.")
        self.assertTrue(models.ApplicationDecisionEffect.objects.filter(
            decision__application__application_uuid=key, decision__route=route, decision__outcome="ACCEPT",
            transition__membership__identity=self.person, transition__membership__living_organism=self.owner,
            transition__resulting_state="ACTIVE").exists(),
            "A welcome needs the actual membership admission for this applicant and organisation.")

    def test_decline_and_record_guards(self):
        """U4C-J103. Decline has no welcome and a caller cannot add recipients or mark them served."""
        self._start()
        self.submission = self._submission(self.person)
        key = self.service.submit_application(self.submission).application_uuid
        self._claim(key)
        command = gateway.DecideApplicationCommand(**self._fields(self.founder), application_uuid=key, outcome="DECLINE")
        self._exercise(self.service.decide_application, command, [
            ("SUBMITTED", "NEW_APPLICATION", self.founder.pk, None),
            ("DECLINED", "OUTCOME", self.person.pk, None),
        ])
        records = models.ApplicationNoticeRecipient.objects
        self.assertEqual({field.attname for field in records.model._meta.concrete_fields},
                         {"id", "event_id", "identity_id", "kind", "delivered_at", "recording_xid"},
                         "The record must contain only keys, kind, transaction provenance and the delivery marker.")
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(cursor, records.model._meta.db_table)
        self.assertTrue(any(row["unique"] and row["columns"] == ["event_id", "kind", "identity_id"]
                            for row in constraints.values()),
                        "The database must enforce one row per event, kind and identity.")
        notice = records.get(event__application_lineage__application__application_uuid=key, kind="OUTCOME")
        with self.assertRaisesRegex(IntegrityError, "APPLICATION_NOTICE_EVENT_REQUIRED",
                                    msg="No writer can invent a welcome for a decline."):
            with transaction.atomic():
                records.bulk_create([records.model(event_id=notice.event_id, identity=self.founder, kind="WELCOME")])
        with self.assertRaisesRegex(IntegrityError, "APPLICATION_NOTICE_IMMUTABLE",
                                    msg="A candidate is not proof of delivery."):
            with transaction.atomic():
                records.filter(pk=notice.pk).update(delivered_at=support.database_now())
        with self.assertRaisesRegex(IntegrityError, "APPLICATION_NOTICE_IMMUTABLE",
                                    msg="An ordinary delete cannot erase the pending evidence."):
            with transaction.atomic():
                records.filter(pk=notice.pk).delete()
    test_decline_and_record_guards.ISOLATION_FULL_CAPTURE = True

    def test_automatic_welcome(self):
        """U4C-J104. CARE is required and automatic admission records a welcome without manual work."""
        self._start()
        executor = self._new_person()
        care = SimpleNamespace(identity_for=lambda organism: executor)
        enabled = gateway.OrganismApplicationService(authority=self.authority, clock=support.database_now,
                                                     care_executor=care)
        action = OrganismAction.EFFECT_APPLICATION_SETTINGS

        def args():
            return dict(**self._fields(self.founder), living_organism_id=self.owner.organism_id, action=action)

        draft = enabled.save_gateway_draft(gateway.GatewayDraftCommand(**args(), fields=dict(
            applications_open=True, automatic_acceptance=True, processing_responsibility="LO")))
        with self.assertRaisesRegex(gateway.S015ApplicationRefused, "CARE executor",
                                    msg="Building the welcome must not bypass the CARE requirement."):
            self.service.effect_gateway_version(gateway.EffectGatewayVersionCommand(
                **args(), version_uuid=draft.version_uuid))
        enabled.effect_gateway_version(gateway.EffectGatewayVersionCommand(**args(), version_uuid=draft.version_uuid))
        self.service = enabled
        self.submission = self._submission(self.person)
        key = self._exercise(enabled.submit_application, self.submission, [
            ("ACCEPTED", "OUTCOME", self.person.pk, None),
            ("ACCEPTED", "WELCOME", self.person.pk, None),
        ])
        self._admission(key, "LO_AUTOMATIC")
        self.resume()
        enabled.submit_application(self.submission)
        self.assertCountEqual(self._kinds(key, self.person), ["OUTCOME", "WELCOME"],
                              "The committed automatic admission must recover both addressed notices.")

    def _kinds(self, key, person):
        return [row.kind for row in notices.read_notices(person.credential) if row.application_uuid == key]

    def _receipts(self, key):
        return models.ApplicationNoticeDispatch.objects.filter(
            recipient__event__application_lineage__application__application_uuid=key)

    def _settled(self, key):
        return list(self._receipts(key).order_by("recipient_id").values_list(
            "recipient__identity_id", "recipient__kind", "disposition"))

    def _withdraw(self, key):
        return self.service.withdraw_application(gateway.WithdrawApplicationCommand(
            **self._fields(self.person), application_uuid=key))

    def test_told_peer_and_holder(self):
        """U4C-J201. Withdrawal reaches a told peer, the holder once and the applicant, with no stale work."""
        self._start(pause=False)
        peer, _, _ = self._appoint_another()
        key = self.service.submit_application(self._submission(self.person)).application_uuid
        for officer in (peer, self.founder):
            self.assertEqual(self._kinds(key, officer), ["NEW_APPLICATION"],
                             "Each eligible officer must receive one committed application.")
        self.assertEqual(self._kinds(key, self.person), [], "An applicant cannot see a Coordinator's work.")
        self._claim(key)
        self._withdraw(key)
        for viewer in (self.person, self.founder, peer):
            self.assertEqual(self._kinds(key, viewer), ["WITHDRAWAL"],
                             "After withdrawal only one receipt may remain visible to each entitled person.")
        self.assertCountEqual(self._settled(key), [
            (officer.pk, "NEW_APPLICATION", "DELIVERED") for officer in (peer, self.founder)
        ] + [(viewer.pk, "WITHDRAWAL", "DELIVERED") for viewer in (peer, self.founder, self.person)],
            "Keep both original receipts even after the work disappears. Deduplicate the holder.")

    def test_office_lost_before_send(self):
        """U4C-J202. Loss of office recalls pending work and removes access to earlier deliveries."""
        from src.intevia.services import organism_role_service as roles

        self._start(pause=False)
        peer, offices, assignment = self._appoint_another()
        earlier = self.service.submit_application(self._submission(self.person)).application_uuid
        self.assertEqual(self._kinds(earlier, peer), ["NEW_APPLICATION"], "Begin with real access to earlier work.")
        with patch.object(notices, "deliver_pending"):
            key = self.service.submit_application(self._submission(self._new_person())).application_uuid
        offices.transition_assignment(roles.TransitionAssignmentCommand(
            **self._fields(peer), assignment_uuid=assignment, action="END", resulting_state="ENDED"))
        notices.deliver_pending(key)
        self.assertCountEqual(self._settled(key), [
            (peer.pk, "NEW_APPLICATION", "RECALLED"), (self.founder.pk, "NEW_APPLICATION", "DELIVERED")],
            "Losing office must recall only that person's pending candidate.")
        self.assertEqual(self._kinds(earlier, peer) + self._kinds(key, peer), [],
                         "An earlier delivery cannot preserve access after office ends.")

    def test_replacement_before_send(self):
        """U4C-J203. A successor takes over before dispatch and alone receives the holder's withdrawal."""
        from tests import test_c3_lifecycle as lifecycle

        case = lifecycle.LifecycleTests("test_replacement_retains_original_rule_after_change")
        self.addCleanup(case.doCleanups)
        with patch.object(notices, "deliver_pending"):
            case.setUp()
            self.addCleanup(case.fx.doCleanups)
            app = case.claim.application
            key = app.application_uuid
            case.aside()
            successor, _ = case.nominee()
            case.reassign(successor)
        self.assertTrue(models.CSAAssignment.objects.filter(
            replaces=case.claim, assignee_membership__identity=successor).exists(),
            "Establish an actual successor before releasing the queued send.")
        notices.deliver_pending(key)
        self.assertEqual(self._settled(key), [(case.holder.pk, "NEW_APPLICATION", "RECALLED")],
                         "The original holder still has office but the work has passed to another person.")
        self.person = app.applicant
        self.service = gateway.OrganismApplicationService(authority=boards.authority(), clock=support.database_now)
        self._withdraw(key)
        self.assertEqual(self._kinds(key, successor), ["WITHDRAWAL"], "The current holder needs the withdrawal.")
        self.assertEqual(self._kinds(key, case.holder), [], "A replaced and untold holder has no receipt.")

    def test_nonmember_outcome(self):
        """U4C-J204. A declined applicant sees their outcome without a membership or private text."""
        self._start(pause=False)
        command = self._submission(self.person)
        key = self.service.submit_application(command).application_uuid
        self._claim(key)
        self._decide(key, "DECLINE")
        self.assertFalse(models.OrganismMembership.objects.filter(identity=self.person, living_organism=self.owner).exists(),
                         "This applicant must have no membership.")
        rows = [row for row in notices.read_notices(self.person.credential) if row.application_uuid == key]
        self.assertEqual([(row.kind, row.resulting_state) for row in rows], [("OUTCOME", "DECLINED")],
                         "The applicant must see the committed decline and no welcome.")
        self.assertEqual(self._kinds(key, self.founder), [], "The former work and the private outcome stay hidden.")
        self.assertEqual(set(rows[0]._fields), {"event_uuid", "organism_id", "application_uuid", "kind",
                                                "resulting_state", "delivered_at"},
                         "Return only the addressed event and its delivery facts.")
        self.assertEqual({f.attname for f in models.ApplicationNoticeDispatch._meta.concrete_fields},
                         {"recipient_id", "recorded_at", "disposition"}, "No free text belongs in dispatch storage.")
        observed = repr((rows, list(self._receipts(key).values())))
        self.assertFalse(any(value in observed for value in (command.answer, self.question)),
                         "Neither the applicant's words nor the question may travel with the notice.")

    def _sender(self, candidate, ready):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '15s'")
                cursor.execute("SELECT pg_backend_pid()")
                ready.put(cursor.fetchone()[0])
            return notices._dispatch(candidate, using="default")
        finally:
            connections.close_all()

    def _blocked(self, ready, count):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            blocker = cursor.fetchone()[0]
        senders = [ready.get(timeout=5) for _ in range(count)]
        self.assertEqual(len(set(senders + [blocker])), count + 1, "Use a different connection for each actor.")
        try:
            cases.ApplicationTerminalFinalityTests._wait_for_contenders_at_application_lock(self, blocker, senders)
        except TimeoutError:
            self.fail("All competing senders must wait for this transaction's lock before deciding.")

    def test_send_competition(self):
        """U4C-J205. Two independent senders compete for one pending receipt and exactly one publishes."""
        self._start()
        key = self.service.submit_application(self._submission(self.person)).application_uuid
        candidate = models.ApplicationNoticeRecipient.objects.get(
            event__application_lineage__application__application_uuid=key).pk
        ready = Queue()
        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                models.Application.objects.select_for_update().get(application_uuid=key)
                jobs = [pool.submit(self._sender, candidate, ready) for _ in range(2)]
                self._blocked(ready, 2)
            results = [job.result(timeout=10) for job in jobs]
        self.assertCountEqual(results, ["DELIVERED", None], "Exactly one transaction must win publication.")
        self.assertEqual(self._settled(key), [(self.founder.pk, "NEW_APPLICATION", "DELIVERED")],
                         "The competing attempts must leave exactly one durable receipt.")
        self.assertEqual(self._kinds(key, self.founder), ["NEW_APPLICATION"], "Publish only one inbox entry.")

    def test_withdrawal_wins_queued_send(self):
        """U4C-J206. A sender waiting on a withdrawing transaction must see its commit and recall."""
        self._start()
        key = self.service.submit_application(self._submission(self.person)).application_uuid
        notice = models.ApplicationNoticeRecipient.objects.get(event__application_lineage__application__application_uuid=key)
        ready = Queue()
        finish = self.service._finish
        jobs = []

        def contend(**values):
            jobs.append(pool.submit(self._sender, notice.pk, ready))
            self._blocked(ready, 1)
            return finish(**values)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with patch.object(self.service, "_finish", side_effect=contend):
                self._withdraw(key)
            self.assertEqual(len(jobs), 1, "Reach the contested withdrawal before commit.")
            self.assertEqual(jobs[0].result(timeout=10), "RECALLED", "The waiting sender must see the withdrawal.")
        self.resume()
        notices.deliver_pending(key)
        notice.refresh_from_db()
        self.assertIsNone(notice.delivered_at, "A recall must never mark an officer as told.")
        self.assertCountEqual(self._settled(key), [
            (self.founder.pk, "NEW_APPLICATION", "RECALLED"), (self.person.pk, "WITHDRAWAL", "DELIVERED")],
            "The untold officer has no withdrawal. The applicant still has a receipt.")
        self.assertEqual(self._kinds(key, self.founder), [], "Withdrawal removes the stale task from every read.")
        self.assertEqual(self._kinds(key, self.person), ["WITHDRAWAL"], "An applicant needs no membership to withdraw.")

    def test_retry_after_partial_delivery(self):
        """U4C-J207. An interrupted fan-out resumes from committed receipts without logging private words."""
        self._start(pause=False)
        peer, _, _ = self._appoint_another()
        command = self._submission(self.person)
        send = notices._dispatch

        def stop_after_one(candidate, *, using):
            send(candidate, using=using)
            raise RuntimeError(command.answer + self.question)

        with (self.assertLogs(notices.__name__, level="ERROR") as log,
              patch.object(notices, "_dispatch", side_effect=stop_after_one)):
            key = self.service.submit_application(command).application_uuid
        self.assertIn("RuntimeError", log.output[0], "The console must identify the interruption.")
        self.assertFalse(any(word in repr(log.output) for word in (command.answer, self.question)),
                         "The exception message must never be copied into a log.")
        receipts = self._receipts(key)
        recorded = list(receipts.values_list("recipient_id", "recorded_at"))
        self.assertEqual(len(recorded), 1, "Interrupt between actual committed deliveries.")
        self.service.submit_application(command)
        self.assertCountEqual(self._settled(key), [
            (who.pk, "NEW_APPLICATION", "DELIVERED") for who in (self.founder, peer)],
            "Command replay must resume the missing recipient even if the original callback has ended.")
        complete = list(receipts.order_by("recipient_id").values_list("recipient_id", "recorded_at"))
        self.assertIn(recorded[0], complete, "A replay cannot change the first receipt or its timestamp.")
        notices.deliver_pending(key)
        self.assertEqual(list(receipts.order_by("recipient_id").values_list("recipient_id", "recorded_at")),
                         complete, "Explicit catch-up after completion must be a no-op.")

    def test_guarded_publication(self):
        """U4C-J208. Only a committed dispatch may stamp a recipient, exactly once, with database time."""
        self._start(pause=False)
        finish = self.service._finish
        witnessed = []

        def inspect(**values):
            row = models.ApplicationNoticeRecipient.objects.get(
                event__application_lineage__application=values["application"])
            self.assertIsNone(row.delivered_at, "The submission must create a pending candidate.")
            self.assertFalse(models.ApplicationNoticeDispatch.objects.filter(recipient=row).exists(),
                             "Do not deliver while the command can still roll back.")
            with (self.assertRaisesRegex(IntegrityError, "APPLICATION_DISPATCH_BEFORE_COMMIT",
                                         msg="Direct dispatch inside the selecting transaction must be refused."),
                  transaction.atomic()):
                notices._dispatch(row.pk, using="default")
            witnessed.append(row.pk)
            return finish(**values)

        with patch.object(self.service, "_finish", side_effect=inspect):
            key = self.service.submit_application(self._submission(self.person)).application_uuid
        self.assertEqual(len(witnessed), 1, "Inspect one pre-commit candidate.")
        receipts = self._receipts(key)
        self.assertEqual(receipts.count(), 1, "The real on-commit callback must publish this delivery.")
        receipt = receipts.get()
        self.assertEqual((receipt.recipient_id, receipt.disposition, receipt.recipient.delivered_at),
                         (witnessed[0], "DELIVERED", receipt.recorded_at),
                         "The receipt alone supplies the candidate's delivery instant.")
        with (self.assertRaisesRegex(IntegrityError, "APPLICATION_DISPATCH_RESULT_SUPPLIED",
                                     msg="A second caller cannot select the result or its timestamp."),
              transaction.atomic(), connection.cursor() as cursor):
            cursor.execute("INSERT INTO public.core_applicationnoticedispatch (recipient_id, disposition) "
                           "VALUES (%s, 'DELIVERED')", [receipt.pk])
        with (self.assertRaisesRegex(IntegrityError, "APPLICATION_DISPATCH_IMMUTABLE",
                                     msg="A delivered receipt cannot be rewritten as recalled."),
              transaction.atomic()):
            receipts.update(disposition="RECALLED")
        with (self.assertRaisesRegex(IntegrityError, "APPLICATION_NOTICE_IMMUTABLE",
                                     msg="A direct update cannot clear a genuine delivery."),
              transaction.atomic()):
            models.ApplicationNoticeRecipient.objects.filter(pk=receipt.pk).update(delivered_at=None)

    def test_rejoin_welcome_replay(self):
        """U4C-J209. Each admission gets one welcome and the second replay neither duplicates nor revives."""
        from tests import test_c1_rejoin as periods

        case = periods.RejoinTests("test_01_new_period_preserves_old_chain")
        self.addCleanup(case.doCleanups)
        case.setUp()
        first = case.first_application.application_uuid
        self.assertCountEqual(self._kinds(first, case.applicant), ["OUTCOME", "WELCOME"],
                              "First admission must actually deliver the welcome.")
        case._leave()
        second = case._submit(case._submission())
        case._accept(second)
        key = second.application_uuid
        self.assertNotEqual(first, key, "The second admission must have a fresh cause.")
        self.assertCountEqual(self._kinds(key, case.applicant), ["OUTCOME", "WELCOME"],
                              "A returning member needs their new welcome before replay.")
        self.assertEqual(self._kinds(first, case.applicant), ["OUTCOME"],
                         "A later admission must not restore the previous period's welcome.")
        welcomes = models.ApplicationNoticeDispatch.objects.filter(
            recipient__identity=case.applicant, recipient__kind="WELCOME", disposition="DELIVERED")
        before = list(welcomes.order_by("recipient_id").values_list("recipient__event_id", "recorded_at"))
        self.assertEqual(len({event for event, _ in before}), 2, "Each admission must have distinct evidence.")
        case.service.decide_application(case.accept_command)
        self.assertEqual(list(welcomes.order_by("recipient_id").values_list("recipient__event_id", "recorded_at")),
                         before, "Replaying the second admission cannot change either delivery.")
