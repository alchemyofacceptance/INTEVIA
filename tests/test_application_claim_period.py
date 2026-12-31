"""Witness authority, continuity and grant boundaries for the application claim period."""
from dataclasses import replace
from datetime import timedelta
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import organism_application_service as gateway
from src.intevia.services import organism_entitlement_service as grants
from tests import cq_authority_support as boards
from tests import s015_0021_support as support
from tests import test_law_acts as fixtures
from tests import test_seed_o24_application_terminal_finality as applications


def _activate_beta(case, lo, actor):
    policy = models.OrganismEntitlementPolicyText.objects.latest("policy_version")
    service = grants.OrganismEntitlementService(authority=boards.authority(), clock=support.database_now)
    result = service.activate_beta(grants.EntitlementElectionCommand(
        credential=actor.credential, living_organism_uuid=lo.organism_id,
        request_reference=uuid4().hex, idempotency_key=uuid4().hex, occurred_at=support.database_now(),
        policy_version=policy.policy_version, policy_text_sha256=policy.text_sha256))
    grant = models.OrganismEntitlement.objects.get(living_organism=lo, entitlement_uuid=result.entitlement_uuid)
    event = models.OrganismEntitlementEvent.objects.get(entitlement=grant, sequence=1)
    case.assertEqual((grant.source, grant.basis, grant.effective_until, event.event_type, event.entry_mode,
                      event.composed_from_event_uuid),
                     ("COMPLIMENTARY", "BETA_OPT_IN", None, "GRANTED", "COMPOSED", result.event_uuid),
                     "Use the real election and its first composed grant event.")
    return grant



def current_body(migration, signature, body):
    """Return 0148's declared body as later migrations leave it installed.

    0161 adds COURSE_MEMBER_VISIBILITY to s015_entitlement_effective's
    subscriber capabilities, and 0395 adds LIBRARY_PUBLIC_DOCUMENTS after it.
    The guard function is unchanged.
    """
    if signature.startswith("public.s015_entitlement_effective("):
        anchor = "'DISCUSSION_CUSTOM_CATEGORIES'"
        if body.count(anchor) != 1:
            raise AssertionError("0161's anchor must occur once in 0148's body.")
        body = body.replace(anchor, anchor + ",'COURSE_MEMBER_VISIBILITY','LIBRARY_PUBLIC_DOCUMENTS'")
    return body

class ClaimPeriodTests(TransactionTestCase):
    def test_governed_versions(self):
        """U4C-G101. A Beta choice needs exact authority and survives switch changes without retiming history."""
        lo, actor = fixtures.ordinary_birth(offering_choice="COMPLIMENTARY_BETA")
        service = gateway.OrganismApplicationService(authority=boards.authority(), clock=support.database_now)
        action = OrganismAction.EFFECT_APPLICATION_SETTINGS
        alias = connection.alias

        def args():
            at = support.database_now()
            return dict(credential=actor.credential, living_organism_id=lo.organism_id, action=action,
                        occurred_at=at, effective_at=at, request_reference=uuid4().hex, idempotency_key=uuid4().hex)

        def current():
            return gateway._effective_gateway_version(alias, lo, action, support.database_now())

        def days():
            return gateway.application_claim_period_days(alias, lo, support.database_now())

        def propose(**fields):
            return gateway.GatewayDraftCommand(**args(), fields=dict(
                applications_open=True, directory_listed=False, expected_settings_uuid=str(current().version_uuid),
            ) | fields)

        def confirm(version, *values):
            return gateway.EffectGatewayVersionCommand(**args(), version_uuid=version.version_uuid,
                                                       settings_choices=(True, False, *values))

        self.assertTrue(grants.capability_status(lo.organism_id)["APPLICATION_CLAIM_PERIOD"]["available"],
                        "The existing complimentary grant must supply the new capability.")
        self.assertEqual(days(), 9, "A subscriber must start at nine days.")
        self.assertIsNone(current().claim_period_days, "An implicit nine must leave no period election.")
        nine = service.save_gateway_draft(propose(claim_period_days=9))
        self.assertEqual(nine.claim_period_days, 9, "Choosing nine must record the explicit value.")
        self.assertTrue(nine.claim_period_decision, "Even a nine-day choice must retain its authority.")

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT (SELECT count(*) FROM pg_trigger
                        WHERE tgfoid IN (to_regprocedure('public.application_claim_period_guard()'),
                                         to_regprocedure('public.application_claim_deadline_guard()'))),
                       (SELECT pg_get_constraintdef(oid) FROM pg_constraint
                        WHERE conrelid='public.core_loapplicationsettingsversion'::regclass
                          AND conname='application_claim_period_days_ck')
            """)
            guards, constraint = cursor.fetchone()
            self.assertTrue(guards == 3 and constraint, "Require all three guards and the range constraint.")
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT tgname FROM pg_trigger
                WHERE tgrelid = 'public.core_livingorganismevent'::regclass
                  AND tgname IN ('s3fu_10_gateway_effect', 's3fu_z_application_claim_period_effect')
                  AND tgenabled IN ('O', 'A') AND (tgtype & 7) = 7
                ORDER BY tgname
            """)
            self.assertEqual([row[0] for row in cursor.fetchall()],
                             ["s3fu_10_gateway_effect", "s3fu_z_application_claim_period_effect"],
                             "Both event guards must fire before insert, with the gateway guard first.")
        nine.refresh_from_db()
        self.assertEqual((nine.claim_period_days, days()), (9, 9),
                         "The draft must preserve the unchosen effective default.")
        for value in (True, 0, 28, 2.5, "9", None):
            with self.assertRaisesRegex(gateway.S015ApplicationRefused, "whole number",
                                        msg="The draft must require an integer from one through 27."):
                service.save_gateway_draft(propose(claim_period_days=value))
        request = propose(claim_period_days=27)
        draft = service.save_gateway_draft(request)
        self.assertEqual(service.save_gateway_draft(request).version_uuid, draft.version_uuid,
                         "Retry must locate the same period choice.")
        with self.assertRaises(gateway.S015CommandReplayMismatch, msg="A draft key must bind the exact period."):
            service.save_gateway_draft(replace(request, fields=request.fields | {"claim_period_days": 1}))
        self.assertEqual(days(), 9, "Drafting alone cannot change the period.")
        with self.assertRaises(IntegrityError, msg="Both identity and period would change.") as both:
            with transaction.atomic():
                models.LOApplicationSettingsVersion.objects.filter(pk=draft.pk).update(
                    version_uuid=uuid4(), claim_period_days=12)
        self.assertEqual(both.exception.__cause__.diag.message_primary, "S3FU gateway version identity immutable",
                         "The earlier identity guard must report the first cause.")
        with self.assertRaises(IntegrityError, msg="A direct update cannot replace an authorised choice."):
            with transaction.atomic():
                models.LOApplicationSettingsVersion.objects.filter(pk=draft.pk).update(claim_period_days=12)
        for confirmation in (confirm(draft), confirm(draft, 1)):
            with self.assertRaisesRegex(gateway.S015ApplicationRefused, "choices have changed",
                                        msg="A switch pair or different period cannot confirm this draft."):
                service.effect_gateway_version(confirmation)
        with patch.object(gateway, "_confirm_settings", return_value=None):
            with self.assertRaisesRegex(gateway.S015ApplicationRefused, "verify authority",
                                        msg="Even without the Python comparison the effect needs a bound choice."):
                service.effect_gateway_version(confirm(draft))
        rival = service.save_gateway_draft(propose(claim_period_days=1))
        effect = confirm(draft, 27)
        saved = service.effect_gateway_version(effect)
        self.assertEqual(service.effect_gateway_version(effect).version_uuid, saved.version_uuid,
                         "A replay must return the original version.")
        with self.assertRaises(gateway.S015CommandReplayMismatch, msg="The receipt must bind the period."):
            service.effect_gateway_version(replace(effect, settings_choices=(True, False, 1)))
        logger = gateway.logging.getLogger(gateway.__name__)
        with patch.object(logger, "warning", wraps=logger.warning) as warning:
            with self.assertRaisesRegex(gateway.S015ApplicationRefused, "version or choices",
                                        msg="A competing draft has lost its predecessor."):
                service.effect_gateway_version(confirm(rival, 1))
        self.assertTrue(any("APPLICATION_SETTINGS_PREDECESSOR_MISMATCH" in call.args
                            for call in warning.call_args_list),
                      "The console must distinguish a stale predecessor from changed days.")
        self.assertEqual((current().pk, days()), (draft.pk, 27), "Exactly the reviewed version must govern.")
        earlier = support.database_now()
        switch = service.save_gateway_draft(propose(applications_open=False))
        service.effect_gateway_version(replace(confirm(switch), settings_choices=(False, False)))
        self.assertEqual((current().supersedes_id, current().claim_period_days, days()), (draft.pk, 27, 27),
                         "A switch change must retain the chosen period and its predecessor.")
        short = service.save_gateway_draft(propose(claim_period_days=1))
        with patch.object(gateway, "_period_access", return_value=False):
            self.assertEqual(days(), 27, "A Python access stub must not override the shared SQL reader.")
            with self.assertRaisesRegex(gateway.S015ApplicationRefused, "active subscription",
                                        msg="Access must be checked again at effect."):
                service.effect_gateway_version(confirm(short, 1))
        self.assertEqual(days(), 27, "Refusal cannot change the effective version.")
        service.effect_gateway_version(confirm(short, 1))
        self.assertEqual((days(), gateway.application_claim_period_days(alias, lo, earlier)), (1, 27),
                         "The lower bound must take effect without rewriting the prior choice.")

    test_governed_versions.ISOLATION_FULL_CAPTURE = True

    def test_automatic_period_and_finite_grant(self):
        """U4C-G105. A real Beta election allows a period without changing automatic handling."""
        from unittest.mock import Mock

        lo, actor = fixtures.ordinary_birth(offering_choice="FREE")
        action = OrganismAction.EFFECT_APPLICATION_SETTINGS
        _activate_beta(self, lo, actor)
        service = gateway.OrganismApplicationService(authority=boards.authority(), clock=support.database_now,
                                                     care_executor=Mock(), welcome=Mock())

        def args():
            at = support.database_now()
            return dict(credential=actor.credential, living_organism_id=lo.organism_id, action=action,
                        occurred_at=at, effective_at=at, request_reference=uuid4().hex, idempotency_key=uuid4().hex)

        automatic = service.save_gateway_draft(gateway.GatewayDraftCommand(**args(), fields=dict(
            applications_open=True, automatic_acceptance=True, processing_responsibility="LO")))
        service.effect_gateway_version(gateway.EffectGatewayVersionCommand(**args(), version_uuid=automatic.version_uuid))
        ordinary = gateway.OrganismApplicationService(authority=boards.authority(), clock=support.database_now)
        choice = ordinary.save_gateway_draft(gateway.GatewayDraftCommand(**args(), fields=dict(
            applications_open=True, directory_listed=False, claim_period_days=12,
            expected_settings_uuid=str(automatic.version_uuid))))
        ordinary.effect_gateway_version(gateway.EffectGatewayVersionCommand(
            **args(), version_uuid=choice.version_uuid, settings_choices=(True, False, 12)))
        active = gateway._effective_gateway_version(connection.alias, lo, action, support.database_now())
        self.assertEqual((active.pk, active.automatic_acceptance, active.processing_responsibility,
                          active.claim_period_days), (choice.pk, True, "LO", 12),
                         "A period election must not change automatic handling.")

        self.assertEqual(gateway.application_claim_period_days(connection.alias, lo, support.database_now()),
                         12, "The stored period must govern while automatic handling remains in force.")

    def test_grant_boundaries(self):
        """U4C-G102. The installed predicate must honour grant origin and exclusive lapse and grace ends."""
        migration = import_module("core.migrations.0148_application_claim_period")
        pairs = list(migration.definitions())
        with connection.cursor() as cursor:
            for prior, after in pairs:
                signature = migration.committee.sig(prior)
                body = current_body(migration, signature, migration.committee.hard.body(after))
                self.assertEqual(migration.committee.hard.installed(cursor, signature), body,
                                 "Both installed entitlement functions must match the declared successor.")
                if signature.startswith("public.s015_entitlement_effective("):
                    predicate = body
        # Use the pinned expression with row sources confined to this statement.
        # Beta grants have no end. No grant, trigger or clock is edited for these observations.
        for relation in ("core_organismentitlementevent", "core_organismentitlement", "core_livingorganism"):
            self.assertEqual(predicate.count("public." + relation + " "), 1,
                             "Locate each granted row source exactly once.")
            predicate = predicate.replace("public." + relation + " ", relation + " ")
        statement = """
        WITH core_livingorganism AS (SELECT 1 AS id, p_living_organism_uuid AS organism_id),
             core_organismentitlement AS (
                SELECT 1 AS id,1 AS living_organism_id,source,starts AS effective_at,ends AS effective_until,
                       '["PROBATION"]'::jsonb AS capabilities),
             core_organismentitlementevent AS (
                SELECT 1 AS entitlement_id,1 AS sequence,kind AS event_type)
        """ + predicate
        sql = """
        SELECT n, (""" + statement + """) FROM (VALUES
            (1,'COMPLIMENTARY','GRANTED',interval '-1 microsecond'),
            (2,'COMPLIMENTARY','GRANTED',interval '0'),
            (3,'TRIAL','GRANTED',interval '0'),
            (4,'PAID','GRANTED',interval '7 days -1 microsecond'),
            (5,'PAID','GRANTED',interval '7 days'),
            (6,'TRIAL','OTHER',interval '-1 day'),
            (7,'TRIAL','GRANTED',interval '-3 days'),
            (8,'TRIAL','GRANTED',interval '-2 days')
        ) AS sample(n,source,kind,delta)
        CROSS JOIN (SELECT %s::uuid AS p_living_organism_uuid,'APPLICATION_CLAIM_PERIOD' AS p_capability,
                           '2026-12-01 UTC'::timestamptz AS starts, '2026-12-03 UTC'::timestamptz AS ends) AS dates
        CROSS JOIN LATERAL (SELECT ends+delta AS p_at) AS observation ORDER BY n
        """
        with connection.cursor() as cursor:
            cursor.execute(sql, [uuid4()])
            self.assertEqual(cursor.fetchall(), list(enumerate([True, False, False, True, False, False, False, True], 1)),
                             "Grant start is inclusive. Only paid grants receive grace and its end is excluded.")


class ClaimReceiptTests(TransactionTestCase):
    _fields = applications._ApplicationReaderCase._fields
    _new_person = applications._ApplicationReaderCase._new_person
    _submission = applications._ApplicationReaderCase._submission

    def _service(self):
        from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider

        return gateway.OrganismApplicationService(
            authority=gateway.S015Authority(provider=ProductionApplicationAuthorityProvider()),
            clock=support.database_now)

    def _prepare(self, offering="FREE"):
        self.owner, self.founder = fixtures.ordinary_birth(offering_choice=offering)
        self.service = self._service()
        return self._request()

    def _request(self):
        key = self.service.submit_application(self._submission(self._new_person())).application_uuid
        return gateway.ClaimApplicationCommand(**self._fields(self.founder), application_uuid=key)

    def _choose(self, days):
        action = OrganismAction.EFFECT_APPLICATION_SETTINGS
        basis = gateway._effective_gateway_version(connection.alias, self.owner, action, support.database_now())

        def fields():
            return dict(**self._fields(self.founder), living_organism_id=self.owner.organism_id, action=action)

        draft = self.service.save_gateway_draft(gateway.GatewayDraftCommand(
            **fields(), fields=dict(applications_open=True, directory_listed=False,
                                    expected_settings_uuid=str(basis.version_uuid), claim_period_days=days)))
        self.service.effect_gateway_version(gateway.EffectGatewayVersionCommand(
            **fields(), version_uuid=draft.version_uuid, settings_choices=(True, False, days)))
        return draft.version_uuid

    def _check(self, request, result, claim, days, source, *, entitled=None):
        claim.refresh_from_db()
        due = claim.claim_period_at + timedelta(days=days)
        expected_access = source == "ORGANISATION_SETTING" if entitled is None else entitled
        self.assertIs(claim.claim_period_entitled, expected_access,
                      "Keep the access answer even when no period has been chosen.")
        self.assertEqual((claim.claim_period_days, claim.completion_due_source, claim.completion_due_at),
                         (days, source, due), "The assignment must hold exactly the period resolved at claim time.")
        self.assertEqual((result.claim_period_days, result.completion_due_source, result.completion_due_at),
                         (days, source, due), "Return the saved deadline, source and days on every response.")
        saved = models.OrganismCommandReceipt.objects.get(idempotency_key=request.idempotency_key).result_payload
        self.assertEqual((saved["claim_period_days"], saved["completion_due_source"], saved["completion_due_at"]),
                         (days, source, gateway.canonical_timestamp(due)), "The durable receipt must match the claim.")
        return saved

    def test_current_period_and_restart(self):
        """U4C-G106. A later choice changes only later claims and retry reads the original receipt."""
        request = self._prepare("COMPLIMENTARY_BETA")
        app = models.Application.objects.get(application_uuid=request.application_uuid)
        submitted = app.settings_version_id
        unchosen = self._request()
        initial = self.service.claim_application(unchosen)
        initial_row = models.CSAAssignment.objects.get(application__application_uuid=unchosen.application_uuid)
        self._check(unchosen, initial, initial_row, 9, "DEFAULT", entitled=True)
        one = self._choose(1)
        before = support.database_now()
        first = self.service.claim_application(request)
        after = support.database_now()
        claim = models.CSAAssignment.objects.get(application=app)
        self.assertTrue(before <= claim.claim_period_at <= after,
                        "Use the locked claim time even when the command predates the setting.")
        saved = self._check(request, first, claim, 1, "ORGANISATION_SETTING")
        with self.assertRaisesRegex(gateway.S015ApplicationRefused, "confirm the claim deadline",
                                    msg="A partial modern receipt must not invent a new period."):
            gateway._result_from_receipt({key: value for key, value in saved.items() if key != "claim_period_days"})
        with self.assertRaises(gateway.DatabaseError,
                               msg="A stored claim deadline must be immutable.") as locked:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE public.core_csaassignment SET completion_due_at = completion_due_at + interval '1 hour'
                    WHERE id = %s
                """, [claim.pk])
        self.assertIn("s015_refuse_row_mutation", locked.exception.__cause__.diag.context or "",
                      "The existing row guard must refuse the attempted change to the pinned deadline.")
        later = self._choose(27)
        self.service = self._service()
        self.assertEqual(self._check(request, self.service.claim_application(request), claim, 1,
                                     "ORGANISATION_SETTING"), saved, "Retry must recover the same receipt after restart.")
        app.refresh_from_db()
        self.assertEqual((app.settings_version_id, claim.claim_period_settings_uuid), (submitted, one),
                         "The submission and claim must keep their separate settings versions.")
        next_request = self._request()
        second = self.service.claim_application(next_request)
        other = models.CSAAssignment.objects.get(application__application_uuid=next_request.application_uuid)
        self._check(next_request, second, other, 27, "ORGANISATION_SETTING")
        self.assertEqual(other.claim_period_settings_uuid, later, "A new claim must use the later choice.")

    def test_missing_evidence_and_retry(self):
        """U4C-G107. Reject a supplied pin in SQL and roll the whole command back before retry."""
        request = self._prepare()
        app = models.Application.objects.get(application_uuid=request.application_uuid)
        from django.core.exceptions import ValidationError

        candidate = models.CSAAssignment(application=app)
        with self.assertRaises(ValidationError, msg="Missing assignment evidence must still fail validation.") as bad:
            candidate.full_clean(validate_constraints=False)
        self.assertIn("assignee_membership", bad.exception.message_dict,
                      "Letting the database supply a deadline must not waive the holder check.")
        self.assertNotIn("completion_due_at", bad.exception.message_dict,
                         "Only the initially absent deadline is supplied by the database.")
        candidate.completion_due_at = "not a date"
        with self.assertRaises(ValidationError, msg="A supplied malformed deadline must still be validated.") as bad:
            candidate.full_clean(validate_constraints=False)
        self.assertIn("completion_due_at", bad.exception.message_dict,
                      "Do not exempt a supplied deadline from field validation.")
        # Exercise the diagnostic translation separately from the live insert below.
        from types import SimpleNamespace

        logger = gateway.logging.getLogger(gateway.__name__)
        for code in ("APPLICATION_CLAIM_NO_EFFECTIVE_SETTINGS", "APPLICATION_CLAIM_DAYS_OUT_OF_RANGE",
                     "APPLICATION_CLAIM_ENTITLEMENT_UNKNOWN"):
            with self.subTest(cause=code), patch.object(logger, "warning", wraps=logger.warning) as recorded:
                failure = gateway.DatabaseError()
                diagnostic = Exception()
                diagnostic.diag = SimpleNamespace(message_primary=code)
                failure.__cause__ = diagnostic
                with self.assertRaisesRegex(gateway.S015ApplicationRefused, "confirm the claim deadline",
                                            msg="Each known claim cause must give a plain refusal."):
                    gateway._claim_database_failure(failure)
                self.assertEqual([entry.args for entry in recorded.call_args_list],
                                 [("Application claim refused. %s", code)],
                                 "The console must give the precise cause and no claim data.")
        real = gateway._record_assignment
        seen = []

        def supplied(alias, **values):
            seen.append(True)
            return real(alias, **values, claim_period_days=9)

        logger = gateway.logging.getLogger(gateway.__name__)
        with patch.object(gateway, "_record_assignment", supplied), patch.object(
                logger, "warning", wraps=logger.warning) as log:
            with self.assertRaisesRegex(gateway.S015ApplicationRefused, "confirm the claim deadline",
                                        msg="A supplied pin must not be mistaken for database evidence."):
                self.service.claim_application(request)
        self.assertTrue(seen == [True] and any("APPLICATION_CLAIM_PIN_SUPPLIED" in call.args
                                              for call in log.call_args_list),
                        "Identify the exact database cause without printing the request.")
        self.assertFalse(models.CSAAssignment.objects.filter(application=app).exists()
                         or models.ApplicationEngagement.objects.filter(application=app).exists()
                         or models.OrganismCommandReceipt.objects.filter(idempotency_key=request.idempotency_key).exists(),
                         "No assignment, engagement or receipt may survive failed evidence.")
        def fail_receipt(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith("INSERT INTO") and "core_organismcommandreceipt" in sql.lower():
                raise gateway.DatabaseError("Claim receipt unavailable in this witness")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(fail_receipt):
            with self.assertRaisesRegex(gateway.DatabaseError, "Claim receipt unavailable",
                                        msg="An evidence write failure must leave no successful claim."):
                self._service().claim_application(request)
        self.assertFalse(models.CSAAssignment.objects.filter(application=app).exists()
                         or models.ApplicationEngagement.objects.filter(application=app).exists()
                         or models.OrganismCommandReceipt.objects.filter(idempotency_key=request.idempotency_key).exists(),
                         "Even after the assignment insert the whole claim must roll back on receipt failure.")
        first = self._service().claim_application(request)
        claim = models.CSAAssignment.objects.get(application=app)
        self._check(request, first, claim, 9, "DEFAULT")
        self._check(request, self._service().claim_application(request), claim, 9, "DEFAULT")
        # Both the live predecessor and the writer-supplied pin are invalid.
        duplicate = models.CSAAssignment.objects.get(pk=claim.pk)
        duplicate.pk = None
        duplicate.assignment_uuid = uuid4()
        duplicate.recorded_at = None
        duplicate.replaces_id = claim.pk
        with self.assertRaises(IntegrityError, msg="An unended claim must block a second holder.") as conflict:
            with transaction.atomic():
                models.CSAAssignment.objects.bulk_create([duplicate])
        self.assertEqual(conflict.exception.__cause__.diag.message_primary,
                         "S3 replacement requires an ended assignment on this application",
                         "The claim guard must explain the unended assignment before the supplied pin.")
    test_missing_evidence_and_retry.ISOLATION_FULL_CAPTURE = True

    def test_competing_claims(self):
        """U4C-G108. Two admitted commands contend for one application on separate connections."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        from src.intevia.services.organism_command_support import S015CommandContended

        first = self._prepare()
        second = replace(first, request_reference="reason:" + uuid4().hex, idempotency_key=uuid4().hex)
        gate = Barrier(2, timeout=12)
        original = gateway._lock_actor

        def meet(*args, **kwargs):
            gate.wait()
            return original(*args, **kwargs)

        def worker(request):
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '8s'")
                    cursor.execute("SET statement_timeout = '15s'")
                return self._service().claim_application(request)
            except (gateway.S015ApplicationRefused, gateway.S015AuthorityDenied, S015CommandContended) as exc:
                return exc
            finally:
                connections.close_all()

        with patch.object(gateway, "_lock_actor", meet), ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, (first, second)))
        wins = [(r, answer) for r, answer in zip((first, second), results)
                if isinstance(answer, gateway.ApplicationCommandResult)]
        self.assertEqual(len(wins), 1, "One command alone must win the claim.")
        self.assertEqual(models.OrganismCommandReceipt.objects.filter(
            idempotency_key__in=[first.idempotency_key, second.idempotency_key]).count(), 1,
            "Only the winning command may have a success receipt.")
        claim = models.CSAAssignment.objects.get(application__application_uuid=first.application_uuid)
        request, result = wins[0]
        self._check(request, result, claim, 9, "DEFAULT")
        self._check(request, self._service().claim_application(request), claim, 9, "DEFAULT")

    def _case(self):
        from tests import test_c3_lifecycle as cases
        from tests import test_sr_office_actions as offices

        request = self._prepare()
        first_result = self.service.claim_application(request)
        case = cases.LifecycleTests("test_replacement_retains_original_rule_after_change")
        self.addCleanup(case.doCleanups)
        case.lo, case.holder, case.service = self.owner, self.founder, self.service
        case.claim = models.CSAAssignment.objects.get(application__application_uuid=request.application_uuid)
        self._check(request, first_result, case.claim, 9, "DEFAULT")
        case.original_office = case.claim.assignee_office
        case.fx = offices.SROfficeActionTests()
        self.addCleanup(case.fx.doCleanups)
        case.fx.actor, case.fx.organism = self.founder, self.owner
        case.fx.ids = {"basis": self.owner.founding_authority_basis_id}
        case.fx.roles = offices.roles.OrganismRoleService(authority=self.service._authority, clock=support.database_now)
        case.fx.consent = offices.consent.OfficeAppointmentConsentService(
            authority=self.service._authority, clock=support.database_now)
        case.issuer, case.verifier = case.identity(), case.identity()
        case.until = support.database_now() + timedelta(days=1)
        _activate_beta(self, self.owner, self.founder)
        return case

    def test_replacement_and_replay(self):
        """U4C-G109. A governed successor keeps the case rule and takes a fresh deadline."""
        from src.intevia.services import authority_lifecycle as life

        case = self._case()
        original = life.first_engagement(case.claim.application).settings_basis
        old_due = case.claim.completion_due_at
        case.aside()
        basis = self._choose(1)
        person, finding = case.nominee()
        request = gateway.ReassignApplicationCommand(**case.keys(person),
                                                    application_uuid=case.claim.application.application_uuid)
        first = case.service.reassign_application(request)
        successor = models.CSAAssignment.objects.get(replaces=case.claim)
        self._check(request, first, successor, 1, "ORGANISATION_SETTING")
        self._check(request, case.service.reassign_application(request), successor, 1, "ORGANISATION_SETTING")
        case.claim.refresh_from_db()
        last = models.ApplicationEngagement.objects.get(application=case.claim.application, engagement_ordinal=2)
        self.assertEqual((successor.claim_period_settings_uuid, successor.lifecycle_finding_id,
                          last.settings_basis, case.claim.completion_due_at), (basis, finding.pk, original, old_due),
                         "Only the successor gets a new deadline. Keep the original rule and qualification link.")

    def test_overdue_replacement(self):
        """U4C-G110. Only qualified recovery moves an overdue case and pins the current period."""
        from intevia.test_postgresql_backend import clock as owned_route

        case = self._case()
        old_due = case.claim.completion_due_at
        basis = self._choose(1)
        owned_route.advance_to(old_due + timedelta(seconds=1))
        now = support.database_now()
        self.assertGreater(now, old_due, "The original nine-day deadline must already have passed.")
        self.assertFalse(models.CSAAssignmentEnd.objects.filter(assignment=case.claim).exists()
                         or models.CSAAssignment.objects.filter(replaces=case.claim).exists(),
                         "Time alone must neither end the claim nor move the case.")
        case.until = now + timedelta(days=1)
        case.aside()
        person, finding = case.nominee()
        request = gateway.ReassignApplicationCommand(**case.keys(person),
                                                    application_uuid=case.claim.application.application_uuid)
        before = support.database_now()
        result = case.service.reassign_application(request)
        after = support.database_now()
        successor = models.CSAAssignment.objects.get(replaces=case.claim)
        self._check(request, result, successor, 1, "ORGANISATION_SETTING")
        self.assertTrue(before <= successor.claim_period_at <= after,
                        "Start the new period at takeover even after the previous deadline.")
        case.claim.refresh_from_db()
        self.assertEqual((successor.claim_period_settings_uuid, successor.lifecycle_finding_id,
                          successor.assignee_membership.identity_id, case.claim.completion_due_at,
                          case.claim.claim_period_days,
                          models.CSAAssignmentEnd.objects.filter(assignment=case.claim).count()),
                         (basis, finding.pk, person.pk, old_due, 9, 1),
                         "Only the qualified nominee takes the new period. Keep the first pin and one ending.")

    test_overdue_replacement.ISOLATION_FULL_CAPTURE = True

    def test_claim_across_lapse(self):
        """U4C-G112. Replay a live claim and project finite grant boundaries over the saved choice."""
        first = self._prepare()
        grant = _activate_beta(self, self.owner, self.founder)
        active = self._choose(12)
        result = self.service.claim_application(first)
        claim = models.CSAAssignment.objects.get(application__application_uuid=first.application_uuid)
        saved = self._check(first, result, claim, 12, "ORGANISATION_SETTING")
        action = OrganismAction.EFFECT_APPLICATION_SETTINGS

        def args():
            return dict(**self._fields(self.founder), living_organism_id=self.owner.organism_id, action=action)

        def propose(**changes):
            return self.service.save_gateway_draft(gateway.GatewayDraftCommand(
                **args(), fields=dict(applications_open=True, directory_listed=False,
                                      expected_settings_uuid=str(active)) | changes))

        pending = propose(claim_period_days=1)
        with patch.object(gateway, "_period_access", return_value=False):
            with self.assertRaisesRegex(gateway.S015ApplicationRefused, "active subscription",
                                        msg="A fresh loss of access must stop the pending election."):
                self.service.effect_gateway_version(gateway.EffectGatewayVersionCommand(
                    **args(), version_uuid=pending.version_uuid, settings_choices=(True, False, 1)))
        carried = propose(directory_listed=True)
        self.service.effect_gateway_version(gateway.EffectGatewayVersionCommand(
            **args(), version_uuid=carried.version_uuid, settings_choices=(True, True)))
        self.assertEqual(carried.claim_period_days, 12, "Listing must keep the chosen period.")
        self._observe_lapse(grant, carried)
        self.assertEqual(self._check(first, self._service().claim_application(first), claim, 12,
                                     "ORGANISATION_SETTING"), saved, "A later read must not retime a running claim.")
        grant.refresh_from_db()
        self.assertIsNone(grant.effective_until, "The projection must leave the actual Beta grant open.")
        self.assertEqual(gateway.application_claim_period_days(connection.alias, self.owner, support.database_now()),
                         12, "The live reader must still see the original period after the observation.")

    test_claim_across_lapse.ISOLATION_FULL_CAPTURE = True

    def _observe_lapse(self, grant, carried):
        # A composed Beta grant has no end. Project only source and end in a rollback-only
        # copy of the two reader expressions. Keep the real grant, GRANTED event and settings.
        migration = import_module("core.migrations.0148_application_claim_period")
        with transaction.atomic(), connection.cursor() as cursor:
            for old, new in migration.definitions():
                signature = migration.committee.sig(old)
                if signature.startswith("public.s015_entitlement_effective("):
                    predicate = current_body(migration, signature, migration.committee.hard.body(new))
                    self.assertEqual(migration.committee.hard.installed(cursor, signature), predicate,
                                     "Use the same entitlement expression as the installed function.")
                    break
            else:
                self.fail("The subscriber predicate was missing from the migration.")
            reader = migration.GUARDS.split("$resolve$")[1]
            cursor.execute("""
                SELECT prosrc FROM pg_proc
                WHERE oid = 'public.application_claim_period_at(bigint,timestamptz)'::regprocedure
            """)
            self.assertEqual(cursor.fetchone()[0].strip(), reader.strip(),
                             "The observation must use the installed period reader.")
            relation = "public.core_organismentitlement "
            self.assertEqual(predicate.count(relation), 1, "Replace exactly the grant row source.")
            projected = predicate.replace(relation, """(
                SELECT e.id, e.living_organism_id, e.capabilities, e.effective_at,
                       sample_source AS source, sample_end AS effective_until
                FROM public.core_organismentitlement e WHERE e.id = sample_id
            ) """)
            target = "public.s015_entitlement_effective(owner_uuid,'APPLICATION_CLAIM_PERIOD',moment)"
            self.assertEqual(reader.count(target), 1, "The reader must ask the subscriber predicate exactly once.")
            expression = projected.replace("p_living_organism_uuid", "owner_uuid").replace(
                "p_capability", "'APPLICATION_CLAIM_PERIOD'").replace("p_at", "moment")
            cursor.execute("""
                CREATE FUNCTION pg_temp.application_claim_observation(
                    owner_key bigint, moment timestamptz, sample_id bigint, sample_source text, sample_end timestamptz)
                RETURNS TABLE(settings_uuid uuid, days smallint, due_source text, eligible boolean)
                LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $observation$
            """ + reader.replace(target, "(" + expression.strip().rstrip(";") + ")") + "$observation$")
            end = support.database_now() + timedelta(days=1)
            grace = end + timedelta(days=7)
            tick = timedelta(microseconds=1)
            for source, cut, finish, access in (
                    ("COMPLIMENTARY", end - tick, end, True), ("COMPLIMENTARY", end, end, False),
                    ("TRIAL", end - tick, end, True), ("TRIAL", end, end, False),
                    ("PAID", grace - tick, end, True), ("PAID", grace, end, False),
                    ("PAID", grace, grace + timedelta(days=1), True)):
                with self.subTest(source=source, cut=cut, finish=finish):
                    cursor.execute("SELECT * FROM pg_temp.application_claim_observation(%s,%s,%s,%s,%s)",
                                   [self.owner.pk, cut, grant.pk, source, finish])
                    self.assertEqual(cursor.fetchone(), (carried.version_uuid, 12 if access else 9,
                                     "ORGANISATION_SETTING" if access else "DEFAULT", access),
                                     "The same stored choice must sleep at lapse and return with renewed access.")
            transaction.set_rollback(True)
