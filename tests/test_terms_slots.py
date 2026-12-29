"""Plan terms are recorded only from a filled slot, account terms only from a stage's release, each on its own site."""

from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase

from core.management.commands import issue_platform_terms as command
from core.models import OrganismEntitlementPolicyText, PlatformTermsVersion

ROOT = Path(__file__).parents[1]
CLUSTER = "testcluster0001"
SAMPLE = "SAMPLE TERMS FOR A TEST. THESE ARE NOT REAL TERMS.\n"
LATER = "SAMPLE TERMS FOR A TEST, SECOND VERSION. THESE ARE NOT REAL TERMS.\n"


def run(stage, kind, action):
    output = StringIO()
    try:
        call_command("issue_platform_terms", "--stage", stage, "--kind", kind, action, stdout=output)
    except CommandError as refusal:
        return output.getvalue(), str(refusal)
    return output.getvalue(), ""


class TermsSlotTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        super().setUp()
        self.assertFalse(PlatformTermsVersion.objects.exists(), "These tests need an empty account terms stream.")
        self.assertFalse(OrganismEntitlementPolicyText.objects.exists(), "These tests need no plan terms recorded.")
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(command, "FILES", self.folder))

    def site(self, stage):
        name = "fly.toml" if stage == "test" else "fly.production.toml"
        file = tomllib.loads((ROOT / name).read_text(encoding="utf-8"))
        env = dict(file["env"], FLY_APP_NAME=file["app"], FLY_REGION=file["primary_region"], INTEVIA_MODE="live")
        options = {"sslmode": "disable", "gssencmode": "disable", "connect_timeout": 5}
        host, tls = "intevia-test-db.internal", False
        if stage == "test":
            env["INTEVIA_DATABASE_TARGET"] = "test:volume"
        else:
            host, tls = f"direct.{CLUSTER}.flympg.net", True
            env.update(INTEVIA_DATABASE_TARGET="production:" + CLUSTER, INTEVIA_POSTGRES_HOST=host)
            options.update(sslmode="verify-full", sslrootcert=env["INTEVIA_POSTGRES_SSLROOTCERT"])
        db = dict(ENGINE="django.db.backends.postgresql", NAME="intevia", USER="intevia_web",
                  HOST=host, PORT="5432", OPTIONS=options)
        facts = ((host, 5432, "intevia", "intevia_web"),
                 ("intevia", "intevia_web", "intevia_web", 5432, 17, tls, False, True))
        self.enterContext(patch.object(command, "_configuration", return_value=("intevia.fly_settings", env, db)))
        self.enterContext(patch.object(command, "_connection_facts", return_value=facts))
        if stage == "production":
            # The isolated test database has its own stand-in cluster.
            made = replace(command.STAGES["production"] or command.STAGES["test"],
                           stage="production", app=file["app"], cluster=CLUSTER)
            self.enterContext(patch.dict(command.STAGES, {"production": made}))
        return file["app"]

    def fill(self, kind, stage, app, name, text=SAMPLE, approved_for=None):
        data = text.encode()
        pin = sha256(data).hexdigest()
        (self.folder / f"{kind}_{name}.txt").write_bytes(data)
        decision = "\n".join([
            "A sample approval for a test. It is not the Human Governor's.",
            f"Terms SHA-256 {pin}", f"Size {len(data)} bytes",
            f"Label {name}" if kind == "account" else f"Version {name}", f"App {app}", f"Kind {kind}",
            "First issue only." if kind == "account" else "A new version. Nothing is rewritten.",
            "For production." if (approved_for or stage) == "production" else "Not for production.",
            "End of the sample approval.", "",
        ]).encode()
        (self.folder / f"{kind}_{name}_approval.txt").write_bytes(decision)
        if kind == "account":
            ours = replace(command.STAGES["test"], stage=stage, app=app, cluster=CLUSTER if stage == "production" else "",
                           label=name, text=f"{kind}_{name}.txt", size=len(data), text_pin=pin,
                           approval=f"{kind}_{name}_approval.txt")
            decision = "\n".join(["A sample approval for a test. It is not the Human Governor's.", *ours.binding,
                                  "End of the sample approval.", ""]).encode()
            (self.folder / ours.approval).write_bytes(decision)
            ours = replace(ours, approval_size=len(decision), approval_pin=sha256(decision).hexdigest())
            self.enterContext(patch.dict(command.STAGES, {stage: ours}))
            return pin
        slot = command.Slot(name, f"{kind}_{name}.txt", len(data), pin,
                            f"{kind}_{name}_approval.txt", len(decision), sha256(decision).hexdigest())
        self.enterContext(patch.dict(command.SLOTS, {(kind, stage): slot}))
        return pin

    def test_production_stays_empty_and_names_what_is_missing(self):
        """An empty account release and empty plan slot refuse both actions without writing."""
        self.enterContext(patch.dict(command.SLOTS, {("plan", "production"): None}))
        self.enterContext(patch.dict(command.STAGES, {"production": None}))
        for kind in ("account", "plan"):
            for action in ("--check", "--issue"):
                with self.subTest(stage="production", kind=kind, action=action):
                    output, refusal = run("production", kind, action)
                    self.assertEqual(output, "")
                    self.assertIn("REFUSED. No approved terms are on file for production.", refusal)
                    self.assertIn("No write attempted.", refusal)
        self.site("production")
        for action in ("--check", "--issue"):
            with self.subTest(stage="production", kind="plan", action=action, release="made for this test"):
                output, refusal = run("production", "plan", action)
                self.assertEqual(output, "")
                self.assertIn("REFUSED. No plan terms are approved for the production site. Missing: ", refusal)
                self.assertIn("the Human Governor's approval file", refusal)
                self.assertIn("In force now: none.", refusal)
                self.assertIn("No write attempted.", refusal)
        self.assertFalse(PlatformTermsVersion.objects.exists())
        self.assertFalse(OrganismEntitlementPolicyText.objects.exists())

    def test_real_plan_approvals_bind_both_sites(self):
        """Both real approvals cover Text B for their own site and cannot cross sites."""
        with patch.object(command, "FILES", ROOT / "core" / "platform_terms"):
            for stage in ("test", "production"):
                slot, release = command.SLOTS[("plan", stage)], command.STAGES[stage]
                self.assertTrue(command._slot_body(slot, release))
            for source, target in (("test", "production"), ("production", "test")):
                with self.assertRaisesRegex(command.Refusal, "approval does not cover"):
                    command._slot_body(command.SLOTS[("plan", source)], command.STAGES[target])

    def test_the_test_site_records_text_b_as_he_approved_it(self):
        """WV6. The test site's slot holds Text B and his approval of it, by their own bytes, and records it as version 1."""
        self.enterContext(patch.object(command, "FILES", ROOT / "core" / "platform_terms"))
        slot = command.SLOTS[("plan", "test")]
        self.assertEqual((slot.size, slot.pin),
                         (2479, "9024e4d808335a3dd2cbd8d8300707de2cf9f27aa39556da1bab99a0157cfd17"))
        self.site("test")
        output, refusal = run("test", "plan", "--check")
        self.assertEqual((output.split()[0], refusal), ("READY", ""))
        output, refusal = run("test", "plan", "--issue")
        self.assertEqual((output.split()[0], refusal), ("ISSUED", ""))
        stored = OrganismEntitlementPolicyText.objects.get()
        self.assertEqual((stored.policy_version, stored.text_sha256), (1, slot.pin))
        self.assertEqual(sha256(stored.accepted_text.encode()).hexdigest(), slot.pin)
        self.assertIn("already recorded", run("test", "plan", "--issue")[1])

    def test_plan_terms_are_checked_then_recorded_once(self):
        """A filled plan slot checks without writing, records version 1 once, and then reports it in force."""
        app = self.site("test")
        pin = self.fill("plan", "test", app, "1")
        output, refusal = run("test", "plan", "--check")
        self.assertEqual(refusal, "")
        self.assertTrue(output.startswith("READY  stage=test"), output)
        self.assertIn("In force now: none", output)
        self.assertFalse(OrganismEntitlementPolicyText.objects.exists(), "A check must write nothing.")
        output, refusal = run("test", "plan", "--issue")
        self.assertEqual(refusal, "")
        self.assertTrue(output.startswith(f"ISSUED  stage=test  app={app}  kind=plan  version=1"), output)
        row = OrganismEntitlementPolicyText.objects.get()
        self.assertEqual((row.policy_version, row.accepted_text, row.text_sha256), (1, SAMPLE, pin))
        output, refusal = run("test", "plan", "--check")
        self.assertTrue(output.startswith("CURRENT  stage=test"), output)
        self.assertIn(f"In force now: version 1, SHA-256 (64) {pin}", output)
        output, refusal = run("test", "plan", "--issue")
        self.assertIn("Version 1 is already recorded.", refusal)
        self.assertEqual(OrganismEntitlementPolicyText.objects.count(), 1)
        self.assertFalse(PlatformTermsVersion.objects.exists(), "Plan terms must not touch the account terms.")

    def test_a_later_plan_version_is_a_new_row_with_the_next_number(self):
        """A later text takes the next version number as a new row, and the earlier row is left as it was."""
        app = self.site("test")
        first = self.fill("plan", "test", app, "1")
        self.assertEqual(run("test", "plan", "--issue")[1], "")
        before = list(OrganismEntitlementPolicyText.objects.values())
        self.fill("plan", "test", app, "3", LATER)
        self.assertIn("The next plan terms version is 2, not 3.", run("test", "plan", "--issue")[1])
        self.fill("plan", "test", app, "2", SAMPLE)
        self.assertIn("already recorded under another version", run("test", "plan", "--issue")[1])
        self.fill("plan", "test", app, "1", LATER)
        self.assertIn("Version 1 is recorded with a different text.", run("test", "plan", "--check")[1])
        self.assertEqual(list(OrganismEntitlementPolicyText.objects.values()), before, "Nothing may be rewritten.")
        second = self.fill("plan", "test", app, "2", LATER)
        output, refusal = run("test", "plan", "--issue")
        self.assertEqual(refusal, "")
        self.assertIn(f"In force now: version 2, SHA-256 (64) {second}", output)
        self.assertEqual(list(OrganismEntitlementPolicyText.objects.order_by("policy_version")
                              .values_list("policy_version", "text_sha256")), [(1, first), (2, second)])
        self.assertEqual(list(OrganismEntitlementPolicyText.objects.filter(policy_version=1).values()), before)

    def test_account_terms_record_on_production_from_their_own_slot(self):
        """A Production release on file records account terms on the production site, once."""
        app = self.site("production")
        pin = self.fill("account", "production", app, "SAMPLE-1")
        self.assertTrue(run("production", "account", "--check")[0].startswith("READY  stage=production"))
        self.assertFalse(PlatformTermsVersion.objects.exists(), "A check must write nothing.")
        output, refusal = run("production", "account", "--issue")
        self.assertEqual(refusal, "")
        self.assertTrue(output.startswith(f"ISSUED  stage=production  app={app}  label=SAMPLE-1"), output)
        row = PlatformTermsVersion.objects.get()
        self.assertEqual((row.version_label, row.text_body, row.is_fixture), ("SAMPLE-1", SAMPLE, False))
        output, refusal = run("production", "account", "--check")
        self.assertTrue(output.startswith("CURRENT  stage=production"), output)
        self.assertIn(f"Terms SHA-256 (64) {pin}", output)

    def test_an_approval_for_the_other_site_is_refused(self):
        """An approval written for the other site does not open this slot, on either site."""
        app = self.site("test")
        self.fill("plan", "test", app, "1", approved_for="production")
        self.assertIn("The approval does not cover this text, kind, target and label or version.",
                      run("test", "plan", "--issue")[1])
        slot = command.SLOTS[("plan", "test")]
        with patch.dict(command.SLOTS, {("plan", "production"): slot}):
            self.site("production")
            self.assertIn("The approval does not cover", run("production", "plan", "--issue")[1])
        self.assertFalse(OrganismEntitlementPolicyText.objects.exists())
