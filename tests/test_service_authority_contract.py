"""Check the SERVICE command authority contract at real PostgreSQL transaction boundaries."""

from dataclasses import asdict, fields, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db import connection, transaction
from django.test import TransactionTestCase

from src.intevia.services import service_authority as contract


def _transaction_id():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_current_xact_id()::text")
        return cursor.fetchone()[0]


class _Provider:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def authorise(self, *, request):
        self.calls.append((request, _transaction_id()))
        return self.answer


class _DerivedResponse(contract.ServiceCommandAuthorityResponse):
    __slots__ = ()


class _DerivedReference(str):
    pass


class _DerivedInteger(int):
    pass


class ServiceAuthorityContractTests(TransactionTestCase):
    def setUp(self):
        # Fixed contract inputs, independent of any stored person or Activity.
        self.request = contract.ServiceCommandAuthorityRequest(
            database_alias="default",
            actor_pk=37,
            actor_identity_id=UUID("23e26ca0-2487-4ef3-a38f-53a6f9e408c1"),
            actor_access_epoch=6,
            action=contract.ServiceCommandAction.SUBMIT_WORK,
            target_fingerprint="b7" * 32,
            request_reference="submission-28",
            idempotency_key="work-19",
            evaluated_at=datetime(2026, 12, 4, 18, 5, 6, 7008, tzinfo=timezone.utc),
        )
        self.response = contract.ServiceCommandAuthorityResponse(
            **asdict(self.request), authority_reference="office:café-17",
        )

    def _binding(self, answer):
        provider = _Provider(answer)
        return provider, contract.ServiceCommandAuthority(provider=provider, database_alias="default")

    def _refused(self, answer, failure, *, request=None):
        if request is None:
            request = self.request
        provider, authority = self._binding(answer)
        with transaction.atomic():
            current = _transaction_id()
            with self.assertRaises(contract.ServiceCommandNotAuthorised, msg=failure):
                authority.qualify(request=request)
            self.assertEqual(
                provider.calls, [(request, current)],
                "The refusal must follow one answer for this request in the caller's transaction.",
            )

    def test_bound_decision(self):
        """P3A-01. A matching answer binds the request to a reproducible decision reference."""
        # Independent known answer for the fixed wire bytes in P3A.md.
        expected = contract.QualifiedServiceCommandDecision(
            **asdict(self.response),
            decision_reference="s012d1:01329fd135924d68a1fdd19efb45b93ac47240db28b6aca55760a42e623703c1",
        )
        for attempt in (1, 2):
            with self.subTest(attempt=attempt), transaction.atomic():
                current = _transaction_id()
                provider, authority = self._binding(self.response)
                decision = authority.qualify(request=self.request)
                self.assertEqual(
                    provider.calls, [(self.request, current)],
                    "The provider must receive this request once in the caller's transaction.",
                )
                self.assertEqual(
                    decision, expected,
                    "The recorded basis and decision reference must agree with the fixed answer.",
                )

    def test_matching_transaction_required(self):
        """P3A-02. The provider is consulted only inside a transaction on the selected database."""
        provider, authority = self._binding(self.response)
        self.assertTrue(connection.get_autocommit(), "Start outside any enclosing test transaction.")
        self.assertFalse(connection.in_atomic_block, "A test wrapper would hide the missing transaction.")
        with self.assertRaises(
            contract.ServiceCommandNotAuthorised,
            msg="An unprotected request reached a decision outside a transaction.",
        ):
            authority.qualify(request=self.request)
        self.assertEqual(provider.calls, [], "The provider saw an unprotected request.")
        with transaction.atomic():
            current = _transaction_id()
            with self.assertRaises(
                contract.ServiceCommandNotAuthorised,
                msg="A transaction on this database cannot cover a request naming another.",
            ):
                authority.qualify(request=replace(self.request, database_alias="elsewhere"))
            self.assertEqual(provider.calls, [], "The provider saw a request for another database.")
            decision = authority.qualify(request=self.request)
            self.assertEqual(
                provider.calls, [(self.request, current)],
                "The matching transaction must let this request reach the provider exactly once.",
            )
            self.assertEqual(
                decision.authority_reference, self.response.authority_reference,
                "The matching transaction must return the provider's own basis.",
            )

    def test_exact_response_required(self):
        """P3A-03. A lookalike or subclass cannot stand in for the exact response type."""
        values = asdict(self.response)
        for answer in ("allowed", values, _DerivedResponse(**values)):
            with self.subTest(kind=type(answer).__name__):
                self._refused(answer, "A response of the wrong type was treated as authority.")

    def test_provider_refuses(self):
        """P3A-04. A provider returning no authority cannot yield a qualified decision."""
        self._refused(None, "The command received authority after the provider declined it.")

    def _echo_changes(self):
        return {
            "database_alias": "elsewhere",
            "actor_pk": 38,
            "actor_identity_id": UUID("12e82ac7-8bad-476a-bbd6-3bdf7b4b86ae"),
            "actor_access_epoch": 7,
            "action": contract.ServiceCommandAction.REVIEW_WORK,
            "target_fingerprint": "e4" * 32,
            "request_reference": "submission-29",
            "idempotency_key": "work-20",
            "evaluated_at": self.request.evaluated_at + timedelta(microseconds=1),
        }

    def test_changed_echo(self):
        """P3A-05. An answer for different request facts cannot authorise this command."""
        changes = self._echo_changes()
        for field, value in changes.items():
            with self.subTest(field=field):
                self._refused(
                    replace(self.response, **{field: value}),
                    f"The provider changed {field} but the command still received authority.",
                )

    def test_invalid_authority_reference(self):
        """P3A-06. Only a bounded, canonical authority reference can support a decision."""
        invalid = {
            "missing": None,
            "text subclass": _DerivedReference("office:17"),
            "empty": "",
            "blank": " \t",
            "leading space": " office:17",
            "trailing space": "office:17 ",
            "decomposed text": "office:cafe\u0301",
            "too long": "x" * 256,
        }
        for reason, value in invalid.items():
            with self.subTest(reason=reason):
                self._refused(
                    replace(self.response, authority_reference=value),
                    f"The provider's invalid reference was accepted ({reason}).",
                )
        limit = "x" * 255
        with transaction.atomic():
            _, authority = self._binding(replace(self.response, authority_reference=limit))
            decision = authority.qualify(request=self.request)
            self.assertEqual(
                decision.authority_reference, limit,
                "A valid reference at the 255-character limit must survive unchanged.",
            )

    def _bad_input(self, request, answer, message):
        provider, authority = self._binding(answer)
        with transaction.atomic():
            _transaction_id()
            with self.assertRaises(contract.ServiceCommandNotAuthorised, msg=message):
                authority.qualify(request=request)
            self.assertEqual(provider.calls, [], "Malformed command facts reached the provider.")

    def test_action_needs_the_command_enum(self):
        """P3B-01. Equal-looking text cannot substitute for the command action on either side."""
        action = self.request.action.value
        self.assertIs(type(action), str, "The near match must be plain text.")
        self.assertEqual(action, self.request.action, "The text must compare equal to the genuine action.")
        self._refused(
            replace(self.response, action=action),
            "Text in the answer must be refused before the decision is encoded.",
        )
        self._bad_input(
            replace(self.request, action=action), self.response,
            "A text request must not borrow authority from an enum answer.",
        )

    def test_echo_is_the_same_instant(self):
        """P3B-02. The echo must preserve the instant across zones and London's repeated hour."""
        london = ZoneInfo("Europe/London")
        first = datetime(2026, 10, 25, 1, 30, tzinfo=london, fold=0)
        second = first.replace(fold=1)
        for local, other, hour in ((first, second, 0), (second, first, 1)):
            with self.subTest(fold=local.fold):
                utc = datetime(2026, 10, 25, hour, 30, tzinfo=timezone.utc)
                self.assertEqual(
                    local.astimezone(timezone.utc), utc,
                    "The two readings of 01:30 must refer to the expected UTC hours.",
                )
                request = replace(self.request, evaluated_at=local)
                self._refused(
                    replace(self.response, evaluated_at=other),
                    "The other reading of the same local hour is an hour away.",
                    request=request,
                )
                expected = contract.decision_reference_for(replace(self.response, evaluated_at=utc))
                for start, echo in ((local, utc), (utc, local)):
                    with self.subTest(answer_zone=str(echo.tzinfo)), transaction.atomic():
                        answer = replace(self.response, evaluated_at=echo)
                        _, authority = self._binding(answer)
                        decision = authority.qualify(request=replace(request, evaluated_at=start))
                        self.assertEqual(
                            (decision.evaluated_at.astimezone(timezone.utc), decision.decision_reference),
                            (utc, expected),
                            "An equivalent zone must preserve the instant and its decision reference.",
                        )
                        self.assertIs(
                            decision.evaluated_at.tzinfo, echo.tzinfo,
                            "The decision should keep the provider's representation of the instant.",
                        )
        naive = self.request.evaluated_at.replace(tzinfo=None)
        self._refused(
            replace(self.response, evaluated_at=naive),
            "A local reading without a zone cannot prove the same instant.",
        )

    def test_actor_key_and_epoch_are_exact_integers(self):
        """P3B-03. Actor key and epoch require genuine integers on both sides of the exchange."""
        request = replace(self.request, actor_pk=1, actor_access_epoch=0)
        answer = replace(self.response, actor_pk=1, actor_access_epoch=0)
        with transaction.atomic():
            _, authority = self._binding(answer)
            decision = authority.qualify(request=request)
            self.assertEqual(
                (decision.actor_pk, decision.actor_access_epoch), (1, 0),
                "The genuine key 1 and epoch 0 must still qualify.",
            )
        for name, flag in (("actor_pk", True), ("actor_access_epoch", False)):
            for value in (flag, float(flag), _DerivedInteger(flag)):
                with self.subTest(field=name, kind=type(value).__name__):
                    self.assertEqual(value, getattr(request, name), "The example must pass loose equality.")
                    self._refused(
                        replace(answer, **{name: value}),
                        f"A non-integer echo of {name} must not become part of a decision.",
                        request=request,
                    )
                    self._bad_input(
                        replace(request, **{name: value}), answer,
                        f"The request must supply an exact integer for {name}.",
                    )

    def test_decision_field_parity(self):
        """P3B-04. The fields checked, returned and hashed must stay aligned with the request."""
        request_names = {item.name for item in fields(self.request)}
        response_names = {item.name for item in fields(self.response)}
        changes = self._echo_changes()
        self.assertEqual(
            set(changes), request_names,
            "Every request field needs a distinct example that challenges its echo.",
        )
        self.assertEqual(
            response_names, request_names | {"authority_reference"},
            "Only the provider's reference may be added to the echoed request.",
        )
        with transaction.atomic():
            _, authority = self._binding(self.response)
            decision = authority.qualify(request=self.request)
            self.assertEqual(
                {item.name for item in fields(decision)}, response_names | {"decision_reference"},
                "The qualified decision must add only the decision reference.",
            )
            copied = asdict(decision)
            reference = copied.pop("decision_reference")
            self.assertEqual(copied, asdict(self.response), "A provider fact was lost or replaced.")
            encoded = contract.canonical_decision_bytes(self.response)
            original = json.loads(encoded)
            self.assertEqual(
                set(original), response_names | {"schema"},
                "The decision bytes must bind every answer field and the schema alone.",
            )
            domain = b"INTEVIA:S012:SERVICE_COMMAND_AUTHORITY_DECISION:v1\x00"
            self.assertEqual(
                reference, "s012d1:" + hashlib.sha256(domain + encoded).hexdigest(),
                "The decision reference must bind the complete encoded answer.",
            )
            changes["authority_reference"] = "office:alternative"
            for name, value in changes.items():
                with self.subTest(field=name):
                    variant = replace(self.response, **{name: value})
                    raw = contract.canonical_decision_bytes(variant)
                    changed = json.loads(raw)
                    self.assertEqual(
                        set(changed), set(original), "Changing a value altered the decision field set.",
                    )
                    self.assertEqual(
                        {key for key in original if original[key] != changed[key]}, {name},
                        f"Changing {name} must change exactly that field in the decision bytes.",
                    )
                    digest = contract.decision_reference_for(variant)
                    self.assertNotEqual(digest, reference, f"The decision reference ignored {name}.")
                    self.assertEqual(
                        digest, "s012d1:" + hashlib.sha256(domain + raw).hexdigest(),
                        f"The decision omitted part of the answer when {name} changed.",
                    )
                    _, altered = self._binding(variant)
                    if name in request_names:
                        with self.assertRaises(
                            contract.ServiceCommandNotAuthorised,
                            msg=f"The digest covers {name} but the echo let a different value through.",
                        ):
                            altered.qualify(request=self.request)
                    else:
                        accepted = altered.qualify(request=self.request)
                        self.assertEqual(
                            (accepted.authority_reference, accepted.decision_reference), (value, digest),
                            "Only the provider supplies this reference and the decision must bind it.",
                        )
