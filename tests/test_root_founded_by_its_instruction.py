"""Direction 175, box 1: with an instruction pinned for a site, a person who already has an account founds INTEVIA's own organisation, and other organisations can then be founded there."""

import re
from hashlib import sha256
from io import StringIO
from pathlib import Path
from uuid import uuid4

from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase
from unittest.mock import patch

from core import models, root_genesis_contract as contract
from src.intevia.services import organism_authority, root_genesis
from tests import second_step_support
from tests import test_root_founding_existing_account as road

RULE = "public.r_genesis_site_instruction(text)"


def pinned_in_the_database(case, scope, pin):
    """Give the database rule one pin for this test, and put the rule back exactly as it was afterwards."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [RULE])
        installed, = cursor.fetchone()

        def restore():
            with connection.cursor() as again:
                again.execute("CREATE OR REPLACE FUNCTION public.r_genesis_site_instruction(p_scope text) RETURNS text "
                              "LANGUAGE sql IMMUTABLE AS $rule$" + installed + "$rule$")
        case.addCleanup(restore)
        changed = installed
        if scope == contract.PC_SCOPE:
            # A test database is not a PC's Alpha, so migration 0243's rule gives the PC's scope nothing here.
            # For this test alone the PC's own row and its database-name guard are taken out, and the test's
            # own instruction is pinned for that scope.
            changed = re.sub(r"\('PC_ALPHA_REHEARSAL','[0-9a-f]{64}'\),", "", changed)
            changed = re.sub(r"\n\s+AND \(issued\.scope<>'PC_ALPHA_REHEARSAL' OR current_database\(\) ~ '[^']+'\)", "",
                             changed)
            case.assertNotIn("PC_ALPHA_REHEARSAL", changed)
        case.assertEqual(changed.count("(NULL::text,NULL::text))"), 1)
        cursor.execute("CREATE OR REPLACE FUNCTION public.r_genesis_site_instruction(p_scope text) RETURNS text "
                       "LANGUAGE sql IMMUTABLE AS $rule$" + changed.replace(
                           "(NULL::text,NULL::text))", "(%s,%s),(NULL::text,NULL::text))") + "$rule$",
                       [scope, pin])


class RootFoundedByItsInstructionTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True
    person = road.ExistingAccountFoundingTests.person
    confirm_address = road.ExistingAccountFoundingTests.confirm_address
    nothing_founded = road.ExistingAccountFoundingTests.nothing_founded

    def setUp(self):
        # Real test terms on file and one person registered under them, as the road's own tests begin.
        super().setUp()
        body = (road.terms_command.FILES / "alpha_test_1.txt").read_text(encoding="utf-8")
        self.terms = road.PlatformTermsVersion.objects.create(
            **road.terms_command._values(road.terms_command.STAGES["test"], body), effective_from=road.database_now())
        self.founder, self.password = self.person("first_founder")

    @patch("core.reserved_names.this_site", new=lambda: "a-test-site")
    def test_a_pinned_instruction_founds_it_once_with_no_successor_and_leaves_the_founding_authority(self):
        """TAR-1: BS3, TT1, TT3. With his instruction pinned for the site, the founder's existing account founds INTEVIA's own organisation: three offices, no successor named, and the founding authority every later organisation on the site rests on. Another person's instruction, or a second try, founds nothing."""
        self.confirm_address()
        second_step_support.turn_on(self, self.founder, self.password)
        text = "\n".join(["A test instruction. It is not the Human Governor's.", "Site: a-test-site", f"Scope: {road.SCOPE}",
                          "Founder: first_founder", f"Terms version: {self.terms.version_label}", ""]).encode()
        pin = sha256(text).hexdigest()
        values = dict(organism_uuid=uuid4(), scope=road.SCOPE, founder_username="first_founder",
                      terms_version_uuid=self.terms.terms_version_uuid, request_reference="test-request",
                      idempotency_key="test-key", purpose="Test founding.", genesis_terms_accepted=True, instruction=text)
        found = lambda **changes: root_genesis.execute_for_existing_accounts(
            root_genesis.ExistingAccountGenesisCommand(**dict(values, **changes)))
        with patch.object(contract, "SITE_INVOCATIONS", {"test": (road.SCOPE, "test.txt", pin)}):
            with self.assertRaisesRegex(Exception, "R_GENESIS_SCOPE_NOT_ISSUED"):
                found()  # Pinned in the service alone: the database still refuses.
            self.nothing_founded()
            pinned_in_the_database(self, road.SCOPE, pin)
            other = text.replace(b"Founder: first_founder", b"Founder: someone_else")
            with patch.object(contract, "SITE_INVOCATIONS", {"test": (road.SCOPE, "test.txt", sha256(other).hexdigest())}), \
                    self.assertRaisesRegex(root_genesis.GenesisRefused, "does not name this scope, this founder"):
                found(instruction=other)
            self.nothing_founded()
            root = found()
            with self.assertRaisesRegex(root_genesis.GenesisRefused, "GENESIS already exists"):
                found(organism_uuid=uuid4())
        genesis = models.RootGenesis.objects.get()
        self.assertEqual((root.platform_root, root.founder_identity_id, genesis.nominee_id, genesis.scope),
                         (True, self.founder.pk, None, road.SCOPE))
        self.assertEqual(models.RootSuccessorNomination.objects.count(), 0)
        self.assertEqual(sorted(models.ContextualRoleAssignment.objects.filter(
            membership__identity=self.founder, membership__living_organism=root).values_list(
                "role_definition__code", flat=True)), sorted(contract.FOUNDER_OFFICES))
        self.assertIsNotNone(organism_authority._founding_authority_principal("default"),
                             "Without this, no other organisation could ever be founded on the site.")

    def test_the_pc_stage_refuses_anywhere_that_is_not_the_alpha_on_one_pc(self):
        """TAR-1: WW1. The PC's stage of the founding command opens only the Alpha on one PC. Here, and on a Fly Machine dressed as that Alpha, it refuses in plain words and writes nothing."""
        from django.core.management.base import CommandError
        from core.management.commands import found_intevia
        with self.assertRaises(CommandError) as refused:
            call_command("found_intevia", "--stage", "pc", "--check", "--founder", "anyone")
        self.assertIn(found_intevia.NOT_THIS_PC, str(refused.exception))
        self.assertIn("Nothing was written.", str(refused.exception))
        dressed = ("intevia.alpha_settings", {"FLY_APP_NAME": "intevia-alpha-test"},
                   {"NAME": "intevia_alpha_throwaway_rehearsal", "HOST": "127.0.0.1"})
        with patch.object(found_intevia.site, "_configuration", return_value=dressed):
            with self.assertRaises(CommandError) as refused:
                call_command("found_intevia", "--stage", "pc", "--found", "--founder", "anyone")
        self.assertIn(found_intevia.NOT_THIS_PC, str(refused.exception))
        self.assertIn("Nothing was founded.", str(refused.exception))
        self.assertFalse(models.RootGenesis.objects.exists())

    def test_the_pcs_issued_instruction_is_pinned_and_a_database_that_is_not_a_pcs_alpha_holds_nothing_for_it(self):
        """TAR-1: WW1, XB1, direction 187. The PC's instruction is pinned by its own bytes and names the PC, its scope, its founder and its terms. In a database that is not a PC's own Alpha, such as a website's, the rule holds no instruction for the PC's scope, so nothing can be founded under it there."""
        scope, name, pin = contract.SITE_INVOCATIONS["pc"]
        data = (Path(road.terms_command.FILES).parent / "root_invocations" / name).read_bytes()
        self.assertEqual((scope, sha256(data).hexdigest(), len(data)), (contract.PC_SCOPE, pin, 780))
        lines = data.decode("utf-8").split("\n")
        for line in (f"Site: {contract.PC_SITE}", f"Scope: {scope}", "Founder: intevia_founder_steward",
                     "Terms version: PC-ALPHA-1", "Issued on: 24 December 2026"):
            self.assertIn(line, lines)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.r_genesis_site_instruction(%s), current_database()", [scope])
            held, database = cursor.fetchone()
            self.assertIsNone(held, f"{database} is not a PC's Alpha database and must hold no instruction.")
            cursor.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [RULE])
            self.assertIn(f"('{scope}','{pin}')", cursor.fetchone()[0])
        self.assertEqual(set(contract.SITE_INVOCATIONS), {"pc", "test", "production"}, "Each issued instruction has a stage.")

    def test_the_test_sites_issued_instruction_is_pinned_in_the_service_and_database(self):
        """TAR-1: The issued bytes name their site, founder and terms, and only their own scope is pinned."""
        scope, name, pin = contract.SITE_INVOCATIONS["test"]
        data = (Path(road.terms_command.FILES).parent / "root_invocations" / name).read_bytes()
        self.assertEqual((scope, name, len(data), sha256(data).hexdigest()),
                         ("TEST_SITE_FOUNDING", "test.txt", 971,
                          "3947777bbb18e5ce9c87d6f1ff27e386f8b8ca68438156a5a5abfd7ede84eb4e"))
        self.assertEqual(sha256(data).hexdigest(), pin)
        lines = data.decode("utf-8").splitlines()
        for line in ("Site: intevia-alpha-test", f"Scope: {scope}", "Founder: intevia_founder_steward",
                     "Terms version: ALPHA-TEST-1", "Issued on: 28 December 2026"):
            self.assertEqual(lines.count(line), 1)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.r_genesis_site_instruction(%s), public.r_genesis_site_instruction(%s)",
                           [scope, "PRODUCTION_SITE_FOUNDING"])
            self.assertEqual(cursor.fetchone(), (pin, None))

    def test_production_instruction_is_pinned_in_service_and_database(self):
        """The production bytes name their site and are pinned by the same database scope."""
        scope, name, pin = contract.SITE_INVOCATIONS["production"]
        data = (Path(road.terms_command.FILES).parent / "root_invocations" / name).read_bytes()
        self.assertEqual((scope, name, len(data), sha256(data).hexdigest()),
                         ("ALPHA_PRODUCTION_FOUNDING", "production.txt", 1053, pin))
        lines = data.decode("utf-8").splitlines()
        for line in ("Site: intevia-alpha-production", f"Scope: {scope}",
                     "Founder: intevia_founder_steward", "Terms version: ALPHA-PRODUCTION-1",
                     "Issued on: 29 December 2026"):
            self.assertEqual(lines.count(line), 1)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.r_genesis_site_instruction(%s)", [scope])
            self.assertEqual(cursor.fetchone()[0], pin)

    def test_production_instruction_founds_production_once_and_no_other_site(self):
        """Production's issued words found nothing on the test site, on the PC or where the site is unknown. On their own site the
        service and the database accept them once, for the founder and the terms that they name."""
        site = "intevia-alpha-production"
        # The join page gives him this username, with his own address (test_account_pages). Here it is given at once.
        with patch("core.reserved_names.person_refusal", return_value=None), \
                patch("builtins.input", return_value="ACCEPT"), patch("getpass.getpass", return_value=self.password):
            call_command("provision_learner", username="intevia_founder_steward", display_name="Rowan Hill",
                         terms_version=self.terms.version_label, stdout=StringIO())
        self.founder = models.Identity.objects.get(canonical_username="intevia_founder_steward")
        self.confirm_address()
        second_step_support.turn_on(self, self.founder, self.password)
        scope, name, _ = contract.SITE_INVOCATIONS["production"]
        release = road.terms_command.STAGES["production"]
        terms = road.PlatformTermsVersion.objects.create(**road.terms_command._values(
            release, (road.terms_command.FILES / release.text).read_text(encoding="utf-8")), effective_from=road.database_now())
        folder = Path(road.terms_command.FILES).parent / "root_invocations"
        values = dict(scope=scope, founder_username="intevia_founder_steward",
                      terms_version_uuid=terms.terms_version_uuid, request_reference="test-request",
                      idempotency_key="test-key", purpose="Test founding.", genesis_terms_accepted=True,
                      instruction=(folder / name).read_bytes())
        found = lambda **changes: root_genesis.execute_for_existing_accounts(
            root_genesis.ExistingAccountGenesisCommand(organism_uuid=uuid4(), **dict(values, **changes)))
        for other in ("intevia-alpha-test", contract.PC_SITE, None):
            with self.subTest(site=other), patch("core.reserved_names.this_site", return_value=other):
                with self.assertRaisesRegex(root_genesis.GenesisRefused, "does not name this site; nothing was created"):
                    found()
                self.nothing_founded()
        with patch("core.reserved_names.this_site", return_value=site):
            # Another site's issued words, under its own scope or under this one's, found nothing here.
            for stage in ("test", "pc"):
                its_scope, its_name, _ = contract.SITE_INVOCATIONS[stage]
                words = (folder / its_name).read_bytes()
                with self.subTest(stage=stage):
                    with self.assertRaisesRegex(root_genesis.GenesisRefused, "does not name this site"):
                        found(scope=its_scope, instruction=words)
                    with self.assertRaisesRegex(root_genesis.GenesisRefused, "do not match the one pinned for this scope"):
                        found(instruction=words)
                    self.nothing_founded()
            root = found()
            with self.assertRaisesRegex(root_genesis.GenesisRefused, "GENESIS already exists"):
                found()
        genesis = models.RootGenesis.objects.get()
        self.assertEqual((genesis.organism_uuid, genesis.founder_id, genesis.scope, genesis.nominee_id),
                         (root.organism_id, self.founder.pk, scope, None))

    def test_the_test_sites_instruction_cannot_found_on_another_or_unknown_site(self):
        """TAR-1: Test-site bytes cannot found on Production, on the PC, or where the site is unknown."""
        self.confirm_address()
        second_step_support.turn_on(self, self.founder, self.password)
        scope, name, _ = contract.SITE_INVOCATIONS["test"]
        data = (Path(road.terms_command.FILES).parent / "root_invocations" / name).read_bytes()
        command = root_genesis.ExistingAccountGenesisCommand(
            organism_uuid=uuid4(), scope=scope, founder_username="intevia_founder_steward",
            terms_version_uuid=self.terms.terms_version_uuid, request_reference="test-request",
            idempotency_key="test-key", purpose="Test founding.", genesis_terms_accepted=True, instruction=data)
        # The issued text names its founder. Keep the real account, its confirmed address, second step and
        # acceptance, while standing in for that name so this test isolates the site's check.
        with patch.object(self.founder, "canonical_username", "intevia_founder_steward"), \
             patch.object(root_genesis, "_existing_account", return_value=self.founder), \
             patch.object(root_genesis, "_found_by_instruction", return_value="site accepted") as found:
            for site in ("intevia-alpha-production", contract.PC_SITE, None):
                with self.subTest(site=site), patch("core.reserved_names.this_site", return_value=site):
                    with self.assertRaisesRegex(root_genesis.GenesisRefused,
                                                "does not name this site; nothing was created"):
                        root_genesis.execute_for_existing_accounts(command)
                    self.nothing_founded()
            found.assert_not_called()
            # A positive control reaches the founding call with the same instruction and prerequisites.
            with patch("core.reserved_names.this_site", return_value="intevia-alpha-test"):
                self.assertEqual(root_genesis.execute_for_existing_accounts(command), "site accepted")
            found.assert_called_once()
            self.nothing_founded()

    @patch("core.reserved_names.this_site", new=lambda: contract.PC_SITE)
    def test_after_his_own_founding_the_set_up_goes_on_and_never_gives_his_account_a_public_secret(self):
        """TAR-1: WW1, direction 184. After he founds INTEVIA on the PC with his own account, the demonstration set-up takes that founding as it is, his account is not counted among the demonstration accounts, and the set-up's own terms become the ones the account page offers, as the demonstration people need."""
        from core.accounts.second_step import demonstration
        from core.management.commands import setup_alpha_trustee as setup
        from src.intevia.services.identity_service import LearnerRegistrationService
        self.confirm_address()
        second_step_support.turn_on(self, self.founder, self.password)
        scope = contract.PC_SCOPE
        text = "\n".join(["A test instruction. It is not the Human Governor's.", "Site: intevia-alpha-on-this-pc",
                          f"Scope: {scope}", "Founder: first_founder",
                          f"Terms version: {self.terms.version_label}", ""]).encode()
        pin = sha256(text).hexdigest()
        pinned_in_the_database(self, scope, pin)
        with patch.object(contract, "SITE_INVOCATIONS", {"pc": (scope, "pc.txt", pin)}):
            root = root_genesis.execute_for_existing_accounts(root_genesis.ExistingAccountGenesisCommand(
                organism_uuid=uuid4(), scope=scope, founder_username="first_founder",
                terms_version_uuid=self.terms.terms_version_uuid, request_reference="found_intevia:pc",
                idempotency_key=f"found_intevia:pc:{scope}", purpose="Test founding.", genesis_terms_accepted=True,
                instruction=text))
        record = setup.root_record(None, {})
        self.assertEqual((record.organism_uuid, record.founder_id), (root.organism_id, self.founder.pk))
        self.assertTrue(setup.own_founding(record))
        self.assertNotIn(self.founder.pk, demonstration.fixture_identities(),
                         "His own account must never be treated as a demonstration account.")
        disposable, _ = setup.texts(provision=True)
        now = road.database_now()
        offered = LearnerRegistrationService._latest_terms_version(effective_at=now, received_at=now)
        self.assertEqual((offered.pk, offered.is_fixture), (disposable.pk, True),
                         "The demonstration people register under the set-up's own terms.")
        self.assertTrue(models.PlatformTermsAcceptance.objects.filter(
            accepted_by_identity=self.founder, terms_version=self.terms).exists(), "His own acceptance stands.")
