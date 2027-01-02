"""The inherited laws are entered once by the Founder Steward, and the Board minimum waits for an approved text."""

from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TransactionTestCase

from core import models
from core.management.commands import found_intevia, issue_platform_terms as site
from src.intevia.services import charter_entry, inherited_laws, root_genesis
from tests import root_genesis_support
from tests.second_step_support import code, turn_on

ROOT = Path(__file__).parents[1]
ENDPOINT = ("intevia-test-db.internal", 5432, "intevia", "intevia_web")
SESSION = ("intevia", "intevia_web", "intevia_web", 5432, 17, False, False, True)
SAMPLE = '{"board_makeup":{"minimum":3}}'
# The minimum as it is pinned. Each test below begins from an empty slot, as before the pin, and approves its own.
PINNED = inherited_laws.PLATFORM_MINIMUM


def run(action):
    output = StringIO()
    try:
        call_command("enter_inherited_laws", "--stage", "test", action, stdout=output)
    except CommandError as refusal:
        return output.getvalue(), str(refusal)
    return output.getvalue(), ""


def adoptions():
    return models.OrganismCommandReceipt.objects.filter(action="ADOPT_LAW").count()


class InheritedLawsInTheImageTests(SimpleTestCase):
    def test_the_websites_image_carries_every_text_the_laws_are_read_from(self):
        """A website reads both charters and the minimum of three from its image. Each is copied into it, and let through."""
        copied = [line.split()[1:-1] for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
                  if line.startswith("COPY ")]
        allowed = (ROOT / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
        for name in (*(charter.filename for charter in charter_entry.CHARTERS), PINNED.filename):
            path = "docs/constitution/" + name
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertTrue(any(path in sources for sources in copied), f"The Dockerfile must copy {path}.")
            self.assertIn("!" + path, allowed, f"The image's ignore list must let {path} through.")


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
        self.enterContext(patch.object(inherited_laws, "PLATFORM_MINIMUM", None))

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
        output, refusal = self.enter(answers=["no"] * 3, typed=[AssertionError("No secret before ACCEPT.")])
        self.assertIn("The entry was not accepted.", refusal)
        self.assertEqual(adoptions(), 0)
        good = code(secret, 1)
        output, refusal = self.enter(answers=["ACCPET", "ACCEPT"], typed=[password, good])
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
        self.assertIn("ALREADY ENTERED  Both charters", output)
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

    def test_no_organisation_is_founded_before_intevias_own(self):
        """TAR-1: WU3. Under real terms, with INTEVIA's own organisation not yet founded, a founding is refused in plain words before anything is recorded."""
        from types import SimpleNamespace
        from uuid import uuid4
        from src.intevia.services import organism_formation_service as formation
        from src.intevia.services.clock import database_now
        with self.assertRaisesMessage(inherited_laws.NotOpenYet, inherited_laws.NOT_OPEN):
            formation.OrganismFormationService(clock=database_now).found_living_organism(
                SimpleNamespace(accepted_terms_version_uuid=uuid4()))
        self.assertFalse(models.LivingOrganism.objects.exists())
        self.assertEqual(inherited_laws.opening(SimpleNamespace(is_fixture=True)), [],
                         "A disposable test database founds under disposable terms.")

    def test_the_doors_open_after_the_founding_and_the_three_laws_and_the_minimum_reads_as_words(self):
        """TAR-1: WU3 to WU5. After the founding the doors wait for both charters and the minimum of three, and open when the third is in force. The minimum's text holds the provision the Board rule reads and the words a person reads."""
        from types import SimpleNamespace
        from src.intevia.services import library_laws
        real = SimpleNamespace(is_fixture=False)
        self.assertEqual(len(inherited_laws.opening(real)), 1)
        self.found()
        self.assertEqual(len(inherited_laws.opening(real)), 3)
        self.enter()
        self.assertEqual(inherited_laws.opening(real), ["The minimum of three is not in force."])
        words = ("A Board has at least three people, and a vote at any level needs at least three people who can "
                 "vote. Your own rules can ask for more, never fewer.")
        text = '{"board_makeup":{"minimum":3},"title":"The minimum of three","words":"' + words + '"}'
        self.approve(text=text)
        self.assertEqual(self.enter()[1], "")
        self.assertEqual(inherited_laws.opening(real), [])
        self.assertEqual(library_laws.minimum_words(library_laws.governing_document(text)), words)
        self.assertEqual(inherited_laws._sets_minimum(text), True)

    def test_the_pinned_minimum_of_three_is_entered_with_the_charters_and_reads_as_his_words(self):
        """TAR-1: WV2, direction 184. The minimum of three is pinned: one entry by the Founder Steward puts both charters and the minimum in force, the doors open, and the law reads in the words he approved."""
        from types import SimpleNamespace
        from src.intevia.services import library_laws
        self.assertEqual(PINNED.approval, "64c0dbf39ea5697dedd5f37d6eb17c83cefe83279f9940761580afcfd208310d")
        self.found()
        with patch.object(inherited_laws, "PLATFORM_MINIMUM", PINNED):
            output, refusal = self.enter()
            self.assertEqual(refusal, "")
            self.assertIn("ENTERED  Board minimum of three, as one platform law.", output)
            self.assertIn("Every inherited law is in force.", run("--check")[0])
        self.assertEqual(inherited_laws.opening(SimpleNamespace(is_fixture=False)), [])
        stored = models.LibraryResourceVersion.objects.get(resource__resource_id=PINNED.resource, version_number=1)
        self.assertEqual(library_laws.minimum_words(library_laws.governing_document(stored.content)),
                         "A Board has at least three people, and a vote at any level needs at least three people "
                         "who can vote. Your own rules can ask for more, never fewer.")

    def test_the_short_words_belong_to_the_one_law_intevia_adopted(self):
        """Direction 248 (part 5, finding 6): the approved INTEVIA minimum displays its short wording. The six tested variations and the absence of an approved minimum do not qualify for that wording."""
        import json
        from uuid import uuid4
        from django.test import override_settings
        from django.urls import reverse
        from src.intevia.services import library_laws
        from tests.test_uc1_office_page import signed_in
        self.found()
        with patch.object(inherited_laws, "PLATFORM_MINIMUM", PINNED):
            self.assertEqual(self.enter()[1], "")
            org = self.lo.organism_id
            row, = (law for law in library_laws.our_laws(credential=self.founder.credential, organism_uuid=org)["laws"]
                    if law["library_reference"] == PINNED.resource)
            words = library_laws.words_for_reading(row)
            self.assertTrue(words.startswith("A Board has at least three people"))
            document = json.loads(row["content"])
            others = {
                "another name": {"library_reference": "sample:committee:rules"},
                "another class": {"class_name": "BYLAW"},
                "another organisation": {"issuer": uuid4()},
                "other words": {"content": json.dumps(document | {"words": "The committee meets in June."})},
                "one more rule": {"content": json.dumps(document | {"quorum": "Five."})},
                "the same text, written otherwise": {"content": json.dumps(document)},
            }
            for what, change in others.items():
                with self.subTest(what):
                    self.assertIsNone(library_laws.words_for_reading(row | change))
            with override_settings(ALLOWED_HOSTS=["testserver"]):
                page = signed_in(self.founder).get(
                    reverse("organisation_law_version", args=[org, row["binding"], row["version_number"]]))
            self.assertContains(page, words)
            self.assertNotContains(page, "board_makeup")
        with patch.object(inherited_laws, "PLATFORM_MINIMUM", None):
            self.assertIsNone(library_laws.words_for_reading(row), "With no approved minimum, no law has short words.")
