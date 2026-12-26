"""Founding with an existing account names each missing thing, and the road stays shut in service and database."""

from hashlib import sha256
from io import StringIO
import json
import secrets
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core import root_genesis_contract as contract
from core.management.commands import issue_platform_terms as terms_command
from core.models import Identity, LivingOrganism, PlatformTermsVersion, RootGenesis
from email_foundation.models import AddressRecord
from src.intevia.services import root_genesis
from src.intevia.services.clock import database_now
from tests.second_step_support import turn_on

SCOPE = "NOT_ISSUED_TEST_SCOPE"
INSERT = """
INSERT INTO public.core_rootgenesis
 (designation_uuid, canonical_reference, organism_uuid, scope, founder_id, nominee_id, basis_id,
  principal_invocation, designation_invocation, adoption_capture, request_bytes, request_fingerprint,
  decision_reference, request_reference, idempotency_key, effective_at, received_at)
VALUES (%s, 'intevia-root-lo', %s, %s, %s, %s, NULL, ''::bytea, ''::bytea, ''::bytea, %s, %s,
        'test-decision', 'test-request', 'test-key', %s, %s)
"""


class ExistingAccountFoundingTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        super().setUp()
        self.assertFalse(PlatformTermsVersion.objects.exists(), "These tests need an empty terms stream.")
        body = (terms_command.FILES / "alpha_test_1.txt").read_text(encoding="utf-8")
        self.terms = PlatformTermsVersion.objects.create(**terms_command._values(terms_command.STAGES["test"], body), effective_from=database_now())
        self.inactive = Identity.objects.get(canonical_username="care")
        self.assertEqual(self.inactive.access_state, Identity.AccessState.DEACTIVATED)
        self.founder, self.password = self.person("first_founder")
        self.other, _ = self.person("second_person")

    def person(self, username):
        password = secrets.token_urlsafe(32)
        with patch("builtins.input", side_effect=lambda prompt: "ACCEPT"), \
                patch("getpass.getpass", return_value=password):
            call_command("provision_learner", username=username, display_name=username.title(),
                         terms_version=terms_command.STAGES["test"].label, stdout=StringIO())
        return Identity.objects.get(canonical_username=username), password

    def confirm_address(self):
        AddressRecord.objects.create(identity=self.founder, verified_address="founder@example.invalid",
                                     verified_at=database_now())

    def nothing_founded(self):
        self.assertFalse(RootGenesis.objects.exists(), "A refusal must leave no root designation.")
        self.assertFalse(LivingOrganism.objects.filter(platform_root=True).exists())

    def service_refuses(self, cause, **changes):
        values = dict(organism_uuid=uuid4(), scope=SCOPE, founder_username="first_founder",
                      terms_version_uuid=self.terms.terms_version_uuid,
                      request_reference="test-request", idempotency_key="test-key", purpose="Test founding.",
                      genesis_terms_accepted=True)
        values.update(changes)
        with self.assertRaisesRegex(root_genesis.GenesisRefused, cause):
            root_genesis.execute_for_existing_accounts(root_genesis.ExistingAccountGenesisCommand(**values))
        self.nothing_founded()

    def database_refuses(self, cause, *, scope=SCOPE, founder=None, nominee=None, terms=None):
        founder = self.founder if founder is None else founder
        request = json.dumps({"terms_version_uuid": str(terms or self.terms.terms_version_uuid)}).encode()
        now = database_now()
        with self.assertRaisesRegex(IntegrityError, cause), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(INSERT, [uuid4(), uuid4(), scope, founder.pk, nominee and nominee.pk, request,
                                    sha256(request).hexdigest(), now, now])
        self.nothing_founded()

    def test_service_names_each_missing_thing_and_stays_shut(self):
        """The service refuses for each thing the founder lacks, and with all of it refuses the unissued scope."""
        self.service_refuses("cannot found with an existing account", scope=contract.SCOPE)
        self.service_refuses("explicit acceptance", genesis_terms_accepted=False)
        self.service_refuses("founder's account does not exist", founder_username="absent_person")
        self.service_refuses("founder's account is not active", founder_username="care")
        self.service_refuses("founder's email address is not confirmed")
        self.confirm_address()
        self.service_refuses("founder's two-factor authentication is not on")
        turn_on(self, self.founder, self.password)
        self.service_refuses("requires real platform terms", terms_version_uuid=uuid4())
        self.service_refuses("No invocation for this scope has been issued")
        with patch.object(contract, "SITE_INVOCATIONS", {"test": (SCOPE, "unused.txt", "0" * 64)}):
            self.service_refuses("bytes do not match the one pinned")

    def test_database_names_each_missing_thing_and_stays_shut(self):
        """The database rule refuses each missing thing by its own cause, and stores no row of an unissued scope."""
        self.database_refuses("R_GENESIS_NO_SUCCESSOR_AT_FOUNDING", nominee=self.other)
        self.database_refuses("R_GENESIS_FOUNDER_NOT_ACTIVE", founder=self.inactive)
        self.database_refuses("R_GENESIS_FOUNDER_ADDRESS_NOT_CONFIRMED")
        self.confirm_address()
        self.database_refuses("R_GENESIS_FOUNDER_SECOND_STEP_OFF")
        turn_on(self, self.founder, self.password)
        self.database_refuses("R_GENESIS_REAL_TERMS_REQUIRED", terms=uuid4())
        self.database_refuses("R_GENESIS_SCOPE_NOT_ISSUED")

    def test_alpha_scope_still_meets_the_alpha_rule(self):
        """A row of the Alpha scope is still judged by the Alpha rule, with or without a nominee."""
        self.database_refuses("R_GENESIS_INPUT_BINDING", scope=contract.SCOPE, nominee=self.other)
        self.database_refuses("R_GENESIS_INPUT_BINDING|R_GENESIS_ACCOUNT_BINDING", scope=contract.SCOPE)
