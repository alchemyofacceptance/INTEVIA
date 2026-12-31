"""First-issue authority, durable evidence and the first supported human registration."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta, timezone
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import secrets
import tomllib
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import SESSION_KEY
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, OperationalError, connection, connections, transaction
from django.test import Client, TransactionTestCase

from core.management.commands import issue_platform_terms as command
from core.models import (
    ContextualRoleAssignment, Identity, IdentityTransition, LearnerRegistration, LivingOrganism,
    OrganismMembership, PlatformTermsAcceptance, PlatformTermsVersion, RegistrationReceipt,
    RootGenesis, RootPublicationDeclaration,
)
from core.session import SESSION_ACCESS_EPOCH_KEY, SESSION_IDENTITY_KEY, SESSION_STARTED_AT_KEY
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import LearnerRegistrationService


LABEL = "ALPHA-TEST-1"
TEXT = "52da5a961539e0ab4933d9f96a731d10c537afe38a67afc2da9b9661f14afac9"
APPROVAL = "c352d46b780ac80324ee3e963da3454c46b94015b63faaec6d44497fcf33f3d8"
ENDPOINT = ("intevia-test-db.internal", 5432, "intevia", "intevia_web")
SESSION = ("intevia", "intevia_web", "intevia_web", 5432, 17, False, False, True)
AUTHORITY = "human-governor:sha256:" + APPROVAL
VERSIONS = PlatformTermsVersion.objects
PRIVATE = "untrusted-detail-must-never-appear"
RELEASE = command.STAGES["test"]
CLUSTER = "abcdefgh12345678"
FACTS = command._connection_facts


def release(**changes):
    """The test stage's release with some of its parts replaced, on file for the length of a with block."""
    return patch.dict(command.STAGES, {"test": replace(RELEASE, **changes)})


def account_counts():
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM public.core_identityresolution")
        resolutions = cursor.fetchone()[0]
    return (resolutions,) + tuple(model.objects.count() for model in (
        User, Identity, IdentityTransition, PlatformTermsAcceptance, RegistrationReceipt, LearnerRegistration,
    ))


def invoke(action, stage="test"):
    output, errors = StringIO(), StringIO()
    try:
        call_command("issue_platform_terms", "--stage", stage, action, stdout=output, stderr=errors)
    except CommandError as exc:
        return output.getvalue(), errors.getvalue() + str(exc)
    return output.getvalue(), errors.getvalue()


def register(password, confirm, label=LABEL):
    output = StringIO()
    with patch("builtins.input", side_effect=confirm), patch("getpass.getpass", return_value=password):
        call_command("provision_learner", username="first_reader", display_name="First Reader",
                     terms_version=label, stdout=output)
    return output.getvalue()


class PlatformTermsIssueTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        super().setUp()
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            self.assertRegex(cursor.fetchone()[0], r"^test_intevia_living_organism_[a-z0-9_]+$")
        self.assertTrue(Identity.objects.filter(canonical_username="care", access_state=Identity.AccessState.DEACTIVATED).exists())
        self.assertFalse(VERSIONS.exists(), "The first-issue tests need an empty terms stream.")
        self.body = (command.FILES / "alpha_test_1.txt").read_bytes()
        self.approval = (command.FILES / "alpha_test_1_approval.txt").read_bytes()
        site = tomllib.loads((Path(__file__).parents[1] / "fly.toml").read_text(encoding="utf-8"))
        self.env = dict(site["env"], FLY_APP_NAME=site["app"], FLY_REGION=site["primary_region"],
                        INTEVIA_MODE="live", INTEVIA_DATABASE_TARGET="test:volume")
        self.db = dict(ENGINE="django.db.backends.postgresql", NAME="intevia", USER="intevia_web",
                       HOST=ENDPOINT[0], PORT="5432",
                       OPTIONS={"sslmode": "disable", "gssencmode": "disable", "connect_timeout": 5})
        self.enterContext(patch.object(command, "_configuration",
                                       return_value=("intevia.fly_settings", self.env, self.db)))
        self.enterContext(patch.object(command, "_connection_facts", return_value=(ENDPOINT, SESSION)))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.text_path = self.folder / "alpha_test_1.txt"
        self.decision_path = self.folder / "alpha_test_1_approval.txt"

    def success(self, action, status):
        out, error = invoke(action)
        self.assertEqual(error, "", f"{action} must report {status} on the approved state.")
        self.assertTrue(out.startswith(status + " "), f"Expected {status}, saw {out!r}. Check issue durability.")
        self.assertNotIn(PRIVATE, out)
        return out

    def refuses(self, reason, action="--issue", stage="test"):
        before = list(VERSIONS.order_by("pk").values())
        out, error = invoke(action, stage)
        self.assertEqual(out, "", f"Expected refusal for {reason}, an issue receipt would mislead the operator.")
        self.assertIn(reason, error, "The operator needs the exact reason before taking the next step.")
        self.assertNotIn(PRIVATE, error)
        self.assertEqual(list(VERSIONS.order_by("pk").values()), before, "A refusal must preserve all terms.")
        return error

    def test_approval_binds_exact_target(self):
        """Only the independently pinned words and decision on the approved live test target can be issued."""
        for key, value in (("FLY_APP_NAME", "intevia-alpha-production"),
                           ("FLY_APP_NAME", "intevia-alpha-release-test"),
                           ("INTEVIA_FLY_STAGE", "production"), ("INTEVIA_MODE", "closed"),
                           ("INTEVIA_MODE", "check")):
            with self.subTest(field=key, value=value), patch.dict(self.env, {key: value}):
                self.refuses("not the live Alpha test website")
        for key, value, cause in (
            ("INTEVIA_DATABASE_TARGET", "production:abcdefgh", "private volume"),
            ("FLY_REGION", "ams", "London"),
            ("INTEVIA_POSTGRES_HOST", "other.internal", "approved direct endpoint"),
            ("INTEVIA_POSTGRES_SSLROOTCERT", PRIVATE, "Unexpected CA"),
            *((key, PRIVATE, "connection override") for key in (
                "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS", "PGHOST", "PGSSLMODE",
                "PGSSLROOTCERT", "INTEVIA_POSTGRES_TEST_DB", "DATABASE_URL")),
        ):
            with self.subTest(field=key), patch.dict(self.env, {key: value}):
                self.refuses(cause)
        for key, value in (("HOST", "other.internal"), ("PORT", "15432"), ("USER", "migrate_123"),
                           ("NAME", "other"), ("OPTIONS", {"sslmode": "require"})):
            with self.subTest(setting=key), patch.dict(self.db, {key: value}):
                self.refuses("direct test endpoint")
        for index, value in enumerate(("other", "owner", "migrate_123", 15432, 16, True, True, False)):
            actual = SESSION[:index] + (value,) + SESSION[index + 1:]
            with self.subTest(session=index), patch.object(command, "_connection_facts", return_value=(ENDPOINT, actual)):
                self.refuses("failed the website checks")
        with patch.object(command, "_configuration", return_value=("intevia.settings", self.env, self.db)):
            self.refuses("not the live Alpha test website")
        with patch.object(command, "_connection_facts", return_value=(("other", *ENDPOINT[1:]), SESSION)):
            self.refuses("connected endpoint")
        with transaction.atomic():
            self.refuses("outer transaction")
        with patch.object(command.MigrationExecutor, "migration_plan", return_value=[object()]):
            self.refuses("schema does not match")
        with release(label="ALPHA-TEST-2"):
            self.refuses("approval does not cover")
        with patch.object(command, "FILES", self.folder):
            self.text_path.write_bytes(self.body)
            self.decision_path.write_bytes(self.approval.replace(b"intevia-alpha-test", b"intevia-alpha-fake"))
            self.refuses("approval bytes")
            altered_scope = self.approval.replace(b"First issue only.", b"First issue also.")
            self.decision_path.write_bytes(altered_scope)
            with release(approval_pin=sha256(altered_scope).hexdigest()):
                self.refuses("approval does not cover")
            other_extract = b"!" + self.approval[1:]
            self.decision_path.write_bytes(other_extract)
            self.refuses("approval bytes")
            self.decision_path.write_bytes(self.approval)
            altered = b"X" + self.body[1:]
            self.text_path.write_bytes(altered)
            self.refuses("terms bytes")
            self.decision_path.write_bytes(self.approval.replace(TEXT.encode(), sha256(altered).hexdigest().encode()))
            self.refuses("terms bytes")
            with release(text_pin=sha256(altered).hexdigest()):
                self.refuses("approval bytes")
        for args in (["--issue"], ["--stage", "live", "--issue"]):
            with self.assertRaisesRegex(CommandError, "Invalid options"):
                call_command("issue_platform_terms", *args)
        for args in ([], ["--issue", "--check"], ["--issue", "--text", PRIVATE], ["--iss"],
                     ["--issue", "--issue"], ["--stage=test", "--issue"]):
            with self.subTest(args=args), self.assertRaisesRegex(CommandError, "Invalid options") as fault:
                call_command("issue_platform_terms", "--stage", "test", *args)
            self.assertNotIn(PRIVATE, str(fault.exception))
        self.assertFalse(VERSIONS.exists(), "An unapproved issue must never reach storage.")

    def test_input_is_safe_and_exact(self):
        """Missing, linked, unsafe or damaged inputs fail privately and the approved final LF survives."""
        with patch.object(command, "FILES", self.folder):
            self.refuses("terms file is missing")
            self.text_path.write_bytes(self.body)
            self.refuses("approval file is missing")
            self.decision_path.write_bytes(self.approval)
            self.text_path.unlink()
            source = self.folder / "linked"
            source.write_bytes(self.body)
            os.link(source, self.text_path)
            self.refuses("linked")
            self.text_path.unlink()
            alias = self.folder.parent / (self.folder.name + "-alias")
            try:
                os.symlink(source, self.text_path)
                os.symlink(self.folder, alias, target_is_directory=True)
            except (OSError, NotImplementedError):
                # This system cannot make a symbolic link for this account. The hard link above still ran.
                self.text_path.unlink(missing_ok=True)
            else:
                self.refuses("terms file is linked")
                self.text_path.unlink()
                self.text_path.write_bytes(self.body)
                with patch.object(command, "FILES", alias):
                    self.refuses("terms file is linked")
                alias.unlink()
                self.text_path.unlink()
            for invalid, reason in ((b"", "blank"), (b" \n", "blank"), (b"\xff", "UTF-8"),
                                    (b"\xef\xbb\xbf" + self.body, "unsafe"), (b"x\x00", "unsafe"),
                                    (b"x\r\n", "unsafe"), (self.body[:-1], "terms bytes"),
                                    (PRIVATE.encode(), "terms bytes")):
                with self.subTest(reason=reason, size=len(invalid)):
                    self.text_path.write_bytes(invalid)
                    self.refuses(reason)
        with patch.object(command, "database_now", side_effect=OperationalError(PRIVATE)):
            self.refuses("Reading the INTEVIA Clock failed")
        self.success("--issue", "ISSUED")
        self.assertTrue(self.body.endswith(b"\n"))
        self.assertEqual(VERSIONS.get().text_body.encode(), self.body, "The last byte is part of the decision.")

    def production(self):
        """The Production website's own settings, as fly.production.toml gives them, with the live mode on."""
        site = tomllib.loads((Path(__file__).parents[1] / "fly.production.toml").read_text(encoding="utf-8"))
        host = site["env"]["INTEVIA_POSTGRES_HOST"]
        cluster = host.split(".")[1]
        env = dict(site["env"], FLY_APP_NAME=site["app"], FLY_REGION=site["primary_region"],
                   INTEVIA_MODE="live", INTEVIA_DATABASE_TARGET="production:" + cluster)
        db = dict(ENGINE="django.db.backends.postgresql", NAME="intevia", USER="intevia_web", HOST=host, PORT="5432",
                  OPTIONS={"sslmode": "verify-full", "gssencmode": "disable", "connect_timeout": 5,
                           "sslrootcert": site["env"]["INTEVIA_POSTGRES_SSLROOTCERT"]})
        return cluster, host, env, db

    def test_production_is_shut_and_one_stages_words_are_refused_at_the_other(self):
        """An empty stage refuses. Words approved for one stage are refused at the other."""
        cluster, host, env, db = self.production()
        self.assertIsNotNone(command.STAGES["production"])
        moved = replace(RELEASE, stage="production", app=env["FLY_APP_NAME"], cluster=cluster)
        there = patch.object(command, "_configuration", return_value=("intevia.fly_settings", env, db))
        with there:
            with patch.dict(command.STAGES, {"production": None}):
                for action in ("--check", "--issue"):
                    error = self.refuses("No approved terms are on file for production", action, "production")
                    self.assertIn("No write attempted", error)
            # The test stage cannot be run on the Production website.
            self.refuses("not the live Alpha test website")
            # Test's release filed whole under Production: it belongs to the other stage.
            with patch.dict(command.STAGES, {"production": RELEASE}):
                self.refuses("not the live Alpha test website", "--issue", "production")
            # Test's words and approval filed as Production's own: the approval names the test app and scope.
            with patch.dict(command.STAGES, {"production": moved}):
                self.refuses("approval does not cover", "--issue", "production")
        # A Production release cannot be run on the test website.
        with patch.dict(command.STAGES, {"production": moved}):
            self.refuses("not the live Alpha production website", "--issue", "production")
        # Words made by this test alone, with an approval that names Production, open the same checks there.
        words = b"Words made by this test alone. Nobody approved them.\n"
        ours = replace(moved, label="TEST-MADE-1", text="made.txt", size=len(words),
                       text_pin=sha256(words).hexdigest(), approval="made_approval.txt")
        decision = "\n".join(["Made by this test.", *ours.binding, "No capture."]).encode() + b"\n"
        ours = replace(ours, approval_size=len(decision), approval_pin=sha256(decision).hexdigest())
        self.assertEqual(ours.binding[-3:], [f"App {env['FLY_APP_NAME']}", "First issue only.", "For production."])
        self.assertFalse(any(cluster in line for line in ours.binding), "The approval names no database.")
        (self.folder / "made.txt").write_bytes(words)
        (self.folder / "made_approval.txt").write_bytes(decision)
        endpoint = (host, 5432, "intevia", "intevia_web")
        secured = SESSION[:5] + (True,) + SESSION[6:]
        with (there, patch.dict(command.STAGES, {"production": ours}), patch.object(command, "FILES", self.folder)):
            with patch.object(command, "_connection_facts", return_value=(endpoint, SESSION)):
                self.refuses("SSL transport failed the website checks", "--check", "production")
            with patch.object(command, "_connection_facts", return_value=(endpoint, secured)):
                with patch.dict(db, {"OPTIONS": {key: value for key, value in db["OPTIONS"].items()
                                                 if key != "sslrootcert"}}):
                    self.refuses("direct production endpoint", "--check", "production")
                with patch.dict(env, {"INTEVIA_DATABASE_TARGET": "production:" + CLUSTER}):
                    self.refuses("approved cluster", "--check", "production")
                out, error = invoke("--check", "production")
        self.assertEqual(error, "")
        self.assertTrue(out.startswith(f"READY  stage=production  app={env['FLY_APP_NAME']}  label=TEST-MADE-1  "), out)
        self.assertFalse(VERSIONS.exists(), "Nothing in this test may reach storage.")

    def test_encryption_is_asked_at_this_end(self):
        """Whether the connection is encrypted is what this end says, whatever the database sees."""
        with connection.cursor() as cursor:
            info = connection.connection.info
            for encrypted in (True, False):
                here = SimpleNamespace(info=info, pgconn=SimpleNamespace(ssl_in_use=encrypted))
                with patch.object(command, "connection", SimpleNamespace(connection=here)):
                    self.assertIs(FACTS(cursor)[1][5], encrypted)

    def test_real_account_approvals_bind_both_sites(self):
        """Each issued approval covers its own text, and neither covers the other site's account terms."""
        from intevia import fly_database
        test, prod = command.STAGES["test"], command.STAGES["production"]
        self.assertEqual(prod.target.binding, fly_database.FIRST_HOME)
        with patch.object(command, "FILES", Path(__file__).parents[1] / "core" / "platform_terms"):
            for release in (test, prod):
                self.assertTrue(command._approved_body(release))
            for source, target in ((test, prod), (prod, test)):
                moved = replace(source, stage=target.stage, app=target.app, cluster=target.cluster)
                with self.assertRaisesRegex(command.Refusal, "approval does not cover"):
                    command._approved_body(moved)

    def test_a_guard_on_another_table_or_other_columns_is_refused(self):
        """C1-1679. Each guard must sit on its own table, on the columns it was installed for; the installed guards do."""
        real = command._guard_rows
        username, whole = "p1_identity_username_equal", "sb_platformtermsversion_immutable"

        def changed(name, change):
            def rows(cursor, names):
                found = real(cursor, names)
                at = [row[1] for row in found].index(name)
                return change(found, at, found[at])
            return rows

        table, columns = "guard is on another table", "does not cover the columns it was installed for"
        cases = (
            ("moved", whole, table, lambda rows, at, row: [*rows[:at], ("core_elsewhere", *row[1:]), *rows[at + 1:]]),
            ("copied", whole, table, lambda rows, at, row: [*rows, ("other_" + row[0][5:], *row[1:])]),
            ("narrowed", whole, columns, lambda rows, at, row: [*rows[:at], (*row[:4], "text_body"), *rows[at + 1:]]),
            ("widened", username, columns, lambda rows, at, row: [*rows[:at], (*row[:4], ""), *rows[at + 1:]]),
            ("removed", whole, "guard is missing or inactive", lambda rows, at, row: [*rows[:at], *rows[at + 1:]]),
        )
        for case, name, reason, change in cases:
            with self.subTest(case=case), patch.object(command, "_guard_rows", changed(name, change)):
                self.refuses(reason)
        with connection.cursor() as cursor:
            installed = {row[1]: row[4] for row in real(cursor, [username, whole])}
        self.assertEqual(installed, {username: "canonical_username", whole: ""})
        self.success("--check", "READY")

    def test_first_issue_is_current(self):
        """A read-only check surrounds one exact Clock-stamped non-fixture issue selected for registration."""
        before = account_counts()
        real_history = command._history
        modes = []

        def observe(stage, issue, body):
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('transaction_read_only'), current_setting('transaction_isolation')")
                modes.append(cursor.fetchone())
            return real_history(stage, issue, body)

        instants = []

        def clock(*args, **kwargs):
            instant = database_now(*args, **kwargs)
            instants.append(instant)
            return instant

        with patch.object(command, "_history", observe), patch.object(command, "database_now", clock):
            ready = self.success("--check", "READY")
            self.assertFalse(VERSIONS.exists())
            start = database_now()
            issued = self.success("--issue", "ISSUED")
            end = database_now()
            current = self.success("--check", "CURRENT")
        self.assertEqual(modes, [(m, "read committed") for m in ("on", "off", "on")],
                         "Only the middle action may write. Both checks must be read-only at the database.")
        row = VERSIONS.get()
        self.assertEqual((len(self.body), sha256(self.body).hexdigest(), sha256(self.approval).hexdigest()),
                         (808, TEXT, APPROVAL), "The release must carry the independently approved files.")
        trace = self.approval.splitlines()[-1].split(b"SHA-256 ")[1].split()[0].decode("ascii")
        self.assertNotEqual(APPROVAL, trace, "The public extract and the source record have distinct digests.")
        for receipt in (ready, issued, current):
            self.assertNotIn(trace, receipt, "The receipt must identify the public extract.")
            for fact in ("stage=test", "app=intevia-alpha-test", LABEL, "bytes=808", TEXT, APPROVAL):
                self.assertIn(fact, receipt)
        self.assertEqual(issued.replace("ISSUED", "CURRENT", 1), current)
        self.assertIn(str(row.terms_version_uuid), current)
        self.assertIn("Effective UTC " + row.effective_from.astimezone(timezone.utc).isoformat(), current)
        self.assertIn("Recorded UTC " + row.recorded_at.astimezone(timezone.utc).isoformat(), current)
        self.assertEqual((row.version_label, row.text_body.encode(), row.text_commitment, row.is_fixture,
                          row.published_by_authority_reference, row.cited_rulings, row.supersedes_id, row.effective_until),
                         (LABEL, self.body, "s015r1:" + TEXT, False, AUTHORITY, [AUTHORITY], None, None),
                         "Registration must see exactly the approved issue and its authority.")
        self.assertTrue(start <= row.effective_from <= row.recorded_at <= end)
        self.assertIn(row.effective_from, instants, "The start must be an exact reading of the database Clock.")
        selected = LearnerRegistrationService._latest_terms_version(effective_at=end, received_at=end)
        self.assertEqual(selected.terms_version_uuid, row.terms_version_uuid)
        self.assertEqual(account_counts(), before, "Publishing terms cannot accept them or register a person.")

    def test_existing_history_blocks_issue(self):
        """Reused labels, other current, future, expired, fixture and conflicting histories cannot be replaced."""
        now = database_now()
        day = timedelta(days=1)
        real_history = command._history
        cases = (
            ("future", {"effective_from": now + day}, "Other terms history"),
            ("expired", {"effective_from": now - 2 * day, "effective_until": now - day}, "Other terms history"),
            ("fixture", {"is_fixture": True}, "Different terms"),
            ("current", {}, "Different terms"),
            ("reused expired", {"version_label": LABEL, "effective_from": now - 2 * day,
                                "effective_until": now - day}, "label has already"),
        )
        for case, changes, reason in cases:
            def seeded(stage, issue, body):
                values = dict(command._values(stage, body), version_label="OTHER", effective_from=now)
                VERSIONS.create(**{**values, **changes})
                return real_history(stage, issue, body)

            with self.subTest(case=case), patch.object(command, "_history", seeded):
                self.refuses(reason)
        VERSIONS.create(**dict(command._values(RELEASE, self.body.decode()), is_fixture=True), effective_from=now)
        self.refuses("stored terms", "--check")
        self.refuses("label has already")
        VERSIONS.create(**dict(command._values(RELEASE, self.body.decode()), version_label="LATER"), effective_from=now)
        self.refuses("label has already", "--check")
        self.refuses("label has already")

    def test_only_one_issuer_wins(self):
        """Independent issuers, even with distinct valid labels, contend on one lock before the first insert."""
        locked, finish = Event(), Event()
        real_history = command._history
        pids = []

        def hold_first(stage, issue, body):
            pids.append(connection.connection.info.backend_pid)
            locked.set()
            if not finish.wait(12):
                raise TimeoutError("The competing issuer did not finish.")
            return real_history(stage, issue, body)

        def first():
            try:
                return invoke("--issue")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(command, "_history", hold_first):
            worker = pool.submit(first)
            try:
                if not locked.wait(10):
                    self.fail(f"The first issuer did not reach history inspection. Result {worker.result(timeout=2)}")
                self.assertNotEqual(pids[0], connection.connection.info.backend_pid)
                self.assertFalse(VERSIONS.exists(), "The barrier must precede the first insertion.")
                key = int(sha256(b"INTEVIA:PLATFORM_TERMS:ISSUE:1").hexdigest()[:15], 16)
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [key])
                    self.assertEqual(cursor.fetchone(), (False,), "The first issuer must hold the agreed stream lock.")
                with patch.object(command, "_history", real_history):
                    self.refuses("Another issue is running")
                    alternate = "ALPHA-TEST-2"
                    decision = self.approval.replace(LABEL.encode(), alternate.encode())
                    self.text_path.write_bytes(self.body)
                    self.decision_path.write_bytes(decision)
                    with (release(label=alternate, approval_pin=sha256(decision).hexdigest()),
                          patch.object(command, "FILES", self.folder)):
                        self.assertEqual(command._approved_body(command.STAGES["test"]).encode(), self.body)
                        self.refuses("Another issue is running")
            finally:
                finish.set()
            output, error = worker.result(timeout=10)
        self.assertEqual(error, "", "The first worker must commit the only issue.")
        self.assertIn("ISSUED", output)
        self.refuses("label has already")
        self.assertEqual(VERSIONS.get().version_label, LABEL)
        self.success("--check", "CURRENT")

    def test_uncertain_issue_is_reconciled(self):
        """A failed read-back rolls back and a lost commit acknowledgement reconciles through check alone."""
        observed = []

        def interrupted(*args):
            observed.append(VERSIONS.count())
            raise OperationalError(PRIVATE)

        with patch.object(command, "_verify", interrupted):
            self.refuses("Transaction rolled back")
        self.assertEqual(observed, [1], "The interruption must occur after one actual insert.")
        with patch.object(command, "_current", return_value=None):
            self.refuses("Registration does not select")
        with patch.object(PlatformTermsVersion, "refresh_from_db", autospec=True,
                          side_effect=lambda row: setattr(row, "effective_from", database_now() + timedelta(days=1))):
            self.refuses("start or number of versions changed")
        self.success("--check", "READY")
        real_commit = connection.commit

        def lost_response():
            real_commit()
            raise OperationalError(PRIVATE)

        with patch.object(connections["default"], "commit", lost_response):
            out, error = invoke("--issue")
        self.assertEqual(out, "", "A lost acknowledgement must never produce an issue receipt.")
        self.assertIn("Outcome unknown", error, "Only a fresh check can establish what committed.")
        self.assertIn("--check", error)
        self.assertNotIn(PRIVATE, error)
        connection.close()
        current = self.success("--check", "CURRENT")
        self.assertIn(str(VERSIONS.get().terms_version_uuid), current)
        self.refuses("label has already")
        self.assertEqual(VERSIONS.count(), 1)

    def test_first_human_reaches_home(self):
        """The first supported registration binds acceptance, identity and a real Home session without authority."""
        self.success("--issue", "ISSUED")
        row = VERSIONS.get()
        password = secrets.token_urlsafe(32)
        output = register(password, lambda prompt: "ACCEPT")
        self.assertTrue(output.startswith(self.body.decode()), "The displayed text must be the stored bytes.")
        self.assertFalse(password in output, "Private input reached the registration receipt.")
        registration = LearnerRegistration.objects.get()
        self.assertIn(str(registration.registration_uuid), output)
        identity = registration.identity
        user = identity.credential
        acceptance = PlatformTermsAcceptance.objects.get()
        receipt = RegistrationReceipt.objects.get()
        self.assertEqual((registration.registration_receipt, registration.entry_mode, registration.enterer_executor,
                          registration.authority_reference, registration.evidence_reference),
                         (receipt, "SUPPORTED", "management:provision_learner",
                          f"platform-terms-version:{row.terms_version_uuid}#registration",
                          f"platform-terms-acceptance:{acceptance.acceptance_uuid}"))
        self.assertEqual((acceptance.terms_version, acceptance.accepted_by_identity, acceptance.acceptance_kind,
                          acceptance.subject_reference, acceptance.accepted_by_access_epoch),
                         (row, identity, "REGISTRATION", f"learner-registration:{registration.registration_uuid}",
                          registration.actor_access_epoch), "Consent must belong to this person and this issue.")
        self.assertEqual((registration.effective_at, registration.received_at, acceptance.accepted_at,
                          acceptance.received_at), (receipt.received_at,) * 4)
        self.assertTrue(row.recorded_at <= receipt.received_at <= acceptance.recorded_at <= registration.recorded_at)
        self.assertEqual(LearnerRegistrationService._latest_terms_version(
            effective_at=receipt.received_at, received_at=receipt.received_at), row)
        with connection.cursor() as cursor:
            cursor.execute("SELECT canonical_username, display_name, credential_link "
                           "FROM public.core_identityresolution WHERE identity_id=%s", [identity.pk])
            self.assertEqual(cursor.fetchall(), [("first_reader", "First Reader", user.pk)])
        self.assertEqual(identity.access_state, Identity.AccessState.ACTIVE)
        self.assertEqual(list(identity.access_transitions.order_by("pk").values_list("action", flat=True)),
                         ["provision", "activate"])
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.get("/login/").status_code, 200)
        response = browser.post("/login/", {"username": user.username, "password": password,
                                            "csrfmiddlewaretoken": browser.cookies["csrftoken"].value}, follow=True)
        self.assertEqual(response.redirect_chain, [("/", 302)], "The first person must reach Home without an LO.")
        self.assertContains(response, "Your INTEVIA home")
        self.assertContains(response, "Signed in as First Reader")
        session = browser.session
        self.assertEqual((session.get(SESSION_KEY), session.get(SESSION_IDENTITY_KEY),
                          session.get(SESSION_ACCESS_EPOCH_KEY)),
                         (str(user.pk), str(identity.identity_id), identity.access_epoch),
                         "A login without a bound Identity and access epoch is not a valid session.")
        self.assertIsInstance(session.get(SESSION_STARTED_AT_KEY), int)
        self.assertFalse(user.is_staff or user.is_superuser or user.groups.exists() or user.user_permissions.exists())
        for model in (LivingOrganism, OrganismMembership, ContextualRoleAssignment, RootGenesis,
                      RootPublicationDeclaration):
            self.assertFalse(model.objects.exists(), f"Sign-in must not create {model.__name__}.")

    def test_acceptance_cannot_move(self):
        """A changed version at receipt or mismatched acceptance evidence leaves no registration records."""
        self.success("--issue", "ISSUED")
        original = VERSIONS.get()
        password = secrets.token_urlsafe(32)
        before = account_counts()

        def replace_before_accepting(prompt):
            body = "A separate historical test version.\n"
            VERSIONS.create(version_label="LATER", text_body=body,
                            text_commitment="s015r1:" + sha256(body.encode()).hexdigest(),
                            published_by_authority_reference="test:historical", effective_from=database_now(),
                            supersedes=original, is_fixture=True)
            return "ACCEPT"

        with self.assertRaisesRegex(CommandError, "acceptance has not been applied to the newer terms",
                                   msg="Accepting old words cannot authorise a different issue.") as fault:
            register(password, replace_before_accepting)
        self.assertIn(LABEL, str(fault.exception))
        self.assertIn("LATER", str(fault.exception))
        self.assertFalse(password in str(fault.exception), "Private input reached the refusal.")
        self.assertEqual(account_counts(), before, "A later version cannot inherit the earlier confirmation.")
        later = VERSIONS.get(version_label="LATER")
        actual_create = LearnerRegistration.objects.create

        def mismatch(**values):
            values["evidence_reference"] = "platform-terms-acceptance:" + str(original.terms_version_uuid)
            return actual_create(**values)

        with patch.object(LearnerRegistration.objects, "create", mismatch):
            with self.assertRaisesRegex(IntegrityError, "P1 registration requires acceptance of the latest terms"):
                with transaction.atomic():
                    register(password, lambda prompt: "ACCEPT", later.version_label)
        self.assertEqual(account_counts(), before, "The database guard must reject mislinked evidence atomically.")
