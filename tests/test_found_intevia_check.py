"""The founding check reads only, the founding stays shut without an invocation, and the production site keeps its safeguards."""

from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
import os
import re
import secrets
from tempfile import TemporaryDirectory
import tomllib
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.test import TransactionTestCase

from core import reserved_names, root_genesis_contract as contract
from core.management.commands import found_intevia, issue_platform_terms as terms
from core.models import Identity, LivingOrganism, PlatformTermsVersion, RootGenesis, SecondStep
from email_foundation.models import AddressRecord
from src.intevia.services import root_genesis
from tests.second_step_support import code, turn_on

ROOT = Path(__file__).parents[1]
CLUSTER = "testcluster0001"
TEST_ENDPOINT = ("intevia-test-db.internal", 5432, "intevia", "intevia_web")
TEST_SESSION = ("intevia", "intevia_web", "intevia_web", 5432, 17, False, False, True)
LIVE_ENDPOINT = (f"direct.{CLUSTER}.flympg.net", 5432, "intevia", "intevia_web")
LIVE_SESSION = ("intevia", "intevia_web", "intevia_web", 5432, 17, True, False, True)
SCOPE = "NOT_ISSUED_TEST_SCOPE"
# ACCEPT and KEEP the pinned test purpose.
ACCEPTED = ["ACCEPT", "KEEP"]


def founder_types(answers, output):
    """For ``input``: what the founder types. "<number>" is read from the screen, as they read it."""
    if not isinstance(answers, list):
        return answers
    waiting = iter(answers)

    def typed(prompt=""):
        answer = next(waiting)
        asked = re.search(r"(END|KEEP) <number>", answer)
        return answer.replace("<number>", re.findall(rf"{asked[1]} (\d+)", output.getvalue() + prompt)[-1]) if asked else answer
    return typed


def run(name, *arguments):
    output = StringIO()
    try:
        call_command(name, *arguments, stdout=output)
    except CommandError as refusal:
        return output.getvalue(), str(refusal)
    return output.getvalue(), ""


def his_address(case, founder):
    own = AddressRecord.objects.get(identity=founder).verified_address
    case.enterContext(patch.dict(os.environ, {reserved_names.FOUNDER_ADDRESS: own}))


def rows():
    return tuple(model.objects.count() for model in (
        User, Identity, PlatformTermsVersion, AddressRecord, SecondStep, RootGenesis, LivingOrganism))


class FoundingCheckTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def site(self, stage):
        name = "fly.toml" if stage == "test" else "fly.production.toml"
        file = tomllib.loads((ROOT / name).read_text(encoding="utf-8"))
        env = dict(file["env"], FLY_APP_NAME=file["app"], FLY_REGION=file["primary_region"], INTEVIA_MODE="live")
        options = {"sslmode": "disable", "gssencmode": "disable", "connect_timeout": 5}
        endpoint, session = TEST_ENDPOINT, TEST_SESSION
        if stage == "test":
            env["INTEVIA_DATABASE_TARGET"] = "test:volume"
        else:
            endpoint, session = LIVE_ENDPOINT, LIVE_SESSION
            env.update(INTEVIA_DATABASE_TARGET="production:" + CLUSTER, INTEVIA_POSTGRES_HOST=endpoint[0])
            options.update(sslmode="verify-full", sslrootcert=env["INTEVIA_POSTGRES_SSLROOTCERT"])
        db = dict(ENGINE="django.db.backends.postgresql", NAME="intevia", USER="intevia_web",
                  HOST=endpoint[0], PORT="5432", OPTIONS=options)
        self.enterContext(patch.object(terms, "_configuration", return_value=("intevia.fly_settings", env, db)))
        self.enterContext(patch.object(terms, "_connection_facts", return_value=(endpoint, session)))
        return env, db

    def person(self, username):
        password = secrets.token_urlsafe(32)
        with patch("builtins.input", side_effect=lambda prompt: "ACCEPT"), \
                patch("getpass.getpass", return_value=password):
            call_command("provision_learner", username=username, display_name=username.title(),
                         terms_version=terms.STAGES["test"].label, stdout=StringIO())
        return Identity.objects.get(canonical_username=username), password

    def check(self, *arguments, stage="test"):
        before = rows()
        output, refusal = run("found_intevia", "--stage", stage, "--check", *arguments)
        self.assertEqual(rows(), before, "The founding check must write nothing.")
        return output, refusal

    def test_check_names_each_need_and_the_first_missing(self):
        """On an empty test site the check writes nothing and names missing terms first, then the unissued invocation."""
        self.enterContext(patch.dict(contract.SITE_INVOCATIONS, clear=True))
        self.site("test")
        output, refusal = self.check()
        self.assertEqual(refusal, "", "The check reports; it does not refuse on a correct site.")
        self.assertIn("MISSING No platform terms are in force.", output)
        self.assertIn("OK      INTEVIA's own organisation has not been founded here yet.", output)
        self.assertIn("MISSING No founder is named.", output)
        self.assertIn("OK      No successor is named at the founding.", output)
        self.assertNotIn("nominee", output)
        self.assertIn("MISSING " + found_intevia.NO_INVOCATION, output)
        self.assertIn("First missing: No platform terms are in force.", output)
        self.assertTrue(output.rstrip().endswith("Nothing was written."))

    def test_check_follows_the_founder_through_each_requirement(self):
        """Each thing the founder lacks is named in turn, and with all of it the unissued invocation still stops it."""
        self.enterContext(patch.dict(contract.SITE_INVOCATIONS, clear=True))
        self.site("test")
        issued, refusal = run("issue_platform_terms", "--stage", "test", "--issue")
        self.assertEqual(refusal, "", "The approved test terms must issue for this test.")
        output, _ = self.check("--founder", "absent_person")
        self.assertIn("MISSING The founder's account absent_person does not exist on this site.", output)
        founder, password = self.person("first_founder")
        output, _ = self.check("--founder", "First_Founder")
        self.assertIn("OK      Platform terms " + terms.STAGES["test"].label + " are in force.", output)
        self.assertIn("OK      The founder's account First_Founder is active.", output)
        self.assertIn("MISSING The founder's email address is not confirmed.", output)
        self.assertIn("First missing: The founder's own email address is not set on this site.", output)
        turn_on(self, founder, password)
        # Any confirmed address is not enough: it is his own, and the check never prints either.
        for kept in ("", "another@example.invalid"):
            with patch.dict(os.environ, {reserved_names.FOUNDER_ADDRESS: kept}):
                output, _ = self.check("--founder", "first_founder")
            self.assertIn("MISSING The founder's email address is not confirmed.", output)
            self.assertNotIn("@", output)
        his_address(self, founder)
        output, refusal = self.check("--founder", "first_founder")
        self.assertIn("OK      The founder's two-factor authentication is on.", output)
        self.assertEqual(refusal, "")
        self.assertEqual([line for line in output.splitlines() if line.startswith("MISSING ")],
                         ["MISSING " + found_intevia.NO_INVOCATION],
                         "With every other need met, only the unissued invocation may remain.")
        self.assertIn("NOT READY  stage=test  First missing: " + found_intevia.NO_INVOCATION, output)

    def test_check_refuses_off_the_live_site_and_wrong_options(self):
        """Off the approved website the check refuses with its cause, and wrong options refuse before any read."""
        env, db = self.site("test")
        with patch.dict(env, {"FLY_APP_NAME": "intevia-alpha-production"}):
            output, refusal = self.check()
        self.assertEqual(output, "")
        self.assertIn("REFUSED. This is not the live Alpha test website.", refusal)
        self.assertIn("Nothing was written.", refusal)
        with patch.object(terms, "_connection_facts", return_value=(("elsewhere", *TEST_ENDPOINT[1:]), TEST_SESSION)):
            self.assertIn("not the approved test endpoint", self.check()[1])
        for arguments in (("--stage", "test", "--check", "--found"), ("--stage", "test"),
                          ("--stage", "beta", "--check"), ("--stage", "test", "--check", "--nominee", "someone")):
            with self.subTest(arguments=arguments):
                before = rows()
                output, refusal = run("found_intevia", *arguments)
                self.assertEqual(output, "")
                self.assertIn("REFUSED. Nothing was read or written.", refusal)
                self.assertEqual(rows(), before)

    def ready_founder(self):
        self.site("test")
        self.assertEqual(run("issue_platform_terms", "--stage", "test", "--issue")[1], "")
        founder, password = self.person("first_founder")
        secret, _, _ = turn_on(self, founder, password)
        his_address(self, founder)
        return password, secret

    def pin(self, founder="first_founder"):
        folder = Path(self.enterContext(TemporaryDirectory()))
        text = "\n".join(["A test invocation. It is not the Human Governor's.", f"Site: {terms.STAGES['test'].app}",
                          f"Scope: {SCOPE}", f"Founder: {founder}", f"Terms version: {terms.STAGES['test'].label}", ""])
        (folder / "test.txt").write_bytes(text.encode())
        purpose = b"Made-up words for a test."
        (folder / "test-purpose.txt").write_bytes(purpose)
        self.enterContext(patch.object(contract, "SITE_PURPOSES",
                                       {"test": ("test-purpose.txt", sha256(purpose).hexdigest())}))
        # The founding service reads the site's own name, so this process stands in for the test site.
        self.enterContext(patch("core.reserved_names.this_site", new=lambda: terms.STAGES["test"].app))
        self.enterContext(patch.object(found_intevia, "INVOCATIONS", folder))
        self.enterContext(patch.object(contract, "SITE_INVOCATIONS",
                                       {"test": (SCOPE, "test.txt", sha256(text.encode()).hexdigest())}))
        return text

    def found(self, answers, typed):
        output = StringIO()
        with patch("builtins.input", side_effect=founder_types(answers, output)), patch("getpass.getpass", side_effect=typed):
            try:
                call_command("found_intevia", "--stage", "test", "--found", "--founder", "first_founder",
                             stdout=output)
            except CommandError as refusal:
                return output.getvalue(), str(refusal)
        return output.getvalue(), ""

    def test_found_stays_shut_without_an_invocation(self):
        """With no invocation pinned for the site, --found refuses before it asks anything and founds nothing."""
        self.enterContext(patch.dict(contract.SITE_INVOCATIONS, clear=True))
        self.ready_founder()
        before = rows()
        output, refusal = self.found(AssertionError("No question may be asked."), AssertionError("No secret."))
        self.assertEqual(output, "")
        self.assertIn("REFUSED. " + found_intevia.NO_INVOCATION, refusal)
        self.assertIn("Nothing was founded.", refusal)
        self.assertEqual(rows(), before)

    def test_found_asks_accept_then_password_and_code(self):
        """Under a pinned invocation --found needs ACCEPT, the password and an unused code, and five misses stop it."""
        password, secret = self.ready_founder()
        text = self.pin()
        self.assertIn("READY  stage=test", self.check("--founder", "first_founder")[0])
        output, refusal = self.found(["yes"] * 3, AssertionError("No secret before ACCEPT."))
        self.assertIn(text, output, "The invocation's text must be shown before ACCEPT is asked.")
        self.assertIn("The invocation was not accepted.", refusal)
        output, refusal = self.found(["ACCEPT", "no", "no", "no"], AssertionError("No secret before the purpose."))
        self.assertIn("The purpose was not kept. Nothing was founded.", refusal)
        output, refusal = self.found(ACCEPTED, ["not-the-password"] * 3)
        self.assertIn("password was not accepted", refusal)
        good = code(secret, 1)
        wrong = "918273" if good != "918273" else "918274"
        output, refusal = self.found(ACCEPTED, [password, good])
        # An instruction pinned in the code alone: the database holds none for this scope and refuses the founding.
        self.assertIn("The command failed while working.", refusal, "The database must keep the road shut.")
        self.assertIn("Nothing was founded.", refusal)
        self.assertFalse(RootGenesis.objects.exists())
        output, refusal = self.found(ACCEPTED, [password, good, wrong, wrong, wrong, wrong])
        self.assertEqual(output.count("That code was not accepted."), 4, "A used code and wrong codes are asked again.")
        self.assertIn("Five wrong codes. The founding was stopped", refusal)
        for shown in (output, refusal):
            self.assertNotIn(good, shown)
            self.assertNotIn(password, shown)
        self.assertFalse(RootGenesis.objects.exists())

    def test_found_refuses_an_invocation_for_another_founder(self):
        """A pinned invocation that names another founder leaves the check not ready and the founding refused."""
        self.ready_founder()
        self.pin(founder="someone_else")
        self.assertIn("MISSING The pinned invocation does not name this site",
                      self.check("--founder", "first_founder")[0])
        output, refusal = self.found(AssertionError("No question may be asked."), AssertionError("No secret."))
        self.assertIn("The pinned invocation does not name this site", refusal)

    def test_found_prints_a_receipt_when_the_service_founds(self):
        """When the founding service returns a root, --found prints a receipt that names no successor."""
        password, secret = self.ready_founder()
        self.pin()
        at = found_intevia.database_now()
        root = SimpleNamespace(organism_id=uuid4(), current_state_effective_at=at)
        with patch.object(root_genesis, "execute_for_existing_accounts", return_value=root) as founding:
            output, refusal = self.found(["ACCEPT", "KPEE", "KEEP"], ["not-the-password", password, code(secret, 1)])
        self.assertEqual(refusal, "")
        self.assertIn("That password was not accepted. Try again.", output)
        command = founding.call_args.args[0]
        self.assertEqual(command.purpose, "Made-up words for a test.", "The founder's own words, and no note of the command's.")
        self.assertEqual((command.scope, command.founder_username, command.genesis_terms_accepted),
                         (SCOPE, "first_founder", True))
        for line in ("FOUNDED  stage=test", f"Organisation {root.organism_id}", "Successor: none named.", f"UTC {at.isoformat()}"):
            self.assertIn(line, output)

    def test_a_lost_answer_is_never_told_as_nothing_was_founded(self):
        """Direction 226, finding 5. When the service founded and the receipt failed, or its answer never came back, the command says so and sends him to the record. A refusal of the service still says that nothing was created."""
        self.ready_founder()
        self.pin()
        proved = patch.object(found_intevia, "prove")
        from psycopg.errors import SerializationFailure
        aborted = OperationalError()
        aborted.__cause__ = SerializationFailure()
        for case, outcome, words, never in (
            ("the receipt fails", {"return_value": SimpleNamespace(organism_id=uuid4())}, "FOUNDED. ", "Nothing was founded"),
            ("the database confirms rollback", {"side_effect": aborted}, "REFUSED. ", "NOT CONFIRMED"),
            ("the answer is lost", {"side_effect": OperationalError("lost")}, "NOT CONFIRMED. ", "Nothing was founded"),
            ("the service refuses", {"side_effect": root_genesis.GenesisRefused("A cause; nothing was created.")},
             "REFUSED. A cause; nothing was created.", "look at the record"),
        ):
            with self.subTest(case=case), proved, \
                    patch.object(root_genesis, "execute_for_existing_accounts", **outcome):
                refusal = self.found(ACCEPTED, [])[1]
                self.assertTrue(refusal.startswith(words), refusal)
                self.assertNotIn(never, refusal)
                if not words.startswith("REFUSED."):
                    self.assertIn("look at the record: run found_intevia --stage test --check", refusal)

    def test_production_stage_keeps_the_site_safeguards(self):
        """The production stage admits only the production website on its approved cluster over verified TLS."""
        env, db = self.site("production")
        release = replace(terms.STAGES["test"], stage="production", app=env["FLY_APP_NAME"], cluster=CLUSTER)
        self.enterContext(patch.dict(terms.STAGES, {"production": release}))
        self.assertEqual(release.target.binding, "production:" + CLUSTER)
        cases = (
            (env, "FLY_APP_NAME", "intevia-alpha-test", "not the live Alpha production website"),
            (env, "INTEVIA_FLY_STAGE", "test", "not the live Alpha production website"),
            (env, "INTEVIA_MODE", "demo", "not the live Alpha production website"),
            (env, "INTEVIA_DATABASE_TARGET", "production:othercluster01", "does not match the approved cluster"),
            (env, "INTEVIA_POSTGRES_SSLMODE", "require", "Wrong database setting"),
            (env, "DATABASE_URL", "x", "Remove the database connection override"),
            (db, "HOST", "direct.othercluster01.flympg.net", "direct production endpoint"),
            (db, "USER", "postgres", "direct production endpoint"),
            (db, "OPTIONS", {"sslmode": "verify-full", "gssencmode": "disable", "connect_timeout": 5},
             "direct production endpoint"),
        )
        for mapping, key, value, cause in cases:
            with self.subTest(setting=key, value=value), patch.dict(mapping, {key: value}):
                output, refusal = run("issue_platform_terms", "--stage", "production", "--check")
                self.assertEqual(output, "")
                self.assertIn(cause, refusal, "Each wrong setting must show its own cause.")
        output, refusal = run("issue_platform_terms", "--stage", "test", "--check")
        self.assertIn("not the live Alpha test website", refusal, "The test stage must not run on production.")
        with connection.cursor() as cursor:
            for index, wrong in ((5, False), (4, 16), (1, "postgres")):
                actual = list(LIVE_SESSION)
                actual[index] = wrong
                with self.subTest(session=index), patch.object(
                        terms, "_connection_facts", return_value=(LIVE_ENDPOINT, tuple(actual))):
                    with self.assertRaises(terms.Refusal):
                        terms._session(cursor, release)
            terms._target("production", release)
            terms._session(cursor, release)
