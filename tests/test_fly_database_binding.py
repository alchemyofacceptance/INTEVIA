"""C1-1323. Protected database identity. No provider, Docker or database access."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import inspect
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import ModuleType
from unittest.mock import Mock, patch

from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import SimpleTestCase

import intevia
from intevia import fly_database as db, fly_migrate

with patch.dict(os.environ, RUNNER_TEMP=".", GITHUB_EVENT_NAME="workflow_dispatch", FLY_OPERATION="promote-production"):
    from ops.fly import release as r


ROOT = Path(__file__).resolve().parents[1]
NEW = "0123456789abcdef"
OTHER = "fedcba9876543210"
IMAGE = "sha256:" + "a" * 64


def web(selected):
    app = "intevia-alpha-" + selected.stage
    return dict(selected.connection, INTEVIA_DATABASE_TARGET=selected.binding,
                FLY_APP_NAME=app, FLY_REGION="lhr", INTEVIA_POSTGRES_USER="intevia_web",
                INTEVIA_SECOND_STEP_KEY="1:" + "ab"*32,
                DJANGO_SECRET_KEY="x"*52, INTEVIA_APPLICATION_LINK_SIGNING_KEY="y"*52,
                INTEVIA_POSTGRES_PASSWORD="synthetic", ALLOWED_HOSTS=app+".fly.dev",
                CSRF_TRUSTED_ORIGINS="https://"+app+".fly.dev")


def separate_settings():
    # The Fly settings change the DATABASES they import. Give them a copy, never the test runner's own.
    base = ModuleType("intevia.settings")
    base.__dict__.update(runpy.run_path(str(ROOT/"intevia/settings.py")))
    return base


def settings(env):
    # Load the carried modules from disk without changing the test runner's Django connection.
    with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules):
        sys.modules["intevia.settings"] = separate_settings()
        return runpy.run_module("intevia.fly_settings")["DATABASES"]["default"]


def production(ident=NEW):
    return db.target("production", "production:" + ident)


def own_connection():
    return {key: connection.settings_dict[key] for key in ("HOST", "PORT", "NAME", "USER")}


class DatabaseBindingTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.before = own_connection()

    def tearDown(self):
        self.assertEqual(own_connection(), self.before, "This test moved the test runner's own database.")
        super().tearDown()

    def test_same_image_on_private_test_and_approved_production(self):
        """One settings source accepts the plain test Machine and both approved production hosts."""
        initial = web(db.target("test"))
        initial.pop(db.APPROVAL)
        self.assertEqual(settings(initial)["HOST"], "intevia-test-db.internal")
        with patch.object(Path, "is_file", return_value=True), patch.object(os, "access", return_value=True):
            for ident in (r.LEGACY_PRODUCTION, NEW):
                for mode in ("live", "check"):
                    state = settings(dict(web(production(ident)), INTEVIA_MODE=mode))
                    self.assertEqual((state["HOST"], state["NAME"], state["PORT"], state["USER"]),
                                     ("direct."+ident+".flympg.net", "intevia", "5432", "intevia_web"))
                    self.assertEqual(state["OPTIONS"]["sslmode"], "verify-full")
                    self.assertEqual(state["OPTIONS"]["sslrootcert"], "/etc/ssl/certs/ca-certificates.crt")
            # Exercise the real supervisor entry up to the first child, without spawning a web server.
            env = dict(web(production()), INTEVIA_MODE="live")
            with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules), patch.dict(vars(intevia)), \
                    patch.object(sys, "argv", ["website", "start"]), patch("signal.signal"), \
                    patch("subprocess.Popen", side_effect=SystemExit("web launch")) as child:
                sys.modules.pop("intevia.fly_settings", None)
                vars(intevia).pop("fly_settings", None)
                sys.modules["intevia.settings"] = separate_settings()
                with self.assertRaisesRegex(SystemExit, "^web launch$"):
                    runpy.run_module("intevia.fly_process", run_name="__main__")
                self.assertEqual(child.call_args.args[0][-1], "web")
                self.assertEqual(db.checked(child.call_args.kwargs["env"]), production())
        with patch.object(Path, "is_file", return_value=False), self.assertRaisesRegex(ImproperlyConfigured, "CA"):
            settings(web(production()))

    def test_image_refuses_overrides_and_cross_stage_targets(self):
        """Reject overrides, aliases, wrong stage, login, region, transport and malformed host labels."""
        attempts = [
            ("INTEVIA_POSTGRES_HOST", "pgbouncer."+NEW+".flympg.net"),
            ("INTEVIA_POSTGRES_HOST", "alias.invalid"),
            ("INTEVIA_POSTGRES_HOST", "direct."+OTHER+".flympg.net"),
            ("INTEVIA_POSTGRES_HOST", "postgresql://example.invalid/db"),
            (db.APPROVAL, "test:volume"), ("FLY_APP_NAME", r.TEST), ("FLY_REGION", "ams"),
            ("INTEVIA_POSTGRES_DB", "other"), ("INTEVIA_POSTGRES_PORT", "5433"),
            ("INTEVIA_POSTGRES_USER", "migrate_1"), ("INTEVIA_POSTGRES_SSLMODE", "require"),
            ("INTEVIA_POSTGRES_SSLROOTCERT", "/other"),
            *((key, "synthetic-private") for key in db.OVERRIDES)]
        for key, value in attempts:
            with self.subTest(key=key), self.assertRaises(ImproperlyConfigured) as error:
                settings(dict(web(production()), **{key: value}))
            self.assertNotIn("synthetic-private", str(error.exception))
            self.assertEqual(len(str(error.exception).splitlines()), 1)
        with self.assertRaisesRegex(ImproperlyConfigured, db.APPROVAL):
            settings(dict(web(db.target("test")), INTEVIA_DATABASE_TARGET="test:"+NEW))
        with self.assertRaisesRegex(SystemExit, "London"):
            r.reviewed(dict(primary_region="ams", env=production().connection), production())
        with patch.object(r, "STAGE", "production"):
            for ident in ("a0b1c2d3", "9"*32):
                with patch.object(r, "ENV", {"MPG_CLUSTER_ID": ident}):
                    self.assertEqual(r.approved(), production(ident))
                    self.assertEqual(production(ident).host, "direct."+ident+".flympg.net")
            for bad in ("a"*7, "2"*33, NEW+"\n", " "+NEW, NEW.upper(), NEW+","+OTHER,
                        NEW+".invalid", NEW+":5432", NEW+"/db", "abc-def1", "a"*7+"é"):
                with self.subTest(bad=bad), patch.object(r, "ENV", {"MPG_CLUSTER_ID": bad}):
                    with self.assertRaisesRegex(SystemExit, "MPG_CLUSTER_ID"):
                        r.approved()
                    with self.assertRaises(ValueError):
                        production(bad)

    def test_production_requires_approval_except_reading_the_old_machine(self):
        """Only the original serving Machine may omit approval, never a new deployment or startup."""
        original = production(r.LEGACY_PRODUCTION)
        for value in (None, "", " \t"):
            env = dict(web(original), INTEVIA_MODE="live")
            dispatch = dict(GITHUB_EVENT_NAME="workflow_dispatch", FLY_OPERATION=r.warning.PROMOTE,
                            GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1", HG_ID="1", GITHUB_ACTOR_ID="1",
                            GITHUB_ACTOR="actor", GITHUB_TRIGGERING_ACTOR="actor", WARNING_SIGNING_KEY="fixture")
            if value is None:
                del env[db.APPROVAL]
            else:
                env[db.APPROVAL] = dispatch["MPG_CLUSTER_ID"] = value
            with patch.multiple(r, ENV=dispatch, STAGE="production"), self.assertRaisesRegex(
                    SystemExit, "MPG_CLUSTER_ID") as stop:
                r.release(True)
            self.assertEqual(len(str(stop.exception).splitlines()), 1)
            with self.assertRaisesRegex(ImproperlyConfigured, db.APPROVAL):
                settings(env)
            for mode in ("check", "live"):
                with patch.dict(os.environ, dict(env, INTEVIA_MODE=mode), clear=True), \
                        patch.object(sys, "argv", ["website", "start"]), patch("subprocess.Popen") as child, \
                        self.assertRaisesRegex(SystemExit, db.APPROVAL) as stop:
                    runpy.run_module("intevia.fly_process", run_name="__main__")
                child.assert_not_called()
                self.assertEqual(len(str(stop.exception).splitlines()), 1)
            machine = {"config": {"env": env}}
            if value is None:
                r.serving_target(machine, original, legacy=True)
                self.assertNotIn(db.APPROVAL, env)
            else:
                with self.assertRaises(SystemExit):
                    r.serving_target(machine, original, legacy=True)
            with self.assertRaises(SystemExit):
                r.serving_target(machine, original)
            with self.assertRaises(SystemExit):
                r.serving_target(machine, production(), legacy=True)
        stale = web(production())
        with self.assertRaises(SystemExit):
            r.serving_target({"config": {"env": stale}}, original, legacy=True)
        del stale[db.APPROVAL]
        with self.assertRaises(SystemExit):
            r.serving_target({"config": {"env": stale}}, production(), legacy=True)
        with patch.multiple(r, STAGE="production", ENV={"MPG_CLUSTER_ID": OTHER}), \
                patch.object(r, "cli") as cli, self.assertRaisesRegex(SystemExit, "differs"):
            r.retire(dict(stage="production", database_target=production().binding, login="migrate_1"), Mock())
        cli.assert_not_called()

    def test_migration_receiver_and_password_boundary(self):
        """The isolated runner checks the direct target before receiving input and preserves it in both children."""
        for stage in ("production", "test"):
            selected = production() if stage == "production" else db.target("test")
            env = dict(selected.connection, FLY_APP_NAME="intevia-alpha-release-"+stage, FLY_REGION="lhr",
                       PATH=".", INTEVIA_DATABASE_TARGET=selected.binding, INTEVIA_POSTGRES_USER="migrate_5")
            with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["runner"]), \
                    patch.object(fly_migrate, "receive", return_value="synthetic") as receive, \
                    patch.object(fly_migrate.subprocess, "run") as run:
                with patch.dict(os.environ, INTEVIA_POSTGRES_HOST="direct."+OTHER+".flympg.net"), \
                        self.assertRaisesRegex(SystemExit, "cluster"):
                    fly_migrate.main()
                receive.assert_not_called()
                fly_migrate.main()
                self.assertEqual(run.call_count, 2)
                for call in run.call_args_list:
                    child = call.kwargs["env"]
                    self.assertRegex(child["INTEVIA_SECOND_STEP_KEY"], r"^1:[0-9a-f]{64}$")
                    self.assertEqual(db.checked(child), selected)
                    self.assertEqual(child["INTEVIA_POSTGRES_USER"], "migrate_5")
                self.assertEqual(run.call_args.args[0][1:], ["-c", "from intevia.fly_migrate import one_piece; one_piece()"])
                with patch.dict(os.environ, INTEVIA_RELEASE_KIND="begin"):
                    fly_migrate.main()
                self.assertEqual(run.call_args.args[0][1:4], ["manage.py", "migrate", "--noinput"])

    def test_console_read_time(self):
        """A console read that runs out of time is tried once more and then says so; any other failure keeps its words and is not tried again; the migration login never goes through the reader."""
        selected = db.target("test")
        history = dict(target=selected.binding, count=3, sha256="d"*64)
        answer = json.dumps(dict(host=selected.host, identity=True, count=3, sha256="d"*64))
        late = r.subprocess.TimeoutExpired("wrong-private", 1)
        with patch.object(r, "cli", side_effect=[late, answer]) as cli:
            self.assertEqual(r.read_site(r.TEST, "site", selected), history)
        self.assertEqual([call.kwargs for call in cli.call_args_list], [dict(timeout=r.READ_SECONDS)]*2)
        self.assertGreater(r.READ_SECONDS, 40)
        with patch.object(r, "cli", side_effect=[late, late, answer]) as cli, self.assertRaises(SystemExit) as stop:
            r.read_site(r.TEST, "site", selected)
        self.assertEqual(str(stop.exception), f"Database read ran out of time twice, at {r.READ_SECONDS} seconds a try. "
                                              "The read itself changes nothing.")
        self.assertEqual(cli.call_count, 2)
        with patch.object(r, "cli", side_effect=[OSError("wrong-private"), answer]) as cli, \
                self.assertRaises(SystemExit) as stop:
            r.read_site(r.TEST, "site", selected)
        self.assertEqual(str(stop.exception),
                         "Database read command failed. Check website SSH access, app settings and database password.")
        self.assertEqual(cli.call_count, 1)
        # Text of the function, not a run: the send is one plain call and never the retrying reader.
        send = inspect.getsource(r.migrate)
        self.assertEqual((send.count("cli("), send.count("console_read")), (1, 0))

    def test_supervisor_starts_the_website_alone(self):
        """The supervisor starts the website and no other program, exits when the website ends, and stops it cleanly when told to."""
        # Loaded here and forgotten again, so the tests that run the module as a program still start clean.
        with patch.dict(sys.modules), patch.dict(vars(intevia)):
            from intevia import fly_process
        command = [fly_process.PYTHON, "-m", "intevia.fly_process", "web"]
        ended = Mock()
        ended.poll.side_effect = [None, None, 0, 0]
        with patch.object(fly_process.subprocess, "Popen", return_value=ended) as start, \
                patch.object(fly_process.signal, "signal"), patch.object(fly_process.time, "sleep") as rest, \
                self.assertRaises(SystemExit) as stop:
            fly_process.supervise()
        self.assertEqual(str(stop.exception), "The web process stopped.")
        self.assertEqual([call.args[0] for call in start.call_args_list], [command])
        self.assertEqual(rest.call_count, 2)
        ended.terminate.assert_not_called()
        handlers = {}
        running = Mock()
        running.poll.return_value = None
        with patch.object(fly_process.subprocess, "Popen", return_value=running) as start, \
                patch.object(fly_process.signal, "signal", side_effect=handlers.__setitem__), \
                patch.object(fly_process.time, "sleep",
                             side_effect=lambda _: handlers[fly_process.signal.SIGTERM](None, None)):
            fly_process.supervise()
        self.assertEqual([call.args[0] for call in start.call_args_list], [command])
        running.terminate.assert_called_once_with()
        running.wait.assert_called_once_with(timeout=8)
        running.kill.assert_not_called()

    def test_receiver_limits_have_room_and_end_before_the_runner(self):
        """The receiver gives its check and its migration three times the worst on record, names the same figure when the time runs out, and ends before the runner stops waiting."""
        self.assertGreaterEqual(fly_migrate.CHECK_SECONDS, 3 * 30.32)
        self.assertGreaterEqual(fly_migrate.MIGRATE_SECONDS, 3 * 418.9)
        self.assertLessEqual(fly_migrate.RECEIVE_SECONDS + fly_migrate.CHECK_SECONDS + fly_migrate.MIGRATE_SECONDS,
                             r.FORWARD_SECONDS)
        selected = db.target("test")
        env = dict(selected.connection, FLY_APP_NAME="intevia-alpha-release-test", FLY_REGION="lhr",
                   PATH=".", INTEVIA_DATABASE_TARGET=selected.binding, INTEVIA_POSTGRES_USER="migrate_5")
        late = fly_migrate.subprocess.TimeoutExpired("wrong-private", 1)
        limits = [fly_migrate.CHECK_SECONDS, fly_migrate.MIGRATE_SECONDS]
        for done, words in ((0, f"Migration preflight exceeded the {limits[0]}-second limit."),
                            (1, f"Migration exceeded the {limits[1]}-second limit.")):
            with self.subTest(words=words), patch.dict(os.environ, env, clear=True), \
                    patch.object(sys, "argv", ["runner"]), patch.object(fly_migrate, "receive", return_value="synthetic"), \
                    patch.object(fly_migrate.subprocess, "run", side_effect=[None]*done + [late]) as run, \
                    patch.object(fly_migrate, "log_failure") as log, self.assertRaises(SystemExit):
                fly_migrate.main()
            self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], limits[:done+1])
            self.assertEqual(log.call_args.args[2], words)

    def test_next_release_and_plain_machine_push(self):
        """Drive both releases through cleanup and reopening, then withhold input on unsafe replies."""
        self.release_route(production())
        self.release_route(production(), "INTEVIA_POSTGRES_SSLROOTCERT", "changed-private")
        volume = db.target("test")
        self.release_route(volume)
        for key, value in [(db.APPROVAL, None), ("INTEVIA_POSTGRES_HOST", "changed-private"),
                           *((name, "override-private") for name in db.OVERRIDES)]:
            with self.subTest(key=key):
                self.release_route(volume, key, value)

    def test_capture_before_closure_and_first_install(self):
        """Capture without a known row. Separate command failures from bad answers before warning or closure."""
        self.release_route(production(), initial=True)
        for source in (production(r.LEGACY_PRODUCTION), db.target("test")):
            self.release_route(source, legacy=True)
            for outcome, message in (("failed", "Database read command failed"), ("host", "wrong website or direct connection"),
                                     ("identity", "wrong database, role or server version"), ("json", "invalid JSON"),
                                     ("count", "invalid migration count"), ("sha256", "invalid migration fingerprint"),
                                     ("names", "incomplete migration list"), ("ordered_sha256", "inconsistent ordered list"),
                                     ("schema_sha256", "structure could not be read")):
                with self.subTest(stage=source.stage, outcome=outcome):
                    self.release_route(source, legacy=True, unreadable=(outcome, message))

    def test_recovery_configuration_refusal(self):
        """Keep large interrupted receipts intact. Give one cause on missing, malformed or invalid configuration."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = dict(MPG_CLUSTER_ID=NEW, GITHUB_RUN_ID="90")
            record = dict(stage="production", release_app=r.PROD, app=r.PROD, login="migrate_90",
                          run="90", digest=IMAGE, phase="preparing", database_target=production().binding,
                          creation_attempt=True, site="before", notes=["x"*8500])
            for content in (None, "[", 'app="other"'):
                (root/"release.json").write_text(json.dumps(record))
                if content:
                    (root/"fly.production.toml").write_text(content)
                with patch.multiple(r, ENV=env, STAGE="production", RELEASE=r.PROD, RECORD=root/"release.json"), \
                        patch.object(r, "Path", side_effect=lambda path: root/path), patch.object(r, "cleanup") as clean, \
                        self.assertRaisesRegex(r.ReportedError, "Database configuration") as stop:
                    r.recover()
                clean.assert_not_called()
                self.assertEqual(len(str(stop.exception).splitlines()), 1)
                saved = json.loads((root/"release.json").read_bytes())
                self.assertEqual(saved["notes"], record["notes"])
                self.assertIn("Database configuration", saved["errors"][-1])
            (root/"release.json").write_text(json.dumps(record))
            (root/"fly.production.toml").write_text((ROOT/"fly.production.toml").read_text().replace(r.LEGACY_PRODUCTION, NEW))
            with patch.multiple(r, ENV=env, STAGE="production", RELEASE=r.PROD, RECORD=root/"release.json"), \
                    patch.object(r, "Path", side_effect=lambda path: root/path), \
                    patch.object(r, "cleanup", side_effect=lambda item, save: item.update(cleanup_verified=True)):
                r.recover()
            saved = (root/"release.json").read_bytes()
            self.assertGreater(len(saved), 8192)
            self.assertTrue(json.loads(saved)["cleanup_verified"])
            self.assertEqual(json.loads(saved)["notes"], record["notes"])

    def test_begin_never_replaces_a_serving_machine(self):
        """Direction 532. The word cannot authorise an occupied test site."""
        sha = "e" * 40
        env = dict(GITHUB_SHA=sha, PREVIOUS_PRODUCTION_DIGEST="initial", TEST_DECLARATION=sha + ":no",
                   WINDOW_CONFIRMED="true", BEGIN_DATABASE=f"test:{sha}:begin")
        with patch.object(r, "ENV", env), patch.object(r, "fleet", return_value=[{}]):
            with self.assertRaisesRegex(SystemExit, "no serving Machine"):
                r.plan(dict(commit=sha, app=r.TEST), False, None)

    def test_an_empty_managed_database_holds_what_fly_put_there(self):
        """Direction 534. Production's check allows Fly's own extensions and pooler schema by name, and the test site's allows neither."""
        from intevia import fly_migrate
        cursor = Mock()
        cursor.fetchone.return_value = (None,)
        for production, given in ((True, [["pg_stat_monitor", "pgaudit", "pg_stat_statements"], ["pgbouncer"]]),
                                  (False, [[], []])):
            self.assertEqual(fly_migrate.database_check(cursor, True, production), 0)
            self.assertEqual(cursor.execute.call_args.args, (fly_migrate.CONTENTS, given))

    def test_begin_reaches_only_the_approved_receiver(self):
        """Direction 532. Each approved site sends begin and checks the reply before handing over the login."""
        for target in (db.target("test"), production()):
            self.release_route(target, initial=True, begin=True)
            self.release_route(target, r.RELEASE_KIND, "migration", initial=True, begin=True)

    def release_route(self, selected, key=None, value=None, *, initial=False, legacy=False, unreadable=False, begin=False, stop=False, missing_removal=False, unprepared=False):
        """Simulate external services while exercising the release runner and its evidence checks."""
        prod = selected.stage == "production"
        prepared = stop and not unprepared  # The version that is open holds the two migrations of an opening.
        with ExitStack() as stack:
            use = stack.enter_context
            root = Path(use(tempfile.TemporaryDirectory()))
            cluster = selected.cluster
            config = "fly.production.toml" if prod else "fly.toml"
            text = (ROOT/config).read_text().replace(r.LEGACY_PRODUCTION, cluster)
            (root/config).write_text(text)
            (root/"image.json").write_text(json.dumps({"containerimage.digest": IMAGE}))
            sha = "e"*40
            env = dict(GITHUB_EVENT_NAME="push", GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=sha,
                       GITHUB_RUN_ID="90", GITHUB_ACTOR="example", GITHUB_ACTOR_ID="1", T2_ISOLATION_PROVED="yes",
                       GITHUB_STEP_SUMMARY=str(root/"summary"), RUNNER_TEMP=str(root), RELEASE_TOKEN="fixture",
                       TEST_DECLARATION=sha+":no", PREVIOUS_PRODUCTION_DIGEST=IMAGE, WINDOW_CONFIRMED="true",
                       FLY_API_TOKEN="fixture")
            flags = dict(image=IMAGE, checked=300, non_atomic=[])
            use(patch.object(r, "image_atomicity", return_value=flags))
            if begin:
                env["BEGIN_DATABASE"] = f"{selected.stage}:{sha}:begin"
            anchor = datetime(2026, 12, 21, 18, tzinfo=timezone.utc)
            target = anchor.timestamp()
            if prod:
                env.update(GITHUB_EVENT_NAME="workflow_dispatch", FLY_OPERATION=r.warning.PROMOTE, HG_ID="1",
                           GITHUB_TRIGGERING_ACTOR="example", EVERY_ROW="no", WARNING_SIGNING_KEY="fixture",
                           MPG_CLUSTER_ID=cluster, MPG_USERS_TOKEN="fixture", MPG_BACKUP_TOKEN="fixture")
                slot = dict(target=target, cutoff=target+300, kind="migration")
                if stop:  # Both keys of the stop on purpose, for this one commit (direction 811, box 3).
                    env.update(PROVE_THE_WAY_BACK=r.STOP_WORDS, PROVE_WAY_BACK_COMMIT=sha)
                if begin:
                    slot["begin_database"] = True
                (root/"admission.json").write_text(json.dumps(slot))
                use(patch.object(r.windows, "admission", return_value=slot))
                use(patch.object(r.windows, "actual"))
                proof = dict(digest=IMAGE, atomicity=flags, run="21", schema_head="head", previous_digest=IMAGE,
                             every_row="no", impact_declaration=sha+":no", window_confirmed=True,
                             smoke="passed", smoke_digest=IMAGE, smoke_schema="head")
                if initial:
                    env["PREVIOUS_PRODUCTION_DIGEST"] = "initial"
                    proof.update(previous_digest="initial", smoke="no previous production", begin_database=begin)
                use(patch.object(r, "verify_test", return_value=proof))
                timer = Mock(slot=slot, phase=None)
                timer.limit.side_effect = lambda end: end
                timer.now.return_value = target
                use(patch.object(r, "Timing", return_value=timer))
                clock = use(patch.object(r.time, "time", return_value=target-1200))
                owner = dict(target=target, expiry=target+360)
                op = Mock(owner=owner, earliest=0, close_by=float("inf"))
                use(patch.object(r.warning, "arm", return_value=op))
                use(patch.object(r.warning, "wait", side_effect=lambda *_: setattr(clock, "return_value", target)))
                use(patch.object(r.warning, "final_check"))
                use(patch.object(r.warning, "save"))
                use(patch.object(r, "clear_before"))
            else:
                env.update(TEST_DB_ADMIN="fixture", TEST_PROXY_TOKEN="fixture", TEST_SNAPSHOT_TOKEN="fixture")
            use(patch.multiple(r, ENV=env, STAGE=selected.stage, RELEASE="intevia-alpha-release-"+selected.stage,
                               MACHINES="fixture-machines", RECORD=root/"release.json"))
            use(patch.object(r, "Path", side_effect=lambda path: root/path))
            use(patch.object(r, "check_addresses"))
            use(patch.object(r.time, "sleep"))
            output = use(patch("builtins.print"))
            use(patch.object(r.warning, "bounded", side_effect=lambda items, op, end: [op(items[0])]))
            use(patch.object(r.warning, "ready", return_value="head"))
            use(patch.object(r.warning, "pages"))
            site = dict(r.tomllib.loads(text)["env"], INTEVIA_MODE="live")
            if prod and not legacy:
                site[db.APPROVAL] = selected.binding
            live = dict(id="site", instance_id="original", image_ref=dict(digest=IMAGE), state="started",
                        region="lhr", host_status="ok", checks=[dict(status="passing")], config=dict(env=site))
            use(patch.object(r, "fleet", return_value=[] if initial else [live]))
            use(patch.object(r.warning, "inventory", side_effect=lambda *args: [] if initial and not modes else [live]))
            modes, sent, actions, demonstration_checks, tried = [], [], [], [], []
            machine = {}
            names = {"intevia_web", "fly-user"} if prod else {"intevia_web"}

            def command(args, fly=False):
                if "deploy" in args:
                    self.assertEqual(args[args.index("--image")+1], r.IMAGE+"@"+IMAGE)
                    before = json.loads(r.RECORD.read_bytes())["predecessor"]
                    self.assertEqual(before if initial else before["digest"], "initial" if initial else IMAGE)
                    site.update(args[i+1].split("=", 1) for i, item in enumerate(args) if item == "--env")
                    self.assertIn(db.APPROVAL+"="+selected.binding, args)
                    self.assertEqual(db.checked(site), selected)
                    modes.append(site["INTEVIA_MODE"])
                    live["instance_id"] = str(len(modes))

            def backup(ident, offset):
                start = anchor + timedelta(seconds=offset)
                return dict(id=ident, type="full", status="completed", size_bytes=18,
                            started_at=start.isoformat(), finished_at=(start+timedelta(seconds=1)).isoformat())

            rows, reads, judged = [backup("old", -60)] if prod else [], [], []

            def api(url, token, method="GET", data=None, statuses=(), *, dated=False):
                if prod and url == r.API+"/postgres/"+cluster+"/backups":
                    self.assertEqual(token, "MPG_BACKUP_TOKEN")
                    if method == "POST":
                        self.assertEqual(data, {"type": "full"})
                        # It begins after the latest moment the list made on the shut site can have been made.
                        rows.append(backup("new", 16))
                        return None, anchor
                    if rows[-1:] and rows[-1]["id"] == "new":
                        reads.append(True)  # Each answer after the request is dated later than the one before.
                    return {"data": list(rows)}, anchor+timedelta(seconds=40+len(reads) if reads else 8)
                if not prod and token == "TEST_SNAPSHOT_TOKEN":
                    base = r.API+"/apps/intevia-test-db/"
                    if url == base+"machines":
                        return [dict(id="db", state="started", region="lhr")]
                    if url == base+"volumes":
                        return [dict(id="vol_db", attached_machine_id="db", state="created", region="lhr")]
                    self.assertEqual(url, base+"volumes/vol_db/snapshots")
                    if method == "POST":
                        rows.append(dict(id="vs_new", status="created", created_at=anchor.isoformat()))
                        return {"Msg": {"backup": {"graph_id": "vs_new"}}}, anchor
                    return list(rows)
                self.assertEqual(token, "RELEASE_TOKEN")
                if method == "POST" and url == r.MACHINES and data["name"] == "trial-90":
                    # The trial: while the site is as it was, with no setting, no login and no secret.
                    self.assertFalse(modes or rows[1:] or "create" in actions)
                    self.assertEqual((data["region"], data["config"]["guest"]), ("lhr", r.OWN_CPU))
                    self.assertNotIn("env", data["config"])
                    self.assertEqual(data["config"]["processes"], [dict(exec=["sleep", "180"], ignore_app_secrets=True)])
                    machine.update(deepcopy(data), id="abc", image_ref=dict(digest=IMAGE), state="created")
                elif machine.get("name") == "trial-90" and (method == "DELETE" or url.endswith("/start")):
                    tried.append(method)
                    machine.clear() if method == "DELETE" else machine.update(state="started")
                elif method == "POST" and url == r.MACHINES:
                    self.assertEqual(db.checked(data["config"]["env"]), selected)
                    self.assertEqual(data["config"]["env"][r.RELEASE_KIND], "begin" if begin else "migration")
                    machine.update(deepcopy(data), id="abc", image_ref=dict(digest=IMAGE), state="created")
                elif url == r.MACHINES:
                    return [machine] if machine else []
                elif url.endswith("/start"):
                    machine.update(state="started")
                    reply = machine["config"]["env"]
                    reply["FLY_MACHINE_ID"] = "abc"
                    if key and value is None:
                        del reply[key]
                    elif key:
                        reply[key] = value
                elif method == "DELETE":
                    machine.clear()
                else:
                    self.assertEqual(url, r.MACHINES+"/abc")
                return machine

            def role(action):
                actions.append(action)
                if action == "create":
                    names.add("migrate_90")
                if action == "delete":
                    names.remove("migrate_90")

            def cli(args, token, payload=None, timeout=None):
                if payload == r.JUDGE:
                    judged.append(modes[-1] if modes else "live")
                    return (r.record_picture.LINE.format(when="judge", form="a"*12, fingerprint="b"*64, chains=3, entries=9, words=4, faults=0,
                                                         seconds=2.5) + ("\nINTEVIA last removal: 0 -." if stop and not missing_removal else "") if prod else r.NO_JUDGE).encode()
                if args[0] == "ssh" and token == "FLY_API_TOKEN" and b"second_step import demonstration" in (payload or b""):
                    # The demonstration check: production only, on the new image while it serves closed.
                    self.assertTrue(prod)
                    self.assertEqual(modes, ["closed", "check"])
                    self.assertEqual(args[1:], ["console", "--app", r.PROD, "--machine", "site", "--pty=false",
                                                "-C", "/usr/local/bin/python - " + r.PROD])
                    demonstration_checks.append(True)
                    return json.dumps(dict(app=True, passed=True, held=0))
                if args[0] == "ssh" and token == "FLY_API_TOKEN":
                    if modes:
                        self.assertEqual(modes, ["closed"])
                        self.assertTrue(args[-1].endswith(" after-release"))
                    self.assertFalse(initial)
                    self.assertEqual(args[5], "site")
                    self.assertNotIn(b"fly_database", payload)
                    self.assertIn(b"ORDER BY app,name,id", payload)
                    if legacy:
                        self.assertNotIn(db.APPROVAL, site)
                    self.assertTrue(args[-1].endswith(" "+selected.host+(" after-release" if modes else "")))
                    answer = dict(host=selected.host, identity=True, count=201, sha256="d"*64,
                                  names=[f"core.{i:04}_fixture" for i in range(201)])
                    if prepared:
                        answer["names"][-2:] = sorted(r.WAY_BACK_NEEDS)
                    answer["schema_sha256"] = "c"*64
                    answer["ordered_sha256"] = r.ordered_digest(answer["names"])
                    if unreadable:
                        field = unreadable[0]
                        if field == "failed":
                            raise TimeoutError("wrong-private")
                        if field == "json":
                            return b"wrong-private"
                        answer[field] = "wrong-private"
                    return json.dumps(answer)
                if args[0] == "ssh":
                    self.assertEqual(token, "RELEASE_TOKEN")
                    self.assertTrue(payload)
                    sent.append(True)
                    machine.update(state="stopped", events=[dict(type="exit", request=dict(exit_event=dict(exit_code=0)))])
                    return
                if args[0] == "logs":
                    self.assertEqual(token, "RELEASE_TOKEN")
                    return json.dumps(dict(message=fly_migrate.COUNT.format(
                        seconds="48.4", ran=79, total=79, worked="40.1 s", stolen="0.0 s",
                        throttled=fly_migrate.UNSEEN))).encode()
                self.assertTrue(prod)
                self.assertEqual((args[:2], args[3], token), (["mpg", "users"], cluster, "MPG_USERS_TOKEN"))
                role(args[2])
                if args[2] == "list":
                    return json.dumps([dict(name=n) for n in names])
                if args[2] == "rotate-password":
                    return json.dumps(dict(password="fixture-only"))

            def docker(args, **kwargs):
                self.assertFalse(prod)
                self.assertEqual(args[-2], "migrate_90")
                role(args[-1])
                return Mock(stdout=" ".join(names).encode())

            tunnel = use(patch.object(r.subprocess, "Popen"))
            tunnel.return_value.__enter__.return_value.poll.return_value = None
            use(patch("socket.create_connection"))
            use(patch.object(r.subprocess, "run", side_effect=docker))
            use(patch.object(r, "command", side_effect=command))
            use(patch.object(r, "api", side_effect=api))
            use(patch.object(r, "cli", side_effect=cli))
            if stop:
                with self.assertRaises(SystemExit) as end:
                    r.release(prod)
                return dict(record=json.loads(r.RECORD.read_bytes()), said=str(end.exception), modes=modes, judged=judged, sent=sent,
                            logins=names, machine=machine, printed=[call.args[0] for call in output.call_args_list if call.args])
            if unreadable:
                with self.assertRaisesRegex(r.ReportedError, unreadable[1]) as err:
                    r.release(prod)
                self.assertEqual(len(str(err.exception).splitlines()), 1)
                self.assertFalse(modes or machine or sent)
                self.assertEqual(json.loads(r.RECORD.read_bytes())["site"], "before")
                self.assertNotIn("wrong-private", str(err.exception) + r.RECORD.read_text() + str(output.call_args_list))
                if prod:
                    r.warning.arm.assert_not_called()
                return
            if key:
                with self.assertRaisesRegex(SystemExit, key) as stop:
                    r.release(prod)
                self.assertNotIn("-private", str(stop.exception))
                self.assertNotIn(selected.host, str(stop.exception))
                self.assertNotIn(selected.binding, str(stop.exception))
            else:
                r.release(prod)
            proof = json.loads(r.RECORD.read_bytes())
            if not initial and not key:
                self.assertEqual((proof["second_judge"], judged), ("matches", ["live", "closed", "closed"]) if prod else (r.NO_SECOND, ["live", "check"]))
                self.assertEqual(proof["migration_room"].get("picture"), 2.5 if prod else None)
            if not initial:
                ordered = [f"core.{i:04}_fixture" for i in range(201)]
                self.assertEqual(proof["predecessor"], dict(digest=IMAGE, schema_head="head", target=selected.binding,
                                 count=201, sha256="d"*64, schema_sha256="c"*64, names=ordered, ordered_sha256=r.ordered_digest(ordered)))
                output.assert_any_call(f"Predecessor image={IMAGE} head=head database={selected.binding} "
                                       f"migrations=201 sha256={'d'*64}", flush=True)
            self.assertEqual(proof["database_target"], selected.binding)
            self.assertNotIn("fixture-only", r.RECORD.read_text())
            self.assertNotIn("-private", r.RECORD.read_text())
            self.assertTrue(proof["cleanup_verified"] and proof["absent"] and proof["machine_removed"])
            self.assertNotIn("migrate_90", names)
            self.assertFalse(machine)
            self.assertEqual(sent, [] if key else [True])
            if key:
                self.assertNotIn("sent", proof)
                if not initial:
                    self.assertEqual(proof["history_result"], "same")
                    self.assertEqual(proof["database_after"]["names"], ordered)
                    self.assertEqual((proof["result"], proof["site"], proof["older_open"]), ("stopped", "reopened", True))
                    self.assertEqual(modes, ["closed", "check", "live"])
                    if prod:
                        self.assertEqual(demonstration_checks, [True])
                        op.reopened.assert_called_once()
                else:
                    self.assertEqual(modes, ["closed"])
                    self.assertNotIn("returning", proof)
                return
            self.assertLess(r.RECORD.stat().st_size, 8192 + r.LIST_BYTES)
            self.assertEqual(proof["health"], "passed")
            self.assertEqual(proof["migration_exit"], 0)
            self.assertEqual(tried, ["POST", "DELETE"])
            self.assertEqual({k: proof["trial_machine"][k] for k in r.OWN_CPU}, r.OWN_CPU)
            self.assertTrue(proof["trial_machine"]["gone"] <= proof["closed_requested"])
            self.assertEqual(proof["migration_run"], dict(seconds="48.4", ran="79", total="79",
                                                          worked="40.1 s", stolen="0.0 s", throttled="not seen"))
            if prod:
                tunnel.assert_not_called()
                self.assertEqual(proof["backup"]["cluster"], cluster)
                self.assertTrue(proof["before_login"] and proof["before_send"])
                self.assertEqual(set(actions), {"create", "rotate-password", "list", "delete"})
                self.assertEqual(modes, ["closed", "check", "live"])
                self.assertEqual(demonstration_checks, [True])
                self.assertEqual(proof["demonstration_check"], "passed")
                env.update(MPG_CLUSTER_ID=OTHER, WARNING_SIGNING_KEY="fixture")
                with self.assertRaisesRegex(SystemExit, "approved cluster"):
                    r.release(True)
            else:
                self.assertIn("intevia-test-db.internal", tunnel.call_args.args[0])
                self.assertEqual((proof["backup"]["volume"], proof["backup"]["id"]), ("vol_db", "vs_new"))
                self.assertEqual(set(actions), {"create", "list", "delete"})
                self.assertEqual(modes, ["closed", "check", "check", "live"])
                self.assertFalse(demonstration_checks, "A test release runs no demonstration check.")
                self.assertNotIn("demonstration_check", proof)


class MembersDiscussionsAfterReleaseTests(SimpleTestCase):
    def test_records_counts_after_live_and_never_retries_a_write(self):
        from tests.test_fly_way_back import r
        from unittest.mock import Mock, patch
        record = dict(app="intevia-test", digest="sha256:" + "a"*64, site="reopened", health="passed")
        outcome = {"live": True, "open": {"ok": True, "missing": 3},
                   "dry_run": {"ok": True, "missing": 0}}
        save = Mock()
        with patch.object(r.warning, "machine", return_value=("fixture-machine", "instance")), \
                patch.object(r, "cli", return_value=json.dumps(outcome).encode()) as command:
            r.open_members_discussions(record, save)
        self.assertEqual(record["members_discussions"], {"status": "passed", "open": outcome["open"],
                                                          "dry_run": outcome["dry_run"]})
        self.assertEqual(record["site"], "reopened")
        command.assert_called_once()
        self.assertEqual([c.args[0] for c in save.call_args_list],
                         ["opening members’ discussions", "members’ discussions checked"])

    def test_machine_runs_open_then_dry_run_even_if_open_fails(self):
        from django.core.management.base import CommandError
        from unittest.mock import patch
        script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "ops" / "fly" / "members_discussions.py"))
        operations = []
        def call(name, *, dry_run, stdout, stderr):
            self.assertEqual(name, "open_members_discussions")
            operations.append(dry_run)
            stdout.write("Organisation fixture-key-not-for-the-release-record\n")
            stdout.write(f"Missing at start: {2 if dry_run else 3}\n")
            if not dry_run:
                raise CommandError("Fixture refusal")
        with patch("django.core.management.call_command", side_effect=call):
            answer = script["perform"]()
        self.assertEqual(operations, [False, True])
        self.assertEqual(answer["open"], {"ok": False, "missing": 3, "cause": "CommandError"})
        self.assertEqual(answer["dry_run"], {"ok": True, "missing": 2, "cause": None})
        self.assertNotIn("fixture-key-not-for-the-release-record", json.dumps(answer))

    def test_failed_or_unconfirmed_step_keeps_the_site_reopened(self):
        from tests.test_fly_way_back import r
        from unittest.mock import Mock, patch
        record = dict(app="intevia-test", digest="sha256:" + "a"*64, site="reopened", health="passed")
        outcome = {"live": True, "open": {"ok": False, "missing": 3},
                   "dry_run": {"ok": True, "missing": 2}}
        with patch.object(r.warning, "machine", return_value=("fixture-machine", "instance")), \
                patch.object(r, "cli", return_value=json.dumps(outcome).encode()) as command:
            r.open_members_discussions(record, Mock())
        self.assertEqual(record["members_discussions"]["status"], "failed")
        self.assertEqual(record["site"], "reopened")
        command.assert_called_once()
        with patch.object(r.warning, "machine", return_value=("fixture-machine", "instance")), \
                patch.object(r, "cli", side_effect=TimeoutError) as command:
            r.open_members_discussions(record, Mock())
        self.assertEqual(record["members_discussions"]["status"], "unconfirmed")
        self.assertEqual(record["site"], "reopened")
        command.assert_called_once()
