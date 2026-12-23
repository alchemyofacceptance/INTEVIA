"""The inherited laws are entered once by the Founder Steward, and the Board minimum waits for an approved text."""

from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase

from core import models
from core.management.commands import found_intevia, issue_platform_terms as site
from src.intevia.services import charter_entry, inherited_laws, root_genesis
from tests import root_genesis_support
from tests.second_step_support import code, turn_on

ROOT = Path(__file__).parents[1]
ENDPOINT = ("intevia-test-db.internal", 5432, "intevia", "intevia_web")
SESSION = ("intevia", "intevia_web", "intevia_web", 5432, 17, False, False, True)
SAMPLE = '{"board_makeup":{"minimum":3}}'


def run(action):
    output = StringIO()
    try:
        call_command("enter_inherited_laws", "--stage", "test", action, stdout=output)
    except CommandError as refusal:
        return output.getvalue(), str(refusal)
    return output.getvalue(), ""


def adoptions():
    return models.OrganismCommandReceipt.objects.filter(action="ADOPT_LAW").count()


class InheritedLawsCommandTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        super().setUp()
        file = tomllib.loads((ROOT / "fly.toml").read_text(encoding="utf-8"))
        env = dict(file["env"], FLY_APP_NAME=file["app"], FLY_REGION=file["primary_region"], INTEVIA_MODE="live",
                   INTEVIA_DATABASE_TARGET="test:volume")
        db = dict(ENGINE="django.db.backends.postgresql", NAME="intevia", USER="intevia_web", HOST=ENDPOINT[0],
                  PORT="5432", OPTIONS={"sslmode": "disable", "gssencmode": "disable", "connect_timeout": 5})
        self.enterContext(patch.object(site, "_configuration", return_value=("intevia.fly_settings", env, db)))
        self.enterContext(patch.object(site, "_connection_facts", return_value=(ENDPOINT, SESSION)))

    def found(self):
        command = root_genesis_support.command()
        self.lo = root_genesis.execute(command)
        self.founder = self.lo.founder_identity
        self.assertFalse(models.ProfileRole.objects.filter(identity=self.founder).exists(),
                         "The Founder Steward must need no role row to enter the laws.")
        return command.founder.password

    def enter(self, answers=("ACCEPT",), typed=None):
        output = StringIO()
        proof = patch("getpass.getpass", side_effect=typed) if typed else patch.object(found_intevia, "prove")
        with patch("builtins.input", side_effect=list(answers)), proof:
            try:
                call_command("enter_inherited_laws", "--stage", "test", "--enter", stdout=output)
            except CommandError as refusal:
                return output.getvalue(), str(refusal)
        return output.getvalue(), ""

    def approve(self, resource="intevia:sample:board-minimum", text=SAMPLE):
        folder = Path(self.enterContext(TemporaryDirectory()))
        (folder / "sample_minimum.json").write_bytes(text.encode())
        slot = inherited_laws.ApprovedLaw(resource, "sample_minimum.json", len(text.encode()),
                                          sha256(text.encode()).hexdigest(), "ARTICLE", "0" * 64)
        self.enterContext(patch.object(inherited_laws, "_TEXTS", folder))
        self.enterContext(patch.object(inherited_laws, "PLATFORM_MINIMUM", slot))
        return slot

    def test_nothing_is_read_or_entered_before_the_founding(self):
        """Where INTEVIA's own organisation is not founded, both actions refuse in plain words and ask nothing."""
        for action in ("--check", "--enter"):
            with self.subTest(action=action), patch("builtins.input", side_effect=AssertionError("No question.")):
                output, refusal = run(action)
                self.assertEqual(output, "")
                self.assertIn("REFUSED. INTEVIA's own organisation is not founded on this site.", refusal)
        self.assertEqual(adoptions(), 0)

    def test_check_names_each_law_and_writes_nothing(self):
        """Before the entry the check names both charters and the minimum as not in force, and writes nothing."""
        self.found()
        resources = models.LibraryResource.objects.count()
        output, refusal = run("--check")
        self.assertEqual(refusal, "")
        for charter in charter_entry.CHARTERS:
            self.assertIn(f"Its ratified text has SHA-256 (64) {charter.digest}", output)
        self.assertEqual(output.count("NOT IN FORCE  "), 3)
        self.assertIn(inherited_laws.NOT_APPROVED, output)
        self.assertIn("Not yet in force: Free Will Charter, CARE Constitutional Charter, Board minimum of three.", output)
        self.assertTrue(output.rstrip().endswith("Nothing was written."))
        self.assertEqual((adoptions(), models.LibraryResource.objects.count()), (0, resources))

    def test_the_founder_steward_enters_both_charters_once(self):
        """With ACCEPT, the password and a code, both charters are entered once; a repeat enters nothing more."""
        password = self.found()
        secret, _, _ = turn_on(self, self.founder, password)
        output, refusal = self.enter(answers=["no"], typed=[AssertionError("No secret before ACCEPT.")])
        self.assertIn("The entry was not accepted.", refusal)
        self.assertEqual(adoptions(), 0)
        good = code(secret, 1)
        output, refusal = self.enter(typed=[password, good])
        self.assertEqual(refusal, "")
        self.assertIn("ENTERED  Both charters", output)
        self.assertIn("NOT ADOPTED  Board minimum of three. " + inherited_laws.NOT_APPROVED, output)
        for shown in (password, good):
            self.assertNotIn(shown, output)
        self.assertEqual(adoptions(), 4, "Each charter is adopted as platform law and as INTEVIA's own.")
        checked, _ = run("--check")
        for charter in charter_entry.CHARTERS:
            self.assertIn(f"version 1, SHA-256 (64) {charter.digest}", checked)
        self.assertNotIn("NOT THE RATIFIED TEXT", checked)
        versions = models.LibraryResourceVersion.objects.count()
        output, refusal = self.enter()
        self.assertEqual(refusal, "")
        self.assertEqual((adoptions(), models.LibraryResourceVersion.objects.count()), (4, versions),
                         "A repeat must return the same receipts and enter nothing twice.")

    def test_one_platform_minimum_is_adopted_and_never_a_second(self):
        """An approved minimum is adopted once as platform law; a wrong text or a second minimum is refused."""
        self.found()
        self.approve(text='{"board_makeup":{"minimum":4}}')
        output, refusal = self.enter()
        self.assertIn("does not set a Board minimum of exactly three", output)
        self.assertEqual(adoptions(), 4)
        slot = self.approve()
        output, refusal = self.enter()
        self.assertEqual(refusal, "")
        self.assertIn("ENTERED  Board minimum of three, as one platform law.", output)
        self.assertIn(f"Board minimum law: {slot.resource}, version 1, SHA-256 (64) {slot.digest}", output)
        self.assertEqual(adoptions(), 5)
        self.assertIn("Every inherited law is in force.", run("--check")[0])
        self.enter()
        self.assertEqual(adoptions(), 5, "A repeat must not adopt the minimum again.")
        self.approve(resource="intevia:sample:another-minimum")
        output, refusal = self.enter()
        self.assertIn("Another inherited law already sets a Board minimum", output)
        self.assertIn("A second would close every Board.", output)
        self.assertEqual(adoptions(), 5)
        self.assertNotIn("PROBLEM", run("--check")[0])
